"""RS256 check (jwt.py) against tokens signed with the cryptography package."""

from __future__ import annotations

import base64
import json
import time

import pytest
from cryptography.hazmat.primitives import hashes, hmac as chmac
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from pdfrag_cloud import jwt

ISS = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_TEST"
CLIENT = "testclient123"


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def jwk(key, kid: str) -> dict:
    n = key.public_key().public_numbers()
    return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid,
            "n": b64(n.n.to_bytes((n.n.bit_length() + 7) // 8, "big")), "e": b64(n.e.to_bytes(3, "big"))}


KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def claims(**kw) -> dict:
    now = int(time.time())
    c = {"sub": "abc-123", "iss": ISS, "token_use": "access", "client_id": CLIENT, "exp": now + 900, "iat": now,
         "cognito:groups": ["owner"]}
    c.update(kw)
    return {k: v for k, v in c.items() if v is not None}


def token(c: dict | None = None, key=KEY, kid="k1", alg="RS256") -> str:
    head = b64(json.dumps({"alg": alg, "kid": kid, "typ": "JWT"}).encode())
    body = b64(json.dumps(c if c is not None else claims()).encode())
    msg = f"{head}.{body}".encode()
    if alg == "RS256":
        sig = key.sign(msg, padding.PKCS1v15(), hashes.SHA256())
    elif alg == "HS256":
        h = chmac.HMAC(b"secret", hashes.SHA256())
        h.update(msg)
        sig = h.finalize()
    else:
        sig = b""
    return f"{head}.{body}.{b64(sig)}"


class Fetch:
    def __init__(self, keys):
        self.keys, self.calls = keys, 0

    def __call__(self):
        self.calls += 1
        return {"keys": self.keys}


def jwks(keys=None) -> jwt.Jwks:
    return jwt.Jwks(fetch=Fetch(keys if keys is not None else [jwk(KEY, "k1")]))


def test_good_token():
    c = jwt.verify(token(), jwks(), ISS, CLIENT)
    assert c["sub"] == "abc-123" and jwt.groups(c) == {"owner"}


@pytest.mark.parametrize("make, why", [
    (lambda: token(key=OTHER), "wrong key"),
    (lambda: token(alg="none"), "alg none"),
    (lambda: token(alg="HS256"), "alg HS256"),
    (lambda: token(claims(exp=int(time.time()) - 3600)), "expired"),
    (lambda: token(claims(iss="https://evil.example/pool")), "wrong issuer"),
    (lambda: token(claims(token_use="id")), "id token"),
    (lambda: token(claims(client_id="other")), "wrong client"),
    (lambda: token(claims(iat=int(time.time()) + 3600)), "issued in the future"),
    (lambda: token(claims(nbf=int(time.time()) + 3600)), "not yet valid"),
    (lambda: token(claims(sub=None)), "no sub"),
    (lambda: token(kid="unknown"), "wrong kid"),
])
def test_refused(make, why):
    with pytest.raises(jwt.TokenError):
        jwt.verify(make(), jwks(), ISS, CLIENT)


def test_tampered_payload():
    t = token().split(".")
    bad = json.loads(base64.urlsafe_b64decode(t[1] + "=="))
    bad["cognito:groups"] = ["owner", "admins"]
    t[1] = b64(json.dumps(bad).encode())
    with pytest.raises(jwt.TokenError, match="signature"):
        jwt.verify(".".join(t), jwks(), ISS, CLIENT)


def test_unknown_kid_refreshes_once_then_finds_rotated_key():
    f = Fetch([jwk(KEY, "k1")])
    j = jwt.Jwks(fetch=f)
    jwt.verify(token(), j, ISS, CLIENT)                 # first load
    assert f.calls == 1
    f.keys = [jwk(KEY, "k1"), jwk(OTHER, "k2")]         # the pool rotated its keys
    j.loaded -= jwt.Jwks.REFRESH_MIN_S                   # the minimum refresh interval passed
    jwt.verify(token(key=OTHER, kid="k2"), j, ISS, CLIENT)
    assert f.calls == 2
    with pytest.raises(jwt.TokenError, match="unknown kid"):
        jwt.verify(token(kid="k3"), j, ISS, CLIENT)      # within a minute: no new fetch
    assert f.calls == 2


@pytest.mark.parametrize("bad", ["", "a.b", "a.b.c.d", "!!.e30.sig", "x" * 9000])
def test_malformed(bad):
    with pytest.raises(jwt.TokenError):
        jwt.verify(bad, jwks(), ISS, CLIENT)


def test_signature_wrong_length_and_value_ge_n():
    k = KEY.public_key().public_numbers()
    assert not jwt.rsa_pkcs1_sha256_verify(k.n, k.e, b"m", b"\x00" * 255)
    assert not jwt.rsa_pkcs1_sha256_verify(k.n, k.e, b"m", b"\xff" * 256)


def test_small_keys_refused():
    small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    with pytest.raises(jwt.TokenError, match="signature"):
        jwt.verify(token(key=small), jwks([jwk(small, "k1")]), ISS, CLIENT)
