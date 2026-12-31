"""API Lambda pdf-rag-api (HTTP API, payload format 2.0). public-search-v2 §2–§3.

Routes (CloudFront sends /api/* here; there is no JWT authorizer, so anonymous calls pass):
  POST /api/search                           PublicSearchRequest -> 200 SearchResponse or 202 job
  GET  /api/page/{doc_id}/{page}?w=          302 to /pages/{doc_id}/{page}/{w}.png; 503 at once while it is made
  GET  /api/overlay/{request_id}/{doc}/{page} the caller's own search job -> 200 Overlay or 202 job (at once)
  GET  /api/jobs/{id}                        the caller's own job
  GET  /api/health                           status, queue, the caller's tier, limits and use today

Order per request: origin header (all routes) -> token, if one is sent (401 when not valid,
never a fall-back to anonymous) -> tier -> checks (search: the search terms, 403 terms_required)
-> home heartbeat (503 home_offline) -> one transaction (quota + queue slot + job [+ the account's
terms record]). Refused = nothing written.

Search terms (docs/plans/search-terms-v1.md §5): TERMS_VERSIONS (comma list) are the versions the
API accepts; TERMS_REQUIRED=true refuses a search with no accepted version. A body field `terms`
marks one search; a signed-in account's first marked search also records the acceptance, and
later searches of that account need no field.

Lambda time (finding 16): the account's Lambda concurrency is shared with roman. A request holds one
Lambda while it waits for its job: search up to WAIT_S, page up to PAGE_WAIT_S, overlay up to
OVERLAY_WAIT_S (the stack sets them); then 202 (search, overlay) or 503 + Retry-After 1 (page), and the
client asks again. The route throttles in infra/lib/api-stack.ts (ROUTE_LIMITS,
docs/plans/api-limits-v2.md §4) keep the sum of (burst + rate x hold time) within the budget given
there.
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import time

from . import jobs, schema
from .jobs import ApiError

WAIT_S = float(os.environ.get("WAIT_S", "5"))                   # search: then 202 + job polling
PAGE_WAIT_S = float(os.environ.get("PAGE_WAIT_S", "0"))         # page: then 503 busy + Retry-After
OVERLAY_WAIT_S = float(os.environ.get("OVERLAY_WAIT_S", "0"))   # overlay: then 202 + job polling
PAGE_RETRY_AFTER = "1"
WAIT_STEP_S = 0.2
OFFLINE_S = 90
TERMS_DEFAULT = "terms-v1"

_CLOUD = None
_JWKS = None


def cloud():
    global _CLOUD
    if _CLOUD is None:
        from .aws import Cloud

        _CLOUD = Cloud()
    return _CLOUD


def jwks():
    global _JWKS
    if _JWKS is None:
        from .jwt import Jwks

        _JWKS = Jwks(f"{issuer()}/.well-known/jwks.json")
    return _JWKS


def issuer() -> str:
    return f"https://cognito-idp.{os.environ.get('AWS_REGION', 'us-east-1')}.amazonaws.com/{os.environ['USER_POOL_ID']}"


def limit(tier: str, unit: str) -> int:
    """Daily limit; the stack can override the defaults (environment LIMIT_<TIER>_<SEARCHES|PAGES>)."""
    field = "searches" if unit == "s" else "pages"
    return int(os.environ.get(f"LIMIT_{tier.upper()}_{field.upper()}", jobs.TIERS[tier][field]))


# --- metrics (CloudWatch embedded metric format; low cardinality) ------------------------------
def metric(name: str, value: float, unit: str = "Count", **dims: str) -> None:
    doc = {"_aws": {"Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [{"Namespace": "pdf-rag-api", "Dimensions": [sorted(dims)] if dims else [[]],
                                           "Metrics": [{"Name": name, "Unit": unit}]}]},
           name: value, **dims}
    print(json.dumps(doc, separators=(",", ":")))


# --- responses ---------------------------------------------------------------------------------
def resp(status: int, body=None, headers: dict | None = None, raw: str | None = None) -> dict:
    h = {"Cache-Control": "no-store", **(headers or {})}
    if body is not None or raw is not None:
        h["Content-Type"] = "application/json"
    return {"statusCode": status, "headers": h,
            "body": raw if raw is not None else (json.dumps(body, separators=(",", ":")) if body is not None else "")}


def err(e: ApiError) -> dict:
    return resp(e.status, e.body(), e.headers)


# --- caller ------------------------------------------------------------------------------------
def header(event: dict, name: str) -> str:
    return (event.get("headers") or {}).get(name.lower()) or ""


def origin_ok(event: dict) -> bool:
    """CloudFront adds X-Origin-Verify to every API request (roman's OriginSecret). Without it a
    request came around CloudFront. ORIGIN_CHECK=off only in tests."""
    if os.environ.get("ORIGIN_CHECK", "enforce") == "off":
        return True
    secret = os.environ.get("ORIGIN_SECRET", "")
    got = header(event, "x-origin-verify")
    return bool(secret) and hmac.compare_digest(got.encode(), secret.encode())


def caller(event: dict, now: float) -> dict:
    """{"tier": <TIERS entry>, "owner": the job owner key, "sub": ... or None, "country": ... or None}.
    ApiError 401 for a token that is sent and not valid."""
    auth = header(event, "authorization")
    if auth:
        from .jwt import TokenError, groups, verify

        if not auth.startswith("Bearer "):
            raise ApiError("unauthorized")
        try:
            claims = verify(auth[7:].strip(), jwks(), issuer(), os.environ["USER_POOL_CLIENT_ID"], now)
        except TokenError as e:
            print(f"token refused: {e}")       # the reason stays in the log
            raise ApiError("unauthorized") from None
        g = groups(claims)
        if "owner" in g:
            tier = jobs.TIERS["owner"]
        elif "members" in g:
            tier = jobs.TIERS["member"]
        else:
            print("token refused: no owner or members group")
            raise ApiError("unauthorized")
        return {"tier": tier, "owner": "u#" + claims["sub"], "sub": claims["sub"], "country": country(event)}
    address = header(event, "cloudfront-viewer-address") or ((event.get("requestContext") or {})
                                                              .get("http") or {}).get("sourceIp", "")
    key = jobs.anonymous_key(jobs.viewer_network(address), os.environ["ANON_KEY_SECRET"], now)
    return {"tier": jobs.TIERS["anonymous"], "owner": "k#" + key, "sub": None, "country": country(event)}


def country(event: dict) -> str | None:
    """The viewer's country from CloudFront. The /api/* behavior uses the managed origin request
    policy AllViewerExceptHostHeader, which adds the viewer location headers (HTTP API payload 2.0:
    lower-case names), as it adds cloudfront-viewer-address above."""
    return jobs.viewer_country(header(event, "cloudfront-viewer-country"))


def online(c, now: float) -> tuple[bool, float | None]:
    """A worker is online when its heartbeat is at most OFFLINE_S old and it did not report
    `ready: false` (its server-search did not answer /healthz). No `ready` field = ready."""
    seen = [float(w.get("seen", 0)) for w in c.workers().values() if w.get("ready", True) is not False]
    age = now - max(seen) if seen else None
    if age is not None:
        metric("HeartbeatAgeS", round(age, 1), "Seconds")
    return age is not None and age <= OFFLINE_S, age


def quota_error(who: dict, unit: str, now: float) -> ApiError:
    reset = jobs.next_reset(now)
    metric("Refused", 1, Reason="quota")
    return ApiError("quota_exceeded", {"limit": limit(who["tier"]["tier"], unit), "reset_at": reset},
                    {"Retry-After": str(max(1, reset - int(now)))})


def submit(c, kind: str, spec: dict, who: dict, unit: str, now: float, page_pointer: str | None = None,
           job_id: str | None = None, terms: str | None = None) -> tuple[str, dict | None]:
    """Write a job (quota + queue + job [+ page pointer] [+ the account's terms record]).
    ("ok", item) or ("pointer", None)."""
    if not online(c, now)[0]:
        metric("Refused", 1, Reason="offline")
        raise ApiError("home_offline", headers={"Retry-After": "30"})
    tier = who["tier"]
    item = jobs.new_job(kind, spec, tier, who["owner"], now, job_id, who.get("country"))
    queue = jobs.QUEUE_OWNER if tier["tier"] == "owner" else jobs.QUEUE_SHARED
    res = c.submit(item, (jobs.quota_key(tier["tier"], unit, who["owner"], now), limit(tier["tier"], unit)),
                   queue, now, page_pointer, terms)
    if res == "quota":
        raise quota_error(who, unit, now)
    if res == "queue":
        metric("Refused", 1, Reason="queue_full")
        raise ApiError("busy", headers={"Retry-After": "10"})
    if res == "pointer":
        return "pointer", None
    metric("Jobs", 1, Tier=tier["tier"])
    return "ok", item


def wait(c, jid: str, context=None, limit_s: float | None = None) -> dict | None:
    """Read the job (strongly consistent) every 0.2 s until it is final or limit_s (default WAIT_S)
    passed. With limit_s 0: one read."""
    limit_s = WAIT_S if limit_s is None else limit_s
    t0 = time.time()
    while True:
        item = c.get_job(jid)
        if item is None or item.get("status") in jobs.FINAL:
            if item is not None and item.get("status") == "done":
                metric("WaitMs", round((time.time() - t0) * 1000), "Milliseconds")
                if item.get("started") and item.get("finished"):
                    metric("ClaimToDoneMs", round((item["finished"] - item["started"]) * 1000), "Milliseconds")
            return item
        left = limit_s - (time.time() - t0)
        if context is not None:
            left = min(left, context.get_remaining_time_in_millis() / 1000 - 1.5)
        if left <= 0:
            return item
        time.sleep(min(WAIT_STEP_S, left))


def job_error(item: dict) -> ApiError:
    return ApiError(item.get("error_code") if item.get("error_code") in jobs.ERRORS else "internal")


def accepted(item: dict) -> dict:
    return resp(202, {"job_id": item["id"], "status": item["status"]}, {"Retry-After": "1"})


# --- routes ------------------------------------------------------------------------------------
def body_json(event: dict) -> dict:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8", "replace")
    if len(raw.encode()) > jobs.MAX_BODY_BYTES:
        raise ApiError("body_too_large")
    try:
        b = json.loads(raw or "null")
    except json.JSONDecodeError:
        raise ApiError("bad_request") from None
    if not isinstance(b, dict):
        raise ApiError("bad_request")
    return b


def terms_versions() -> list[str]:
    """The search-terms versions that the API accepts (TERMS_VERSIONS, comma list)."""
    return [v.strip() for v in os.environ.get("TERMS_VERSIONS", TERMS_DEFAULT).split(",") if v.strip()]


def terms_required() -> bool:
    return os.environ.get("TERMS_REQUIRED", "false").lower() == "true"


def search_terms(c, body: dict, who: dict) -> tuple[str | None, str | None, bool]:
    """(version, source, record) for one search: the accepted version or None, "request" or
    "account", and whether this search writes the account record. ApiError 403 terms_required:
    a version that is not accepted, or (TERMS_REQUIRED) no accepted version at all."""
    accepted = terms_versions()
    sent = body.get("terms")
    if sent is not None:
        if sent not in accepted:
            metric("Refused", 1, Reason="terms")
            raise ApiError("terms_required")
        record = who["sub"] is not None and not c.terms_accepted(who["owner"], sent)
        return sent, "request", record
    rec = terms_accepted(c, who)
    if rec is not None:
        return rec, "account", False
    if terms_required():
        metric("Refused", 1, Reason="terms")
        raise ApiError("terms_required")
    return None, None, False


def search(event: dict, who: dict, now: float, context) -> dict:
    body = body_json(event)
    try:
        schema.bundled().validate("PublicSearchRequest", body)
    except schema.Invalid as e:
        raise ApiError(schema.search_error_code(e)) from None
    c = cloud()
    version, source, record = search_terms(c, body, who)   # before the quota: a refusal writes nothing
    spec = body if version is None else {**body, "terms": version, "terms_source": source}
    _, item = submit(c, "search", spec, who, "s", now, terms=version if record else None)
    done = wait(c, item["id"], context)
    if done is None or done["status"] not in jobs.FINAL:
        return accepted(done or item)
    if done["status"] == "error":
        raise job_error(done)
    return resp(200, raw=jobs.result_text(done))


def page(event: dict, who: dict, now: float, context, doc_id: str, page_s: str) -> dict:
    q = event.get("queryStringParameters") or {}
    try:
        w = int(q.get("w", 1024))
        page_no = int(page_s)
    except ValueError:
        raise ApiError("bad_request") from None
    if not jobs.DOC_ID_RE.match(doc_id) or not 1 <= page_no <= jobs.MAX_PAGE or w not in jobs.PAGE_WIDTHS:
        raise ApiError("bad_request")
    key = f"pages/{doc_id}/{page_no}/{w}.png"
    location = {"Location": "/" + key}
    c = cloud()
    unit_quota = (jobs.quota_key(who["tier"]["tier"], "p", who["owner"], now), limit(who["tier"]["tier"], "p"))
    pointer = f"pj#{doc_id}#{page_no}#{w}"

    def pay(ptr: dict | None) -> None:
        """One page unit, except for the caller that paid for the job that makes this page: its
        retries (503 at once, then again until 302) are free while the pointer lives."""
        if ptr is not None and ptr.get("owner") == who["owner"]:
            return
        if not c.count_only(unit_quota, now):
            raise quota_error(who, "p", now)

    if c.page_exists(key):
        pay(c.page_pointer(pointer, now))
        return resp(302, headers={**location, "Cache-Control": "public, max-age=5"})
    ptr = c.page_pointer(pointer, now)
    if ptr is None:
        res, item = submit(c, "page", {"doc_id": doc_id, "page": page_no, "w": w}, who, "p", now, pointer)
        if res == "ok":
            jid = item["id"]
        else:                        # another caller wrote the pointer first: pay, then use that job
            ptr = c.page_pointer(pointer, now)
            pay(ptr)
            jid = ptr["job"] if ptr else None
    else:                            # a job makes this page now (this caller's or another's)
        pay(ptr)
        jid = ptr["job"]
    done = wait(c, jid, context, PAGE_WAIT_S) if jid else None
    if done is not None and done["status"] == "done":
        return resp(302, headers={**location, "Cache-Control": "public, max-age=5"})
    if done is not None and done["status"] == "error":
        raise job_error(done)
    return resp(503, ApiError("busy").body(), {"Retry-After": PAGE_RETRY_AFTER})


def overlay(event: dict, who: dict, now: float, context, rid: str, doc_id: str, page_s: str) -> dict:
    try:
        page_no = int(page_s)
    except ValueError:
        raise ApiError("bad_request") from None
    if not jobs.REQUEST_ID_RE.match(rid) or not jobs.DOC_ID_RE.match(doc_id) or not 1 <= page_no <= jobs.MAX_PAGE:
        raise ApiError("bad_request")
    c = cloud()
    s = c.get_job(rid)
    # Only the caller's own, finished search (any other case: the same 404 as an unknown id).
    if s is None or s.get("kind") != "search" or s.get("owner") != who["owner"] or s.get("status") != "done":
        raise ApiError("not_found")
    _, item = submit(c, "overlay", {"request_id": rid, "doc_id": doc_id, "page": page_no}, who, "p", now)
    done = wait(c, item["id"], context, OVERLAY_WAIT_S)
    if done is None or done["status"] not in jobs.FINAL:
        return accepted(done or item)
    if done["status"] == "error":
        raise job_error(done)
    return resp(200, raw=jobs.result_text(done))


def job(who: dict, jid: str) -> dict:
    if not jobs.REQUEST_ID_RE.match(jid):
        raise ApiError("not_found")
    item = cloud().get_job(jid)
    if item is None or item.get("owner") != who["owner"] or item.get("kind") not in jobs.KINDS:
        raise ApiError("not_found")
    return resp(200, jobs.view(item))


def health(who: dict, now: float) -> dict:
    c = cloud()
    ok, _ = online(c, now)
    t = who["tier"]["tier"]
    shared = c.counter(jobs.QUEUE_SHARED[0])
    metric("QueueDepth", shared)
    used = {u: c.counter(jobs.quota_key(t, u, who["owner"], now)) for u in ("s", "p")}
    body = {"status": "online" if ok else "offline",
            "queue": {"jobs": shared, "cap": jobs.QUEUE_SHARED[1]},
            "tier": t,
            "limits": {"searches": limit(t, "s"), "pages": limit(t, "p")},
            "used": {"searches": used["s"], "pages": used["p"]},
            "reset_at": jobs.next_reset(now),
            "terms_accepted": terms_accepted(c, who)}
    if t == "owner":
        qs_item = c.get_job("s#query-stats")
        if isinstance(qs_item, dict) and isinstance(qs_item.get("data"), str):
            try:
                body["query_stats"] = json.loads(qs_item["data"])
            except ValueError:
                pass
    return resp(200, body)


def terms_accepted(c, who: dict) -> str | None:
    """The first version in TERMS_VERSIONS that a signed-in account accepted, or None (one read
    per accepted version; normally one)."""
    if who["sub"] is None:
        return None
    return next((v for v in terms_versions() if c.terms_accepted(who["owner"], v)), None)


def route(event: dict, context=None) -> dict:
    if not origin_ok(event):
        print("ORIGIN_CHECK request without the CloudFront origin header")
        return resp(403, ApiError("not_found").body())
    now = time.time()
    method = ((event.get("requestContext") or {}).get("http") or {}).get("method", "GET")
    parts = (event.get("rawPath") or "/").rstrip("/").split("/")[1:]
    if parts[:1] != ["api"] or len(parts) < 2:
        raise ApiError("not_found")
    who = caller(event, now)
    p = parts[1:]
    if p == ["search"] and method == "POST":
        return search(event, who, now, context)
    if p[0] == "page" and len(p) == 3 and method == "GET":
        return page(event, who, now, context, p[1], p[2])
    if p[0] == "overlay" and len(p) == 4 and method == "GET":
        return overlay(event, who, now, context, p[1], p[2], p[3])
    if p[0] == "jobs" and len(p) == 2 and method == "GET":
        return job(who, p[1])
    if p == ["health"] and method == "GET":
        return health(who, now)
    raise ApiError("not_found")


HEARTBEAT_EVENT = {"pdfrag_heartbeat": True}


def is_heartbeat_event(event) -> bool:
    """The EventBridge schedule (infra ApiStack rule pdf-rag-heartbeat) sends exactly this object.
    An HTTP API event always has requestContext and routeKey, so no web request matches."""
    return isinstance(event, dict) and event == HEARTBEAT_EVENT


def heartbeat() -> dict:
    """Alarm A6 (worker silent): every 5 min, read the worker heartbeat and emit HeartbeatAgeS, also
    when no API request arrives. Reads only: no quota, no job, no counter."""
    ok, age = online(cloud(), time.time())
    print(json.dumps({"req": "heartbeat", "online": ok, "age_s": None if age is None else round(age, 1)},
                     separators=(",", ":")))
    return {"online": ok}


def handler(event: dict, context=None) -> dict:
    if is_heartbeat_event(event):
        return heartbeat()
    t0 = time.time()
    r = _handle(event, context)
    log_request(event, context, r, t0)
    return r


def log_request(event: dict, context, r: dict, t0: float) -> None:
    """One log line per request, for the run time of each route (the hold times of the route
    throttles in infra/lib/api-stack.ts). Only the route template, never the path with its ids, the
    address or the caller. Logs Insights:
      filter req = "api" | stats count(), pct(ms, 50), pct(ms, 99), max(ms) by route
    """
    try:
        print(json.dumps({"req": "api", "route": event.get("routeKey") or "-", "status": r.get("statusCode"),
                          "ms": round((time.time() - t0) * 1000, 1),
                          "rid": getattr(context, "aws_request_id", None)}, separators=(",", ":")))
    except Exception:  # noqa: BLE001 - a log line never changes the answer
        pass


def _handle(event: dict, context=None) -> dict:
    try:
        return route(event, context)
    except ApiError as e:
        if e.code == "unauthorized":
            metric("Refused", 1, Reason="unauthorized")
        return err(e)
    except jobs.Conflict:  # parallel writes on the same counter, still after the retries: never 500
        metric("Refused", 1, Reason="conflict")
        return err(ApiError("busy", headers={"Retry-After": "1"}))
    except Exception as e:  # noqa: BLE001 - the client gets the fixed internal text only
        print(f"ERROR {type(e).__name__}: {e}")
        return err(ApiError("internal"))


def warm_in_init() -> bool:
    """Finding 17 (docs/plans/api-limits-v2.md §2, measured 2026-12-17): the first request on a new
    Lambda container took about 3.4 s more than a warm one (health p50 3,487 ms against 49 ms; the
    init phase only about 110 ms). That time is the boto3 import, the DynamoDB resource and S3 client
    (botocore loads the service models) and the first TLS connection, all inside the first request
    and inside the route hold times. In a Lambda (AWS_LAMBDA_FUNCTION_NAME set) the init phase now
    imports boto3 and makes the client (the service models load here). It makes no network call:
    the init phase has a 10 s limit and the client has the default 60 s timeouts, so a hung read
    would cost more than it saves. The first request opens the connection (about 0.1 s).
    A fault here never stops the Lambda: the first request tries again. True when the client is ready."""
    global _CLOUD
    if not os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        return False
    try:
        cloud()
        return True
    except Exception:  # noqa: BLE001 - see above
        _CLOUD = None
        return False


warm_in_init()
