"""API Lambda (api.py) against the simulated table and bucket."""

from __future__ import annotations

import json
import threading
import time

import pytest

from conftest import beat
from pdfrag_cloud import api, jobs
from test_jwt import CLIENT, ISS, KEY, claims, jwk, token

SECRET = "o" * 40


@pytest.fixture
def lam(aws, monkeypatch):
    monkeypatch.setenv("ORIGIN_SECRET", SECRET)
    monkeypatch.setenv("ANON_KEY_SECRET", "k" * 40)
    monkeypatch.setenv("USER_POOL_ID", "us-east-1_TEST")
    monkeypatch.setenv("USER_POOL_CLIENT_ID", CLIENT)
    monkeypatch.setattr(api, "WAIT_S", 0.6)
    monkeypatch.setattr(api, "_CLOUD", aws)
    from pdfrag_cloud import jwt

    monkeypatch.setattr(api, "_JWKS", jwt.Jwks(fetch=lambda: {"keys": [jwk(KEY, "k1")]}))
    assert api.issuer() == ISS
    beat(aws)
    return aws


def ev(method: str, path: str, body=None, auth: str | None = None, ip: str = "198.51.100.7:51000",
       origin: str | None = SECRET, query: dict | None = None) -> dict:
    h = {"cloudfront-viewer-address": ip}
    if origin is not None:
        h["x-origin-verify"] = origin
    if auth is not None:
        h["authorization"] = auth
    return {"rawPath": path, "requestContext": {"http": {"method": method, "sourceIp": "130.176.0.1"}},
            "headers": h, "body": json.dumps(body) if body is not None else None, "queryStringParameters": query}


def call(e: dict) -> tuple[int, dict, dict]:
    r = api.handler(e)
    return r["statusCode"], (json.loads(r["body"]) if r.get("body") else {}), r["headers"]


def finish_soon(cloud, result: str = '{"hits":[]}', status: str = "done", code: str | None = None,
                delay: float = 0.15) -> threading.Thread:
    """A fake worker: claims the first job it sees and ends it."""
    def run():
        time.sleep(delay)
        for jid in cloud.poll(time.time()):
            it = cloud.claim(jid, "w", time.time())
            if it:
                cloud.finish(it, "w", it["attempts"], status, time.time(),
                             result=result if status == "done" else None, error_code=code)
                return
    t = threading.Thread(target=run)
    t.start()
    return t


def test_origin_header_required_on_every_route(lam):
    for path in ("/api/health", "/api/search", "/api/jobs/x"):
        assert call(ev("GET", path, origin=None))[0] == 403
        assert call(ev("GET", path, origin="wrong"))[0] == 403


def test_anonymous_search_inline_result(lam):
    t = finish_soon(lam, '{"hits":[{"rank":1}]}')
    code, body, h = call(ev("POST", "/api/search", {"query": "radar"}))
    t.join()
    assert code == 200 and body == {"hits": [{"rank": 1}]}
    assert h["Cache-Control"] == "no-store"


def test_inline_result_with_non_ascii_text_is_valid_utf8_json(lam):
    """The worker stores UTF-8 text (ensure_ascii=False) packed; the Lambda answer is the same text,
    valid UTF-8 JSON with the characters unescaped."""
    from pdfrag_cloud import jobs as j

    text = '{"hits":[{"rank":1,"text":"über σ ΑΒΓ 雷达"}]}'
    t = finish_soon(lam, j.pack_result(text))
    r = api.handler(ev("POST", "/api/search", {"query": "radar"}))
    t.join()
    assert r["statusCode"] == 200 and r["body"] == text
    assert json.loads(r["body"].encode("utf-8"))["hits"][0]["text"] == "über σ ΑΒΓ 雷达"


def test_search_202_when_not_done_and_job_view(lam):
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 202 and body["status"] == "queued"
    code, view, _ = call(ev("GET", f"/api/jobs/{body['job_id']}"))
    assert code == 200 and view["kind"] == "search" and view["status"] == "queued"
    # another caller (other IP) gets the same 404 as an unknown id
    assert call(ev("GET", f"/api/jobs/{body['job_id']}", ip="203.0.113.9:1"))[0] == 404


def test_bad_body_codes(lam):
    assert call(ev("POST", "/api/search", {"query": ""}))[1]["error"]["code"] == "query_empty"
    assert call(ev("POST", "/api/search", {"query": "x", "top_k": 0}))[1]["error"]["code"] == "top_k_out_of_range"
    e = ev("POST", "/api/search")
    e["body"] = "{not json"
    assert call(e)[0] == 400
    e["body"] = json.dumps({"query": "x" * 70_000})
    assert call(e)[0] == 413


def test_home_offline_503_and_nothing_written(lam):
    beat(lam, age=200)
    lam.table.delete_item(Key={"id": "workers"})
    beat(lam, age=200)
    code, body, h = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 503 and body["error"]["code"] == "home_offline" and h["Retry-After"] == "30"
    assert lam.counter(jobs.QUEUE_SHARED[0]) == 0


def test_fresh_heartbeat_with_server_search_not_ready_is_offline(lam):
    lam.table.delete_item(Key={"id": "workers"})
    lam.heartbeat("c240", {"jobs": 0, "ready": False}, time.time())
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 503 and body["error"]["code"] == "home_offline"
    assert json.loads(api.handler(ev("GET", "/api/health"))["body"])["status"] == "offline"
    lam.heartbeat("c240", {"jobs": 0, "ready": True}, time.time())
    assert json.loads(api.handler(ev("GET", "/api/health"))["body"])["status"] == "online"


def test_quota_429_with_limit_reset_and_nothing_written(lam, monkeypatch):
    monkeypatch.setenv("LIMIT_ANONYMOUS_SEARCHES", "2")
    for _ in range(2):
        assert call(ev("POST", "/api/search", {"query": "radar"}))[0] == 202
    code, body, h = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 429 and body["error"]["code"] == "quota_exceeded"
    assert body["error"]["limit"] == 2 and body["error"]["reset_at"] == jobs.next_reset(time.time())
    assert int(h["Retry-After"]) > 0
    assert lam.counter(jobs.QUEUE_SHARED[0]) == 2          # the refused request wrote no job
    # another /64 of the same IPv6 subscriber counts together; another network does not
    assert call(ev("POST", "/api/search", {"query": "x"}, ip="2001:db8:1:2::5:443"))[0] == 202
    assert call(ev("POST", "/api/search", {"query": "x"}, ip="2001:db8:1:2::9:443"))[0] == 202
    assert call(ev("POST", "/api/search", {"query": "x"}, ip="2001:db8:1:2:ffff::1:443"))[0] == 429


def test_limit_zero_refuses_the_first_request(lam, monkeypatch):
    monkeypatch.setenv("LIMIT_ANONYMOUS_SEARCHES", "0")
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 429 and body["error"]["limit"] == 0
    assert lam.counter(jobs.QUEUE_SHARED[0]) == 0


def test_queue_cap_shared_and_owner_reserve(lam, monkeypatch):
    lam.table.put_item(Item={"id": jobs.QUEUE_SHARED[0], "n": jobs.QUEUE_SHARED[1]})
    code, body, h = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 503 and body["error"]["code"] == "busy" and h["Retry-After"] == "10"
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar"}, auth="Bearer " + token()))
    assert code == 202
    item = lam.get_job(body["job_id"])
    assert item["dispatch"] == "o" and item["queue"] == jobs.QUEUE_OWNER[0] and item["tier"] == "owner"


def test_tokens(lam):
    assert call(ev("POST", "/api/search", {"query": "x"}, auth="Bearer bad.token.x"))[1]["error"]["code"] == "unauthorized"
    assert call(ev("POST", "/api/search", {"query": "x"}, auth="Basic abc"))[0] == 401
    no_group = token(claims(**{"cognito:groups": None}))
    assert call(ev("POST", "/api/search", {"query": "x"}, auth="Bearer " + no_group))[0] == 401
    member = token(claims(**{"cognito:groups": ["members"]}))
    code, body, _ = call(ev("GET", "/api/health", auth="Bearer " + member))
    assert code == 200 and body["tier"] == "member" and body["limits"] == {"searches": 500, "pages": 20000}


def test_owner_job_is_polled_first(lam):
    call(ev("POST", "/api/search", {"query": "anon"}))
    _, body, _ = call(ev("POST", "/api/search", {"query": "owner"}, auth="Bearer " + token()))
    assert lam.poll(time.time() + 1) == [body["job_id"]]


def test_health(lam):
    code, body, _ = call(ev("GET", "/api/health"))
    assert code == 200 and body["status"] == "online" and body["tier"] == "anonymous"
    assert body["limits"] == {"searches": 250, "pages": 10000} and body["queue"]["cap"] == jobs.QUEUE_SHARED[1] == 128


def test_page_existing_302_and_counted(lam):
    doc = "0f0e0d0c-0b0a-4909-8807-060504030201"
    lam.put_page(f"pages/{doc}/3/512.png", b"png")
    code, _, h = call(ev("GET", f"/api/page/{doc}/3", query={"w": "512"}))
    assert code == 302 and h["Location"] == f"/pages/{doc}/3/512.png"
    _, body, _ = call(ev("GET", "/api/health"))
    assert body["used"]["pages"] == 1


def test_page_missing_job_then_302_and_dedupe(lam):
    doc = "0f0e0d0c-0b0a-4909-8807-060504030201"
    t0 = time.time()
    code, body, h = call(ev("GET", f"/api/page/{doc}/3"))
    # finding 16: no wait in the Lambda, 503 at once
    assert code == 503 and body["error"]["code"] == "busy" and h["Retry-After"] == "1"
    assert time.time() - t0 < 0.5
    # the second request uses the same job (pointer), no second job
    call(ev("GET", f"/api/page/{doc}/3"))
    assert len(lam.poll(time.time() + 1)) == 1
    finish_soon(lam, '{"key":"x"}', delay=0).join()
    code, _, h = call(ev("GET", f"/api/page/{doc}/3"))
    assert code == 302 and h["Location"] == f"/pages/{doc}/3/1024.png"


def test_page_retries_of_the_paying_caller_are_free(lam):
    """503 at once, retries until 302, then the copy is in S3: the caller pays one page unit.
    Another caller pays for each of its own requests."""
    doc = "0f0e0d0c-0b0a-4909-8807-060504030201"
    for _ in range(3):
        assert call(ev("GET", f"/api/page/{doc}/4", query={"w": "512"}))[0] == 503
    assert call(ev("GET", f"/api/page/{doc}/4", query={"w": "512"}, ip="203.0.113.9:1"))[0] == 503  # other: pays
    finish_soon(lam, '{"key":"x"}', delay=0).join()
    assert call(ev("GET", f"/api/page/{doc}/4", query={"w": "512"}))[0] == 302       # job done: free
    lam.put_page(f"pages/{doc}/4/512.png", b"png")
    assert call(ev("GET", f"/api/page/{doc}/4", query={"w": "512"}))[0] == 302       # in S3, pointer: free
    assert call(ev("GET", "/api/health"))[1]["used"]["pages"] == 1
    assert call(ev("GET", f"/api/page/{doc}/4", query={"w": "512"}, ip="203.0.113.9:1"))[0] == 302
    assert call(ev("GET", "/api/health", ip="203.0.113.9:1"))[1]["used"]["pages"] == 2


def test_page_job_error_passes_through_at_once(lam):
    doc = "0f0e0d0c-0b0a-4909-8807-060504030201"
    assert call(ev("GET", f"/api/page/{doc}/5"))[0] == 503
    finish_soon(lam, status="error", code="not_found", delay=0).join()
    code, body, _ = call(ev("GET", f"/api/page/{doc}/5"))
    assert code == 404 and body["error"]["code"] == "not_found"


def test_page_bad_input(lam):
    assert call(ev("GET", "/api/page/not-a-uuid/3"))[0] == 400
    assert call(ev("GET", "/api/page/0f0e0d0c-0b0a-4909-8807-060504030201/3", query={"w": "300"}))[0] == 400


def test_overlay_only_for_own_done_search(lam):
    t = finish_soon(lam)
    _, _, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    t.join()
    rid = next(i["id"] for i in lam.table.scan()["Items"] if i.get("kind") == "search")
    doc = "0f0e0d0c-0b0a-4909-8807-060504030201"
    assert call(ev("GET", f"/api/overlay/{rid}/{doc}/2", ip="203.0.113.9:1"))[0] == 404   # other caller
    # finding 16: no wait in the Lambda; 202 at once, then the client polls the job
    code, body, h = call(ev("GET", f"/api/overlay/{rid}/{doc}/2"))
    assert code == 202 and h["Retry-After"] == "1"
    finish_soon(lam, '{"h":1}', delay=0).join()
    code, view, _ = call(ev("GET", f"/api/jobs/{body['job_id']}"))
    assert code == 200 and view["kind"] == "overlay" and view["status"] == "done" and view["result"] == {"h": 1}


def test_overlay_with_a_wait_answers_200(lam, monkeypatch):
    monkeypatch.setattr(api, "OVERLAY_WAIT_S", 0.6)
    t = finish_soon(lam)
    call(ev("POST", "/api/search", {"query": "radar"}))
    t.join()
    rid = next(i["id"] for i in lam.table.scan()["Items"] if i.get("kind") == "search")
    t = finish_soon(lam, '{"h":2}')
    code, body, _ = call(ev("GET", f"/api/overlay/{rid}/0f0e0d0c-0b0a-4909-8807-060504030201/2"))
    t.join()
    assert code == 200 and body == {"h": 2}


# --- finding 16: transaction conflicts on the counters -----------------------------------------
def tx_conflict(reasons=("TransactionConflict", "TransactionConflict", "None", "None")):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": "TransactionCanceledException", "Message": "Transaction cancelled"},
                        "CancellationReasons": [{"Code": r} for r in reasons]}, "TransactWriteItems")


def update_conflict():
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": "TransactionConflictException",
                                  "Message": "Transaction is ongoing for the item"}}, "UpdateItem")


def flaky(monkeypatch, obj, name, fails: int, exc):
    """obj.name raises exc for the first n["fails"] calls, then calls the real method. A test sets
    n["calls"] and n["fails"] again for its next step (no monkeypatch.undo: it also undoes the fixture)."""
    real, n = getattr(obj, name), {"calls": 0, "fails": fails}

    def f(*a, **kw):
        n["calls"] += 1
        if n["calls"] <= n["fails"]:
            raise exc()
        return real(*a, **kw)

    monkeypatch.setattr(obj, name, f)
    return n


@pytest.fixture
def no_jitter(monkeypatch):
    from pdfrag_cloud import aws as aws_mod

    monkeypatch.setattr(aws_mod, "CONFLICT_JITTER_S", (0.0, 0.0))


def test_submit_retries_a_conflict(lam, monkeypatch, no_jitter):
    n = flaky(monkeypatch, lam.ddb, "transact_write_items", 2, tx_conflict)
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 202 and n["calls"] == 3                    # 2 conflicts, the 3rd try writes
    assert call(ev("GET", "/api/health"))[1]["used"]["searches"] == 1


def test_submit_conflict_after_all_tries_is_503_not_500(lam, monkeypatch, no_jitter):
    n = flaky(monkeypatch, lam.ddb, "transact_write_items", 99, tx_conflict)
    code, body, h = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 503 and body["error"]["code"] == "busy" and h["Retry-After"] == "1"
    assert n["calls"] == 3
    assert not [i for i in lam.table.scan()["Items"] if i.get("kind")]  # no job written
    assert call(ev("GET", "/api/health"))[1]["used"]["searches"] == 0


def test_conflict_with_a_failed_condition_is_still_the_quota(lam, monkeypatch, no_jitter):
    """A cancelled transaction with ConditionalCheckFailed on the quota counter stays 429."""
    flaky(monkeypatch, lam.ddb, "transact_write_items", 99,
          lambda: tx_conflict(("ConditionalCheckFailed", "TransactionConflict", "None", "None")))
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 429 and body["error"]["code"] == "quota_exceeded"


def test_count_only_retries_a_conflict_then_503(lam, monkeypatch, no_jitter):
    doc = "0f0e0d0c-0b0a-4909-8807-060504030201"
    lam.put_page(f"pages/{doc}/3/512.png", b"png")
    n = flaky(monkeypatch, lam.table, "update_item", 2, update_conflict)
    assert call(ev("GET", f"/api/page/{doc}/3", query={"w": "512"}))[0] == 302 and n["calls"] == 3
    n.update(calls=0, fails=99)
    code, body, h = call(ev("GET", f"/api/page/{doc}/3", query={"w": "512"}))
    assert code == 503 and body["error"]["code"] == "busy" and h["Retry-After"] == "1" and n["calls"] == 3


def test_worker_error_code_passes_through(lam):
    t = finish_soon(lam, status="error", code="query_too_many_rows")
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    t.join()
    assert code == 400 and body["error"]["code"] == "query_too_many_rows"


def test_unknown_routes_404(lam):
    assert call(ev("GET", "/api/nothing"))[0] == 404
    assert call(ev("DELETE", "/api/search"))[0] == 404


def test_one_log_line_per_request_with_the_route_template_only(lam, capsys):
    """Finding 16 follow-up: route, status, ms and the Lambda request id; no path ids, address or caller."""
    class Ctx:
        aws_request_id = "11111111-2222-3333-4444-555555555555"

        def get_remaining_time_in_millis(self):
            return 10_000

    doc = "0f0e0d0c-0b0a-4909-8807-060504030201"
    lam.put_page(f"pages/{doc}/3/512.png", b"png")
    e = ev("GET", f"/api/page/{doc}/3", query={"w": "512"}, ip="198.51.100.77:4000")
    e["routeKey"] = "GET /api/page/{doc_id}/{page}"
    capsys.readouterr()
    assert api.handler(e, Ctx())["statusCode"] == 302
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith('{"req"')]
    assert len(lines) == 1
    assert lines[0]["route"] == "GET /api/page/{doc_id}/{page}" and lines[0]["status"] == 302
    assert lines[0]["rid"] == Ctx.aws_request_id and 0 <= lines[0]["ms"] < 5000
    assert set(lines[0]) == {"req", "route", "status", "ms", "rid"}
    assert doc not in json.dumps(lines[0]) and "198.51.100" not in json.dumps(lines[0])
    # refused requests are logged too (403 without the origin header), without a route key
    capsys.readouterr()
    api.handler(ev("GET", "/api/health", origin=None))
    line = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith('{"req"')][0]
    assert line["status"] == 403 and line["route"] == "-" and line["rid"] is None


# --- finding 17: the client and the first connection in the init phase ---------------------------
def test_warm_in_init_only_in_a_lambda(aws, monkeypatch):
    monkeypatch.setattr(api, "_CLOUD", None)
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
    assert api.warm_in_init() is False and api._CLOUD is None          # tests and the worker: nothing
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "pdf-rag-api")
    from botocore.client import BaseClient

    calls = []
    real = BaseClient._make_api_call

    def counted(self, op, params):
        calls.append(op)
        return real(self, op, params)

    monkeypatch.setattr(BaseClient, "_make_api_call", counted)
    assert api.warm_in_init() is True and api._CLOUD is not None        # the client is made once
    assert calls == []                                                   # no network call in init
    assert api.cloud() is api._CLOUD


def test_warm_in_init_fault_does_not_stop_the_lambda(monkeypatch):
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "pdf-rag-api")
    monkeypatch.setattr(api, "_CLOUD", None)

    def broken():
        raise RuntimeError("no network in init")

    monkeypatch.setattr(api, "cloud", broken)
    assert api.warm_in_init() is False and api._CLOUD is None           # the first request tries again


# --- alarm A6: the heartbeat-only path of the EventBridge schedule --------------------------------
def test_heartbeat_event_emits_the_metric_and_writes_nothing(lam, capsys):
    before = lam.table.scan()["Items"]
    assert api.handler({"pdfrag_heartbeat": True}) == {"online": True}
    out = capsys.readouterr().out
    assert '"HeartbeatAgeS"' in out and '{"req":"heartbeat","online":true' in out
    assert '"req":"api"' not in out                                      # no route log line
    assert lam.table.scan()["Items"] == before                             # no quota, job or counter


def test_heartbeat_path_is_not_reachable_from_http(lam):
    """An HTTP API event always has requestContext and routeKey; extra keys never match."""
    assert not api.is_heartbeat_event({"pdfrag_heartbeat": True, "routeKey": "GET /api/health"})
    assert not api.is_heartbeat_event({"pdfrag_heartbeat": True, "requestContext": {}})
    assert not api.is_heartbeat_event({"pdfrag_heartbeat": "true"})
    assert not api.is_heartbeat_event(ev("GET", "/api/health"))
    code, body, _ = call(ev("GET", "/api/health"))                         # a normal request still works
    assert code == 200 and body["status"] == "online"


# --- viewer country (plan viewer-country: country only, ISO 3166-1 alpha-2) ------------------------

def test_viewer_country_values():
    from pdfrag_cloud import jobs as j

    assert j.viewer_country("US") == "US" and j.viewer_country(" DE ") == "DE"
    for bad in (None, "", "us", "USA", "U1", "US-CA", "4", "ÜS"):
        assert j.viewer_country(bad) is None


def test_caller_reads_the_cloudfront_country_header(lam):
    """HTTP API payload 2.0 gives lower-case header names; the policy AllViewerExceptHostHeader adds
    cloudfront-viewer-country next to cloudfront-viewer-address. Other location headers are ignored."""
    e = ev("POST", "/api/search", {"query": "radar"})
    e["headers"].update({"cloudfront-viewer-country": "NL", "cloudfront-viewer-country-region": "NH",
                         "cloudfront-viewer-city": "Amsterdam", "cloudfront-viewer-postal-code": "1011",
                         "cloudfront-viewer-latitude": "52.37", "cloudfront-viewer-asn": "1136"})
    who = api.caller(e, time.time())
    assert who["country"] == "NL"
    assert api.caller(ev("GET", "/api/health"), time.time())["country"] is None   # no header


def test_submit_stores_country_on_the_job_item_all_tiers(lam):
    now = time.time()
    for tier, owner in (("anonymous", "k#a"), ("member", "u#m"), ("owner", "u#o")):
        who = {"tier": jobs.TIERS[tier], "owner": owner, "sub": None, "country": "JP"}
        _, item = api.submit(lam, "search", {"query": "radar"}, who, "s", now)
        assert lam.get_job(item["id"])["country"] == "JP"
    who = {"tier": jobs.TIERS["anonymous"], "owner": "k#b", "sub": None, "country": None}
    _, item = api.submit(lam, "page", {"doc_id": "d", "page": 1, "w": 512}, who, "p", now)
    assert "country" not in lam.get_job(item["id"])                 # unknown: no attribute
