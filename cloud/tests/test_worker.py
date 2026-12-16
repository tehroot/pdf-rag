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
    assert "internal" not in json.loads(done["result"])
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
