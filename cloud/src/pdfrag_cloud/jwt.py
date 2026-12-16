"""Cognito access token check (RS256) with the standard library only.

The Lambda runtime has no cryptography package. RSASSA-PKCS1-v1_5 verification is the public
operation m = s^e mod n and an exact compare of the encoded message (RFC 8017 §8.2.2, §9.2):

    EM = 0x00 || 0x01 || PS (0xFF, at least 8 bytes) || 0x00 || DigestInfo(SHA-256) || H

Strict rules (coordinator review 2026-12-16): alg must be RS256 (never "none" or HS*); the kid
must be in the pool's JWKS (refreshed once on an unknown kid, at most once a minute); then iss,
token_use = "access", client_id, exp / nbf / iat with a small clock skew.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import threading
import time
import urllib.request

# DER prefix of DigestInfo for SHA-256 (RFC 8017 §9.2, note 1).
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
B64URL_RE = re.compile(r"^[A-Za-z0-9_-]*$")
SKEW_S = 60
MAX_TOKEN_BYTES = 8192


class TokenError(ValueError):
    """The token is not valid. The text is for the log only, never for the client."""


def b64url(s: str) -> bytes:
    if not B64URL_RE.match(s):
        raise TokenError("not base64url")
    try:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except (binascii.Error, ValueError):
        raise TokenError("bad base64url") from None


def _int(b64: str) -> int:
    return int.from_bytes(b64url(b64), "big")


def rsa_pkcs1_sha256_verify(n: int, e: int, message: bytes, signature: bytes) -> bool:
    k = (n.bit_length() + 7) // 8
    if k < 256 or len(signature) != k:                  # RSA-2048 or larger; exact length
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    t = SHA256_PREFIX + hashlib.sha256(message).digest()
    ps_len = k - len(t) - 3
    if ps_len < 8:
        return False
    expected = b"\x00\x01" + b"\xff" * ps_len + b"\x00" + t
    return hmac.compare_digest(em, expected)


class Jwks:
    """The pool's signing keys, cached. fetch() -> the JWKS JSON (a dict); tests pass their own."""

    REFRESH_MIN_S = 60

    def __init__(self, url: str | None = None, fetch=None):
        self.url, self._fetch = url, fetch or self._http
        self.keys: dict[str, tuple[int, int]] = {}
        self.loaded = 0.0
        self.lock = threading.Lock()

    def _http(self) -> dict:
        with urllib.request.urlopen(self.url, timeout=3) as r:   # noqa: S310 - fixed https URL of the pool
            return json.loads(r.read(200_000))

    def _load(self, now: float) -> None:
        doc = self._fetch()
        keys = {}
        for k in doc.get("keys", []):
            if k.get("kty") != "RSA" or k.get("alg", "RS256") != "RS256" or k.get("use", "sig") != "sig":
                continue
            if isinstance(k.get("kid"), str) and isinstance(k.get("n"), str) and isinstance(k.get("e"), str):
                keys[k["kid"]] = (_int(k["n"]), _int(k["e"]))
        self.keys, self.loaded = keys, now

    def key(self, kid: str, now: float) -> tuple[int, int]:
        with self.lock:
            if kid not in self.keys and now - self.loaded >= self.REFRESH_MIN_S:
                self._load(now)          # first use, or an unknown kid (key rotation): refresh once
            if kid not in self.keys:
                raise TokenError("unknown kid")
            return self.keys[kid]


def verify(token: str, jwks: Jwks, issuer: str, client_id: str, now: float | None = None) -> dict:
    """The claims of a valid Cognito access token of this pool and client, else TokenError."""
    now = time.time() if now is None else now
    if not isinstance(token, str) or len(token) > MAX_TOKEN_BYTES:
        raise TokenError("bad token")
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenError("not a JWS compact token")
    try:
        header = json.loads(b64url(parts[0]))
        claims = json.loads(b64url(parts[1]))
    except (ValueError, UnicodeDecodeError):
        raise TokenError("bad header or payload") from None
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise TokenError("header and payload must be objects")
    if header.get("alg") != "RS256":
        raise TokenError("alg must be RS256")
    if "crit" in header:
        raise TokenError("crit not supported")
    kid = header.get("kid")
    if not isinstance(kid, str):
        raise TokenError("no kid")
    n, e = jwks.key(kid, now)
    if not rsa_pkcs1_sha256_verify(n, e, f"{parts[0]}.{parts[1]}".encode("ascii"), b64url(parts[2])):
        raise TokenError("bad signature")
    if claims.get("iss") != issuer:
        raise TokenError("wrong issuer")
    if claims.get("token_use") != "access":
        raise TokenError("not an access token")
    if claims.get("client_id") != client_id:
        raise TokenError("wrong client")
    for name in ("exp", "iat"):
        if not isinstance(claims.get(name), (int, float)) or isinstance(claims.get(name), bool):
            raise TokenError(f"no {name}")
    if now > claims["exp"] + SKEW_S:
        raise TokenError("expired")
    if claims["iat"] > now + SKEW_S:
        raise TokenError("issued in the future")
    if "nbf" in claims and (not isinstance(claims["nbf"], (int, float)) or claims["nbf"] > now + SKEW_S):
        raise TokenError("not yet valid")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise TokenError("no sub")
    return claims


def groups(claims: dict) -> set[str]:
    g = claims.get("cognito:groups") or []
    return {x for x in g if isinstance(x, str)} if isinstance(g, list) else set()
