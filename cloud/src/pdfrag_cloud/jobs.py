"""Job format, tiers, error codes and views (public-search-v2 §2–§3).

Standard library only: the API Lambda and the worker both import it.
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import ipaddress
import json
import os
import re
import time

KINDS = ("search", "page", "overlay")
FINAL = ("done", "error")

DOC_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
REQUEST_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
COUNTRY_RE = re.compile(r"^[A-Z]{2}$")


def viewer_country(value: str | None) -> str | None:
    """The CloudFront-Viewer-Country header (ISO 3166-1 alpha-2, for example "US"), or None when it is
    absent or not 2 upper-case letters. Only the country: never the region, city, postal code,
    latitude/longitude or ASN headers."""
    v = (value or "").strip()
    return v if COUNTRY_RE.match(v) else None


PAGE_WIDTHS = (256, 512, 1024)
# The S3 object of a page copy, pages/<doc>/<page>/<w>.png: the worker's on-demand copies and the
# bulk cache job (pagebulk.py) write the same headers (docs/plans/page-cache-bulk-v1.md).
PAGE_CONTENT_TYPE = "image/png"
PAGE_CACHE_CONTROL = "public, max-age=31536000, immutable"
MAX_PAGE = 100_000
MAX_BODY_BYTES = 64 * 1024

# Tiers (public-search-v2 §3; the anonymous floor is the user's, 2026-12-16). "dispatch" is the
# class in the dispatch-lease index; the worker serves "o", then "m", then "a" (roman's order).
TIERS = {
    "owner": {"tier": "owner", "searches": 2500, "pages": 50000, "dispatch": "o"},
    "member": {"tier": "member", "searches": 500, "pages": 20000, "dispatch": "m"},
    "anonymous": {"tier": "anonymous", "searches": 250, "pages": 10000, "dispatch": "a"},
}
DISPATCH_ORDER = ("o", "m", "a")

# Queue caps (coordinator, 2026-12-16): members and anonymous callers share 20 queued or running
# jobs; the owner has a reserve of 10 above that. Counter items in the table.
QUEUE_SHARED = ("a#queue", 128)   # limits v3 §7: a search burst of 100 + pages; was 20
QUEUE_OWNER = ("a#owner", 10)

JOB_TTL_S = 86400            # a final job item expires one day after its end
COUNTER_TTL_S = 2 * 86400    # a daily quota counter expires two days after its day starts

# Error codes: the contract's codes (openapi/search-v1.yaml, Error), with the fixed texts of
# server-search (ErrorCode.java). unauthorized, quota_exceeded and home_offline are broker-only.
ERRORS = {
    "bad_request": (400, "The request is not valid."),
    "query_empty": (400, "The query is empty."),
    "query_too_long": (400, "The query is longer than 300 characters."),
    "query_too_many_rows": (400, "The query is too long for the visual model. Use fewer words."),
    "top_k_out_of_range": (400, "top_k is out of range."),
    "kb_not_allowed": (400, "This knowledge base is not public."),
    "mode_not_allowed": (400, "mode must be auto or text_only."),
    "body_too_large": (413, "The request body is too large."),
    "not_found": (404, "Not found."),
    "query_expired": (404, "The search for this request has expired. Search again."),
    "busy": (503, "The service is busy. Retry later."),
    "backend_unavailable": (503, "A search backend is not available. Retry later."),
    "deadline_expired": (504, "The deadline passed before the work started."),
    "internal": (500, "Internal error."),
    "unauthorized": (401, "The login token is not valid. Sign in again."),
    "quota_exceeded": (429, "The daily limit of your access level is used. Retry after the reset time."),
    "home_offline": (503, "The search service is offline. Retry later."),
    "terms_required": (403, "Accept the search terms first."),
}


class Conflict(Exception):
    """A DynamoDB write still met a transaction conflict after its retries; nothing was written."""


class ApiError(Exception):
    """A refused request: HTTP status, contract code, the fixed text, optional extra fields."""

    def __init__(self, code: str, extra: dict | None = None, headers: dict | None = None):
        super().__init__(code)
        self.code = code
        self.status, self.message = ERRORS[code]
        self.extra = extra or {}
        self.headers = headers or {}

    def body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, **self.extra}}


def uuid7(now: float | None = None) -> str:
    """A UUIDv7 (RFC 9562): 48-bit Unix milliseconds, version 7, variant 10, 74 random bits.
    The job id is also the request_id that server-search gets (contract RequestId)."""
    ms = int((now if now is not None else time.time()) * 1000) & ((1 << 48) - 1)
    rnd = int.from_bytes(os.urandom(10), "big")
    rand_a, rand_b = rnd >> 68, rnd & ((1 << 62) - 1)
    v = (ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    h = f"{v:032x}"
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def next_reset(now: float) -> int:
    """The next 00:00 UTC (Unix seconds): when the daily quotas reset."""
    return int(now // 86400 + 1) * 86400


def quota_key(tier: str, unit: str, who: str, now: float) -> str:
    """unit: "s" (searches) or "p" (pages and overlays)."""
    return f"q#{tier}#{unit}#{who}#{day(now)}"


def terms_key(owner: str, version: str) -> str:
    """The record of a signed-in account's (owner "u#<sub>") acceptance of one search-terms version;
    plan search-terms-v1 S1. One record per version, no TTL: each acceptance is kept."""
    return f"terms#{owner}#{version}"


def viewer_network(address: str) -> str:
    """The network that counts as one anonymous caller: the IPv6 /64, or the IPv4 address.
    `address` is the CloudFront-Viewer-Address value ("ip:port", IPv6 without brackets)."""
    host = address.rsplit(":", 1)[0] if address.count(":") != 0 else address
    host = host.strip("[]")
    try:
        a = ipaddress.ip_address(host)
    except ValueError:
        raise ApiError("bad_request") from None
    if a.version == 6:
        return str(ipaddress.ip_network(f"{a}/64", strict=False))
    return f"{a}/32"


def anonymous_key(network: str, secret: str, now: float) -> str:
    """HMAC of the network with the UTC day: a new key each day, not linkable across days
    without the secret (public-search-v2 §3; v1 §4.7)."""
    return hmac.new(secret.encode(), f"{day(now)}|{network}".encode(), hashlib.sha256).hexdigest()[:24]


def new_job(kind: str, spec: dict, tier: dict, owner: str, now: float, job_id: str | None = None,
            country: str | None = None) -> dict:
    """A queued job. "dispatch" puts it in the dispatch-lease index (class of the tier);
    lease_until = created makes it claimable at once. "queue" names the queue counter that the
    job holds until it ends. No "ttl": only a final job expires. "country": the caller's
    viewer_country(), only when known (an older item has no such attribute)."""
    if kind not in KINDS:
        raise ValueError(kind)
    queue = QUEUE_OWNER[0] if tier["tier"] == "owner" else QUEUE_SHARED[0]
    return {"id": job_id or uuid7(now), "kind": kind, "tier": tier["tier"], "owner": owner, "status": "queued",
            "spec": json.dumps(spec, separators=(",", ":")), "created": now, "dispatch": tier["dispatch"],
            "lease_until": now, "queue": queue, "attempts": 0, **({"country": country} if country else {})}


def pack_result(text: str) -> bytes:
    """A job result as stored in the item (attribute result_gz): gzip (no name, mtime 0) in a Binary
    attribute. JSON with chunk text gets about 3-4x smaller; Binary counts its raw bytes (no base64)."""
    return gzip.compress(text.encode(), compresslevel=6, mtime=0)


def result_text(item: dict) -> str | None:
    """The result JSON text of a job item: result_gz (gzip Binary), else `result` (text, written
    before compression)."""
    gz = item.get("result_gz")
    if gz is not None:
        return gzip.decompress(bytes(getattr(gz, "value", gz))).decode()
    return item.get("result")


def view(item: dict) -> dict:
    """The caller's view of a job: no owner, worker or queue fields."""
    v = {"job_id": item["id"], "kind": item["kind"], "status": item["status"], "created": item.get("created")}
    if item.get("finished") is not None:
        v["finished"] = item["finished"]
    text = result_text(item) if item.get("status") == "done" else None
    if text:
        v["result"] = json.loads(text)
    if item.get("status") == "error":
        code = item.get("error_code") or "internal"
        v["error"] = {"code": code, "message": ERRORS.get(code, ERRORS["internal"])[1]}
    return v
