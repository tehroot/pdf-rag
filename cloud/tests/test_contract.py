"""The Lambda's real outputs against the broker-only schemas of openapi/search-v1.yaml
(JobAccepted, JobView, PageCopy, BrokerHealth; x-broker-only). web/ generates its types from
the same file, so a drift here would break the UI only at run time."""

from __future__ import annotations

import json
import time
from functools import lru_cache
from pathlib import Path

import pytest
import yaml

from pdfrag_cloud import api, schema
from test_api import call, ev, finish_soon, lam  # noqa: F401 - the lam fixture
from test_jwt import claims, token

CONTRACT = Path(__file__).resolve().parents[2] / "openapi" / "search-v1.yaml"
DOC = "0f0e0d0c-0b0a-4909-8807-060504030201"
BROKER_ONLY = ("JobAccepted", "JobView", "PageCopy", "BrokerHealth")


@lru_cache(maxsize=1)
def contract() -> schema.Schemas:
    d = yaml.safe_load(CONTRACT.read_text())
    return schema.Schemas({"components": {"schemas": d["components"]["schemas"]}})


def valid(name: str, instance) -> None:
    contract().validate(name, instance)


def search_response(rid: str) -> dict:
    """A minimal SearchResponse that the contract accepts (no hits)."""
    return {"request_id": rid, "generation": "g1", "map_generation": None,
            "models": {"text": {"name": "bge"}, "visual": {"name": "colqwen3", "revision": None}},
            "mode": "fusion", "confidence": None, "warnings": [], "hits": [], "visual_depth": 0, "timings": {"total_ms": 1}}


def test_schemas_are_marked_broker_only():
    d = yaml.safe_load(CONTRACT.read_text())["components"]["schemas"]
    for name in BROKER_ONLY:
        assert d[name].get("x-broker-only") is True, name


def test_202_body_is_job_accepted(lam):
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 202
    valid("JobAccepted", body)


def test_job_views_queued_done_error(lam):
    _, acc, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    _, view, _ = call(ev("GET", f"/api/jobs/{acc['job_id']}"))
    valid("JobView", view)                                   # queued
    item = lam.claim(acc["job_id"], "w", time.time())
    _, view, _ = call(ev("GET", f"/api/jobs/{acc['job_id']}"))
    valid("JobView", view)                                   # running
    lam.finish(item, "w", item["attempts"], "done", time.time(),
               result=json.dumps(search_response(acc["job_id"])))
    _, view, _ = call(ev("GET", f"/api/jobs/{acc['job_id']}"))
    assert view["status"] == "done" and "finished" in view
    valid("JobView", view)                                   # done: SearchResponse
    t = finish_soon(lam, status="error", code="query_too_many_rows")
    call(ev("POST", "/api/search", {"query": "radar 2"}))
    t.join()
    err = next(i for i in lam.table.scan()["Items"] if i.get("status") == "error")
    _, view, _ = call(ev("GET", f"/api/jobs/{err['id']}"))
    assert view["error"]["code"] == "query_too_many_rows"
    valid("JobView", view)                                   # error


def test_page_job_view_is_page_copy(lam):
    call(ev("GET", f"/api/page/{DOC}/3", query={"w": "512"}))
    jid = next(i["id"] for i in lam.table.scan()["Items"] if i.get("kind") == "page")
    item = lam.claim(jid, "w", time.time())
    lam.finish(item, "w", item["attempts"], "done", time.time(),
               result=json.dumps({"key": f"pages/{DOC}/3/512.png"}))
    _, view, _ = call(ev("GET", f"/api/jobs/{jid}"))
    valid("JobView", view)
    valid("PageCopy", view["result"])


@pytest.mark.parametrize("auth", [None, "member", "owner"])
def test_health_is_broker_health(lam, auth):
    header = None
    if auth == "member":
        header = "Bearer " + token(claims(**{"cognito:groups": ["members"]}))
    elif auth == "owner":
        header = "Bearer " + token()
    code, body, _ = call(ev("GET", "/api/health", auth=header))
    assert code == 200
    valid("BrokerHealth", body)


def test_broker_errors_are_contract_errors(lam, monkeypatch):
    monkeypatch.setenv("LIMIT_ANONYMOUS_SEARCHES", "0")
    _, body, _ = call(ev("POST", "/api/search", {"query": "x"}))
    assert body["error"]["code"] == "quota_exceeded"
    valid("Error", body)
    _, body, _ = call(ev("GET", "/api/health", auth="Bearer bad.token.x"))
    valid("Error", body)


def test_offline_health_is_broker_health(lam):
    lam.table.delete_item(Key={"id": "workers"})
    body = json.loads(api.handler(ev("GET", "/api/health"))["body"])
    assert body["status"] == "offline"
    valid("BrokerHealth", body)
