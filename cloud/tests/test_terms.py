"""The search terms (docs/plans/search-terms-v1.md §5): the body field `terms`, 403 terms_required,
the account record (S1) and `terms_accepted` in the health answer."""

from __future__ import annotations

import json
import time

import boto3
import pytest

from conftest import BUCKET, REGION
from pdfrag_cloud import api, jobs, worker
from test_api import call, ev, lam  # noqa: F401 - the lam fixture
from test_jwt import claims, token
from test_worker import claim, server, w  # noqa: F401 - the server and w fixtures

OWNER = "Bearer " + token()                                         # sub abc-123, group owner
MEMBER = "Bearer " + token(claims(sub="mem-9", **{"cognito:groups": ["members"]}))


def spec_of(cloud, jid: str) -> dict:
    return json.loads(cloud.get_job(jid)["spec"])


def record(cloud, owner: str, version: str = "terms-v1") -> dict | None:
    return cloud.table.get_item(Key={"id": jobs.terms_key(owner, version)}, ConsistentRead=True).get("Item")


def nothing_written(cloud, owner: str, tier: str = "anonymous") -> bool:
    now = time.time()
    return (cloud.counter(jobs.QUEUE_SHARED[0]) == 0 and cloud.counter(jobs.QUEUE_OWNER[0]) == 0
            and cloud.counter(jobs.quota_key(tier, "s", owner, now)) == 0 and record(cloud, owner) is None)


@pytest.fixture
def required(monkeypatch):
    monkeypatch.setenv("TERMS_VERSIONS", "terms-v1")
    monkeypatch.setenv("TERMS_REQUIRED", "true")


# ---- TERMS_REQUIRED=false (deploy step 1) -------------------------------------------------------

def test_not_required_a_search_without_terms_runs_unmarked(lam, monkeypatch):
    monkeypatch.delenv("TERMS_REQUIRED", raising=False)
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 202
    s = spec_of(lam, body["job_id"])
    assert s == {"query": "radar"} and "terms" not in s


def test_not_required_a_marked_search_keeps_the_version_in_the_spec(lam):
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar", "terms": "terms-v1"}))
    assert code == 202
    s = spec_of(lam, body["job_id"])
    assert s["terms"] == "terms-v1" and s["terms_source"] == "request"


def test_a_version_that_is_not_accepted_is_refused_even_when_not_required(lam):
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar", "terms": "terms-v9"}))
    assert code == 403 and body["error"] == {"code": "terms_required", "message": "Accept the search terms first."}
    assert lam.counter(jobs.QUEUE_SHARED[0]) == 0


def test_a_malformed_version_is_a_bad_request(lam):
    for bad in ("v1", "terms-", "terms-v1x", 1):
        assert call(ev("POST", "/api/search", {"query": "radar", "terms": bad}))[0] == 400


# ---- TERMS_REQUIRED=true (deploy step 4) --------------------------------------------------------

def test_required_anonymous_without_terms_403_nothing_written(lam, required):
    code, body, _ = call(ev("POST", "/api/search", {"query": "radar"}))
    assert code == 403 and body["error"]["code"] == "terms_required"
    who = api.caller(ev("POST", "/api/search"), time.time())
    assert nothing_written(lam, who["owner"])


def test_required_anonymous_needs_the_field_on_every_search(lam, required):
    assert call(ev("POST", "/api/search", {"query": "a", "terms": "terms-v1"}))[0] == 202
    assert call(ev("POST", "/api/search", {"query": "b"}))[0] == 403     # no per-network record


def test_required_signed_in_first_marked_search_records_the_account(lam, required):
    assert call(ev("POST", "/api/search", {"query": "x"}, auth=OWNER))[0] == 403
    assert nothing_written(lam, "u#abc-123", tier="owner")
    t0 = time.time()
    code, body, _ = call(ev("POST", "/api/search", {"query": "x", "terms": "terms-v1"}, auth=OWNER))
    assert code == 202 and spec_of(lam, body["job_id"])["terms_source"] == "request"
    rec = record(lam, "u#abc-123")
    assert rec["version"] == "terms-v1" and float(rec["accepted_at"]) >= t0 and "ttl" not in rec
    # later searches of the account need no field, from any browser
    code, body, _ = call(ev("POST", "/api/search", {"query": "y"}, auth=OWNER))
    assert code == 202
    s = spec_of(lam, body["job_id"])
    assert s["terms"] == "terms-v1" and s["terms_source"] == "account"
    # another account is not covered
    assert call(ev("POST", "/api/search", {"query": "z"}, auth=MEMBER))[0] == 403


def test_a_second_marked_search_does_not_rewrite_the_record(lam, required):
    call(ev("POST", "/api/search", {"query": "x", "terms": "terms-v1"}, auth=OWNER))
    first = record(lam, "u#abc-123")["accepted_at"]
    call(ev("POST", "/api/search", {"query": "y", "terms": "terms-v1"}, auth=OWNER))
    assert record(lam, "u#abc-123")["accepted_at"] == first


def test_two_writes_of_one_acceptance_keep_the_first_time(lam):
    """Two first searches at once both carry the record write: if_not_exists keeps the first time."""
    for i, t in enumerate((1000.0, 2000.0)):
        item = jobs.new_job("search", {"query": "x"}, jobs.TIERS["owner"], "u#abc-123", t, None)
        assert lam.submit(item, (jobs.quota_key("owner", "s", "u#abc-123", t), 10), jobs.QUEUE_OWNER, t,
                          terms="terms-v1") == "ok", i
    rec = record(lam, "u#abc-123")
    assert float(rec["accepted_at"]) == 1000.0 and rec["version"] == "terms-v1"


def test_a_refused_search_writes_no_account_record(lam, required, monkeypatch):
    monkeypatch.setenv("LIMIT_OWNER_SEARCHES", "0")
    code, body, _ = call(ev("POST", "/api/search", {"query": "x", "terms": "terms-v1"}, auth=OWNER))
    assert code == 429 and body["error"]["code"] == "quota_exceeded"
    assert record(lam, "u#abc-123") is None


def test_a_new_version_asks_the_account_again(lam, required, monkeypatch):
    call(ev("POST", "/api/search", {"query": "x", "terms": "terms-v1"}, auth=OWNER))
    monkeypatch.setenv("TERMS_VERSIONS", "terms-v2")
    assert call(ev("GET", "/api/health", auth=OWNER))[1]["terms_accepted"] is None
    assert call(ev("POST", "/api/search", {"query": "y"}, auth=OWNER))[0] == 403
    assert call(ev("POST", "/api/search", {"query": "y", "terms": "terms-v1"}, auth=OWNER))[0] == 403
    assert call(ev("POST", "/api/search", {"query": "y", "terms": "terms-v2"}, auth=OWNER))[0] == 202
    assert record(lam, "u#abc-123", "terms-v2")["version"] == "terms-v2"
    assert record(lam, "u#abc-123", "terms-v1") is not None          # the old acceptance is kept
    assert call(ev("GET", "/api/health", auth=OWNER))[1]["terms_accepted"] == "terms-v2"


# ---- health ------------------------------------------------------------------------------------

def test_health_terms_accepted(lam, required):
    assert call(ev("GET", "/api/health"))[1]["terms_accepted"] is None
    assert call(ev("GET", "/api/health", auth=OWNER))[1]["terms_accepted"] is None
    call(ev("POST", "/api/search", {"query": "x", "terms": "terms-v1"}, auth=OWNER))
    assert call(ev("GET", "/api/health", auth=OWNER))[1]["terms_accepted"] == "terms-v1"
    # an anonymous marked search records nothing, so the health answer stays null
    call(ev("POST", "/api/search", {"query": "x", "terms": "terms-v1"}))
    assert call(ev("GET", "/api/health"))[1]["terms_accepted"] is None


# ---- the worker's log record ---------------------------------------------------------------------

def test_log_record_has_terms_and_server_search_never_gets_them(lam, required, w):
    _, body, _ = call(ev("POST", "/api/search", {"query": "radar", "terms": "terms-v1"}))
    assert w.run(claim(lam, w, body["job_id"])) == "done"
    assert "terms" not in w.fake.bodies[0] and "terms_source" not in w.fake.bodies[0]
    s3 = boto3.client("s3", region_name=REGION)
    key = s3.list_objects_v2(Bucket=BUCKET, Prefix="log/")["Contents"][0]["Key"]
    rec = json.loads(s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())
    assert rec["terms"] == "terms-v1" and rec["terms_source"] == "request"


def test_log_record_of_an_unmarked_search_has_null_terms():
    item = {"id": "x", "created": 1.0, "tier": "anonymous", "owner": "k#abc"}
    rec = worker.log_record(item, {"query": "q"}, {"hits": []}, None)
    assert rec["terms"] is None and rec["terms_source"] is None


# ---- contract -------------------------------------------------------------------------------------

def test_terms_bodies_are_contract_bodies(lam, required):
    from test_contract import valid

    _, body, _ = call(ev("POST", "/api/search", {"query": "x"}))
    valid("Error", body)
    call(ev("POST", "/api/search", {"query": "x", "terms": "terms-v1"}, auth=OWNER))
    _, body, _ = call(ev("GET", "/api/health", auth=OWNER))
    assert body["terms_accepted"] == "terms-v1"
    valid("BrokerHealth", body)
