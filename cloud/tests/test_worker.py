"""Home search-worker (worker.py) against the simulated table and a fake server-search."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
import pytest

from conftest import BUCKET, REGION
from pdfrag_cloud import aws as aws_mod
from pdfrag_cloud import jobs, worker

DOC = "0f0e0d0c-0b0a-4909-8807-060504030201"
PNG = b"\x89PNG\r\n\x1a\nfake"


class Fake:
    """What the fake server-search answers: status per path prefix, and the last search body."""

    def __init__(self):
        self.search = (200, {"hits": [{"doc_id": DOC, "page": 3, "score": 0.9}], "generation": "g1",
                             "internal": {"embedding": {"rows": 2}}})
        self.page = (200, PNG, hashlib.sha256(PNG).hexdigest())
        self.overlay = (200, {"h": 1})
        self.bodies: list = []


@pytest.fixture
def server():
    fake = Fake()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, body: bytes, ctype="application/json", etag=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            if etag:
                self.send_header("ETag", f'"{etag}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            fake.bodies.append(json.loads(self.rfile.read(n)))
            st, b = fake.search
            self._send(st, json.dumps(b).encode())

        def do_GET(self):
            if self.path.startswith("/v1/page/"):
                st, b, etag = fake.page
                self._send(st, b, "image/png", etag)
            else:
                st, b = fake.overlay
                self._send(st, json.dumps(b).encode())

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield fake, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def w(aws, server):
    fake, url = server
    wk = worker.Worker(aws, worker.SearchServer(url), "test")
    wk.fake = fake
    return wk


def enqueue(cloud, kind: str, spec: dict, tier: str = "anonymous", age: float = 0.0, owner: str = "k#abc") -> dict:
    now = time.time() - age
    item = jobs.new_job(kind, spec, jobs.TIERS[tier], owner, now)
    queue = jobs.QUEUE_OWNER if tier == "owner" else jobs.QUEUE_SHARED
    assert cloud.submit(item, (jobs.quota_key(tier, "s", owner, now), 100), queue, now) == "ok"
    return item


def claim(cloud, w, jid):
    return cloud.claim(jid, w.name, time.time())


def test_search_done_log_written_internal_removed(aws, w):
    it = enqueue(aws, "search", {"query": "radar", "top_k": 5})
    assert w.run(claim(aws, w, it["id"])) == "done"
    body = w.fake.bodies[0]
    assert body["request_id"] == it["id"] and body["query"] == "radar" and body["top_k"] == 5
    assert body["deadline_ms"] == int((it["created"] + worker.SEARCH_DEADLINE_S) * 1000)
    done = aws.get_job(it["id"])
    assert done["status"] == "done" and "dispatch" not in done and done["ttl"] > time.time()
    assert "internal" not in json.loads(jobs.result_text(done))
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 0              # the slot is released
    s3 = boto3.client("s3", region_name=REGION)
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET, Prefix="log/")["Contents"]]
    assert len(keys) == 1 and keys[0].startswith("log/anonymous/") and keys[0].endswith(f"{it['id']}.json")
    rec = json.loads(s3.get_object(Bucket=BUCKET, Key=keys[0])["Body"].read())
    assert rec["internal"] == {"embedding": {"rows": 2}} and rec["query_raw"] == "radar"
    assert rec["client_key"] != "k#abc" and rec["hits"][0]["doc_id"] == DOC


def test_owner_log_goes_to_account(aws, w):
    it = enqueue(aws, "search", {"query": "x"}, tier="owner", owner="u#sub")
    w.run(claim(aws, w, it["id"]))
    s3 = boto3.client("s3", region_name=REGION)
    assert s3.list_objects_v2(Bucket=BUCKET, Prefix="log/account/")["KeyCount"] == 1
    assert aws.counter(jobs.QUEUE_OWNER[0]) == 0


def test_page_checked_and_uploaded(aws, w):
    it = enqueue(aws, "page", {"doc_id": DOC, "page": 3, "w": 512})
    assert w.run(claim(aws, w, it["id"])) == "done"
    s3 = boto3.client("s3", region_name=REGION)
    o = s3.get_object(Bucket=BUCKET, Key=f"pages/{DOC}/3/512.png")
    assert o["Body"].read() == PNG and o["ContentType"] == "image/png" and "immutable" in o["CacheControl"]


def test_page_bad_hash_never_uploaded(aws, w):
    w.fake.page = (200, PNG, "0" * 64)
    it = enqueue(aws, "page", {"doc_id": DOC, "page": 3, "w": 512})
    assert w.run(claim(aws, w, it["id"])) == "error"
    assert aws.get_job(it["id"])["error_code"] == "internal"
    assert boto3.client("s3", region_name=REGION).list_objects_v2(Bucket=BUCKET, Prefix="pages/")["KeyCount"] == 0


def test_server_error_code_ends_the_job(aws, w):
    w.fake.search = (400, {"error": {"code": "query_too_many_rows", "message": "x"}})
    it = enqueue(aws, "search", {"query": "x"})
    assert w.run(claim(aws, w, it["id"])) == "error"
    assert aws.get_job(it["id"])["error_code"] == "query_too_many_rows"
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 0


def test_server_busy_requeues_without_attempt_penalty(aws, w):
    w.fake.search = (503, {"error": {"code": "busy", "message": "x"}})
    it = enqueue(aws, "search", {"query": "x"})
    assert w.run(claim(aws, w, it["id"])) == "requeued"
    j = aws.get_job(it["id"])
    assert j["status"] == "queued" and j["attempts"] == 0 and "dispatch" in j and j["lease_until"] > time.time()
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 1               # still holds its slot


def test_server_down_requeues(aws, w):
    w.server = worker.SearchServer("http://127.0.0.1:9")      # nothing listens
    it = enqueue(aws, "search", {"query": "x"})
    assert w.run(claim(aws, w, it["id"])) == "requeued"


def test_old_job_expires_unrun(aws, w):
    it = enqueue(aws, "search", {"query": "x"}, age=worker.MAX_JOB_AGE_S + 5)
    assert w.run(claim(aws, w, it["id"])) == "expired"
    assert aws.get_job(it["id"])["error_code"] == "deadline_expired" and not w.fake.bodies


def test_fencing_a_lost_job_cannot_finish(aws, w):
    it = enqueue(aws, "search", {"query": "x"})
    first = claim(aws, w, it["id"])
    # the lease expires and another run claims it
    aws.table.update_item(Key={"id": it["id"]}, UpdateExpression="SET lease_until = :t",
                          ExpressionAttributeValues={":t": 0})
    second = aws.claim(it["id"], "other", time.time())
    assert second["attempts"] == 2
    assert w.run(first) == "lost"
    assert aws.get_job(it["id"])["worker"] == "other" and aws.get_job(it["id"])["status"] == "running"


def test_max_attempts(aws, w):
    it = enqueue(aws, "search", {"query": "x"})
    aws.table.update_item(Key={"id": it["id"]}, UpdateExpression="SET attempts = :a",
                          ExpressionAttributeValues={":a": 3})
    assert w.run(claim(aws, w, it["id"])) == "error"
    assert aws.get_job(it["id"])["error_code"] == "internal"


def test_poll_owner_class_first_and_two_slots(aws, w):
    a = enqueue(aws, "search", {"query": "a"})
    o = enqueue(aws, "search", {"query": "o"}, tier="owner", owner="u#s")
    assert aws.poll(time.time() + 1) == [o["id"]]
    assert aws.poll(time.time() + 1, 10) != [a["id"]]
    for i in range(3):
        enqueue(aws, "search", {"query": f"m{i}"}, tier="member", owner="u#m")
    w.slots = threading.BoundedSemaphore(2)
    w.pool.submit = lambda fn, item: None                    # keep the slots taken
    assert w.poll_once() == 1                                 # only the owner class in this poll
    assert w.poll_once() == 1                                 # then a member job; both slots are now in use
    assert w.poll_once() == 0


def test_reconcile_fixes_a_leaked_counter_after_two_checks(aws, w):
    enqueue(aws, "search", {"query": "x"})
    aws.table.put_item(Item={"id": jobs.QUEUE_SHARED[0], "n": 7})   # a lost decrement
    state = aws.reconcile({})
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 7                  # first sighting: no change
    aws.reconcile(state)
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 1


def test_heartbeat(aws, w):
    w.beat_once()
    assert time.time() - aws.workers()["test"]["seen"] < 5
    assert aws.workers()["test"]["ready"] is True         # one failed check (no /healthz here) is not enough


def test_log_record_has_no_raw_owner():
    item = {"id": "x", "created": 1.0, "tier": "member", "owner": "u#secret-sub"}
    rec = worker.log_record(item, {"query": "q"}, {"hits": []}, None)
    assert "secret-sub" not in json.dumps(rec)


def hits(n: int, text: str) -> list:
    return [{"doc_id": DOC, "page": i + 1, "score": 0.5, "text": text} for i in range(n)]


def test_large_result_is_stored_packed_and_returned_whole(aws, w):
    """100 hits whose JSON is over the 400 KB item limit: the item holds only result_gz, and the job
    view returns the same JSON."""
    w.fake.search = (200, {"hits": hits(100, "Radar σ-Querschnitt Δf über Zeit ΑΒΓ " * 120), "generation": "g1"})
    it = enqueue(aws, "search", {"query": "radar", "top_k": 100})
    assert w.run(claim(aws, w, it["id"])) == "done"
    item = aws.get_job(it["id"])
    assert "result" not in item
    stored = bytes(item["result_gz"].value)
    text = jobs.result_text(item)
    assert len(text.encode()) > 400_000 and len(stored) < len(text.encode()) / 3
    assert json.loads(text)["hits"][99]["page"] == 100


@pytest.mark.parametrize("limit", ["packed", "text"])
def test_result_over_a_limit_ends_the_job(aws, w, monkeypatch, limit):
    import base64
    import os
    if limit == "packed":
        text = base64.b64encode(os.urandom(330_000)).decode()   # 440 KB, packed about 335 KB > 300 KB
    else:
        monkeypatch.setattr(worker, "MAX_RESULT_TEXT_BYTES", 100_000)
        text = "a" * 200_000                         # compresses well, but the text is over the limit
    w.fake.search = (200, {"hits": hits(1, text), "generation": "g1"})
    it = enqueue(aws, "search", {"query": "radar"})
    assert w.run(claim(aws, w, it["id"])) == "error"
    j = aws.get_job(it["id"])
    assert j["error_code"] == "internal" and "result_gz" not in j
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 0


def test_job_view_from_result_gz_equals_view_from_result():
    """The same result written as result_gz (now) and as `result` (before): byte-equal views."""
    text = json.dumps({"hits": hits(3, "Radar ÄÖÜ"), "generation": "g1"}, separators=(",", ":"))
    base = {"id": "x", "kind": "search", "status": "done", "created": 1.0, "finished": 2.0}
    old = jobs.view({**base, "result": text})
    new = jobs.view({**base, "result_gz": jobs.pack_result(text)})
    assert json.dumps(old, sort_keys=True).encode() == json.dumps(new, sort_keys=True).encode()
    assert jobs.result_text({**base, "result_gz": jobs.pack_result(text)}) == text


def test_non_ascii_text_is_stored_as_utf8_not_escaped(aws, w):
    w.fake.search = (200, {"hits": hits(1, "Querschnitt über σ ΑΒΓ 雷达"), "generation": "g1"})
    it = enqueue(aws, "search", {"query": "radar"})
    assert w.run(claim(aws, w, it["id"])) == "done"
    text = jobs.result_text(aws.get_job(it["id"]))
    assert "über σ ΑΒΓ 雷达" in text and "\\u" not in text
    assert json.loads(text.encode("utf-8").decode("utf-8"))["hits"][0]["text"] == "Querschnitt über σ ΑΒΓ 雷达"


# --- limits v2 tests 2026-12-17: a conflict on the hot queue counter in finish() ----------------
def _tx_conflict():
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": "TransactionCanceledException", "Message": "Transaction cancelled"},
                        "CancellationReasons": [{"Code": "None"}, {"Code": "TransactionConflict"}]},
                       "TransactWriteItems")


def _flaky_tx(monkeypatch, cloud, fails: int):
    real, n = cloud.ddb.transact_write_items, {"calls": 0}

    def f(*a, **kw):
        n["calls"] += 1
        if n["calls"] <= fails:
            raise _tx_conflict()
        return real(*a, **kw)

    monkeypatch.setattr(cloud.ddb, "transact_write_items", f)
    monkeypatch.setattr(aws_mod, "CONFLICT_JITTER_S", (0.0, 0.0))
    return n



def test_finish_retries_a_queue_counter_conflict(aws, w, monkeypatch):
    """The 4 x 500 of the limits v2 tests: the result is kept and the slot is released once."""
    it = enqueue(aws, "search", {"query": "x"})
    n = _flaky_tx(monkeypatch, aws, 2)
    assert w.run(claim(aws, w, it["id"])) == "done"
    assert n["calls"] == 3                                        # 2 conflicts, the 3rd try writes
    assert aws.get_job(it["id"])["status"] == "done"
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 0                 # released once, not three times


def test_finish_conflict_after_all_tries_writes_nothing(aws, monkeypatch):
    it = enqueue(aws, "search", {"query": "x"})
    run = aws.claim(it["id"], "test", time.time())
    n = _flaky_tx(monkeypatch, aws, 99)
    with pytest.raises(Exception) as e:
        aws.finish(run, "test", run["attempts"], "done", time.time(), result='{"hits": []}')
    assert "TransactionCanceled" in type(e.value).__name__ or "TransactionCanceled" in str(e.value)
    assert n["calls"] == aws_mod.FINISH_CONFLICT_TRIES
    assert aws.get_job(it["id"])["status"] == "running"           # nothing was written
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 1                 # the slot is still held


def test_finish_after_a_lost_answer_is_true_and_releases_once(aws):
    """An earlier try wrote but its answer was lost: the retry fails the fence and sees its own end."""
    it = enqueue(aws, "search", {"query": "x"})
    run = aws.claim(it["id"], "test", time.time())
    assert aws.finish(run, "test", run["attempts"], "done", time.time(), result='{"hits": []}') is True
    assert aws.finish(run, "test", run["attempts"], "done", time.time(), result='{"hits": []}') is True
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 0
    # another run's end is still "lost" (the fencing test covers the full path)
    assert aws.finish(run, "other", run["attempts"], "done", time.time(), result="{}") is False


# --- limits v3 §4/§5: the larger poll and the conflict log lines ---------------------------------
def test_poll_again_soon_after_a_full_poll_with_free_slots(aws, w, monkeypatch):
    monkeypatch.setattr(worker, "POLL_LIMIT", 3)
    for i in range(5):
        enqueue(aws, "search", {"query": f"x{i}"})
    w.slots = __import__("threading").BoundedSemaphore(10)
    w.slot_count = 10
    monkeypatch.setattr(w.pool, "submit", lambda fn, item: None)  # claim only; do not run
    assert w.poll_once() == 3 and w.last_poll_full is True
    assert w.next_wait() == worker.REPOLL_S
    w.last_poll_full = False
    assert worker.POLL_S * 0.8 <= w.next_wait() <= worker.POLL_S * 1.2


def test_no_quick_repoll_without_a_free_slot(aws, w):
    w.last_poll_full = True
    w.running = {f"j{i}" for i in range(w.slot_count)}
    assert w.next_wait() >= worker.POLL_S * 0.8


def test_finish_conflict_writes_a_log_line(aws, w, monkeypatch, caplog):
    it = enqueue(aws, "search", {"query": "x"})
    _flaky_tx(monkeypatch, aws, 1)
    with caplog.at_level("WARNING", logger="pdfrag_cloud.aws"):
        assert w.run(claim(aws, w, it["id"])) == "done"
    lines = [json.loads(r.getMessage()) for r in caplog.records if r.name == "pdfrag_cloud.aws"]
    assert lines == [{"conflict": "tx", "op": "finish", "try": 1, "final": False}]


def test_queue_cap_v3():
    assert jobs.QUEUE_SHARED[1] == 128 and worker.POLL_LIMIT == 50



def test_log_record_country_from_the_item_and_null_for_old_items():
    item = {"id": "x", "created": 1.0, "tier": "anonymous", "owner": "k#a", "country": "FR"}
    assert worker.log_record(item, {"query": "q", "terms": "terms-v1"}, {}, None)["country"] == "FR"
    old = {k: v for k, v in item.items() if k != "country"}           # an item from the old Lambda
    assert worker.log_record(old, {"query": "q", "terms": "terms-v1"}, {}, None)["country"] is None


def test_country_on_the_item_reaches_the_s3_log(aws, w):
    now = time.time()
    item = jobs.new_job("search", {"query": "radar", "terms": "terms-v1"}, jobs.TIERS["anonymous"], "k#c", now,
                        country="CA")
    assert aws.submit(item, (jobs.quota_key("anonymous", "s", "k#c", now), 100), jobs.QUEUE_SHARED, now) == "ok"
    assert w.run(claim(aws, w, item["id"])) == "done"
    s3 = boto3.client("s3", region_name=REGION)
    key = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET, Prefix="log/")["Contents"]][0]
    assert json.loads(s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())["country"] == "CA"
