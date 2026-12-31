"""The home search-worker against a stub of server-search that follows openapi/search-v1.yaml.

The stub checks each request of the worker against the contract (SearchRequest, page and overlay
paths), and it checks each body that it sends against the contract (SearchResponseInternal,
Overlay, Error). So a change of the contract that the worker does not follow fails here.

Cases: 200 for search, page and overlay; 503 busy and 503 backend_unavailable (back to the queue,
no attempt penalty); 504 deadline_expired and 400 (the job ends with that code); no answer before
the socket timeout; a body that stops (timeout); a connection that closes in the body.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from pdfrag_cloud import jobs, schema, worker
from test_worker import DOC, PNG, claim, enqueue

CONTRACT = Path(__file__).resolve().parents[2] / "openapi" / "search-v1.yaml"
STALL_S = 3.0          # the stub waits this long; the worker's timeout in the test is 0.5 s


@lru_cache(maxsize=1)
def contract() -> schema.Schemas:
    d = yaml.safe_load(CONTRACT.read_text())
    return schema.Schemas({"components": {"schemas": d["components"]["schemas"]}})


def search_body(rid: str) -> dict:
    """A SearchResponseInternal with one fusion hit and the query vectors."""
    return {"request_id": rid, "generation": "g1", "map_generation": None,
            "models": {"visual": {"name": "colqwen3", "revision": "bf790bd"}, "text": {"name": "bge"}},
            "mode": "fusion", "confidence": "high", "warnings": [],
            "hits": [{"rank": 1, "doc_id": DOC, "accession": "ADA459530", "title": "Radar", "page": 3,
                      "page_start": 3, "page_end": 3, "text": "radar cross section", "score": 0.9,
                      "confidence": "high", "page_image": {"doc_id": DOC, "page": 3}, "map": None}],
            "visual_depth": 200, "timings": {"total_ms": 40},
            "internal": {"embedding": {"visual": {"rows": 1, "dim": 2, "dtype": "f16le",
                                                  "data": base64.b64encode(b"\0\0\0\0").decode()},
                                       "text": None}}}


def overlay_body(rid: str, doc: str, page: int) -> dict:
    return {"request_id": rid, "doc_id": doc, "page": page, "h": 1, "w": 2,
            "values": base64.b64encode(b"\x00\xff").decode(), "scale": {"min": 0.45, "max": 0.88},
            "words_only": True, "ink_mask": True}


ERRORS = {"busy": 503, "backend_unavailable": 503, "deadline_expired": 504, "query_too_many_rows": 400}


class Stub:
    """`mode`: ok, one of ERRORS, slow (no answer), stall (half a body, then nothing),
    cut (half a body, then close)."""

    def __init__(self):
        self.mode = "ok"
        self.health = (200, True)            # GET /healthz: status, ready
        self.requests: list[tuple[str, str]] = []
        self.violations: list[str] = []      # contract breaks, by the worker or by the stub


@pytest.fixture
def stub():
    st = Stub()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _check(self, name: str, instance, who: str) -> None:
            try:
                contract().validate(name, instance)
            except schema.Invalid as e:
                st.violations.append(f"{who} {name}: {e}")

        def _answer(self, ok_status: int, ok_body: bytes, ctype: str, headers: dict | None = None) -> None:
            if st.mode in ERRORS:
                err = {"error": {"code": st.mode, "message": "fixed text"}}
                self._check("Error", err, "stub")
                status, body, ctype, headers = ERRORS[st.mode], json.dumps(err).encode(), "application/json", {}
                if status == 503:
                    headers = {"Retry-After": "2"}
            else:
                status, body = ok_status, ok_body
            if st.mode == "slow":
                time.sleep(STALL_S)
                return
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if st.mode in ("stall", "cut"):
                self.wfile.write(body[: len(body) // 2])
                self.wfile.flush()
                if st.mode == "stall":
                    time.sleep(STALL_S)
                self.close_connection = True
                return
            self.wfile.write(body)

        def do_POST(self):
            st.requests.append(("POST", self.path))
            if self.path != "/v1/search":
                st.violations.append(f"worker POST {self.path}: no such path")
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self._check("SearchRequest", req, "worker")
            resp = search_body(req.get("request_id", ""))
            self._check("SearchResponseInternal", resp, "stub")
            self._answer(200, json.dumps(resp).encode(), "application/json")

        def do_GET(self):
            st.requests.append(("GET", self.path))
            parts = self.path.split("?")[0].strip("/").split("/")
            if parts[:2] == ["v1", "page"] and len(parts) == 4:
                self._check("DocId", parts[2], "worker")
                q = self.path.partition("?")[2]
                if q not in ("w=256", "w=512", "w=1024"):
                    st.violations.append(f"worker GET {self.path}: w not in the enum")
                self._answer(200, PNG, "image/png", {"ETag": f'"{hashlib.sha256(PNG).hexdigest()}"'})
            elif parts[:2] == ["v1", "overlay"] and len(parts) == 5:
                self._check("RequestId", parts[2], "worker")
                self._check("DocId", parts[3], "worker")
                body = overlay_body(parts[2], parts[3], int(parts[4]))
                self._check("Overlay", body, "stub")
                self._answer(200, json.dumps(body).encode(), "application/json")
            elif self.path == "/healthz":
                status, ready = st.health
                body = {"ready": ready, "models": {"visual": {"name": "colqwen3", "revision": "bf790bd"},
                                                   "text": {"name": "bge"}},
                        "generation": "g1", "map_generation": None, "split_query": "on"}
                self._check("Health", body, "stub")
                if st.mode == "slow":
                    time.sleep(STALL_S)
                    return
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                st.violations.append(f"worker GET {self.path}: no such path")
                self.send_error(404)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    st.url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield st
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def w(aws, stub, monkeypatch):
    monkeypatch.setattr(worker, "SEARCH_TIMEOUT_S", 0.5)
    monkeypatch.setattr(worker, "FETCH_TIMEOUT_S", 0.5)
    monkeypatch.setattr(worker, "HEALTH_TIMEOUT_S", 0.5)
    return worker.Worker(aws, worker.SearchServer(stub.url), "stub-test")


def run(aws, w, kind: str, spec: dict) -> tuple[str, dict]:
    it = enqueue(aws, kind, spec)
    return w.run(claim(aws, w, it["id"])), it


def search(aws, w) -> tuple[str, dict]:
    return run(aws, w, "search", {"query": "radar", "kb": "dtic_archive", "top_k": 5, "mode": "auto"})


def assert_requeued(aws, it: dict) -> None:
    j = aws.get_job(it["id"])
    assert j["status"] == "queued" and j["attempts"] == 0 and "dispatch" in j
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 1          # the job keeps its queue slot


def test_search_ok_follows_the_contract(aws, w, stub):
    out, it = search(aws, w)
    assert out == "done" and stub.requests == [("POST", "/v1/search")]
    result = json.loads(jobs.result_text(aws.get_job(it["id"])))
    assert "internal" not in result
    contract().validate("SearchResponse", result)          # what the browser gets
    assert stub.violations == []


def test_search_at_depth_100_follows_the_contract(aws, w, stub):
    """Draft 6: the worker forwards top_k 100 (SearchRequest 1-100), and the stored result with
    visual_depth validates as SearchResponse."""
    out, it = run(aws, w, "search", {"query": "radar", "top_k": 100})
    assert out == "done" and stub.violations == []
    contract().validate("SearchResponse", json.loads(jobs.result_text(aws.get_job(it["id"]))))


def test_page_ok_follows_the_contract(aws, w, stub):
    out, _ = run(aws, w, "page", {"doc_id": DOC, "page": 3, "w": 512})
    assert out == "done" and stub.requests == [("GET", f"/v1/page/{DOC}/3?w=512")]
    assert stub.violations == []


def test_overlay_ok_follows_the_contract(aws, w, stub):
    rid = jobs.uuid7()
    out, it = run(aws, w, "overlay", {"request_id": rid, "doc_id": DOC, "page": 3})
    assert out == "done"
    contract().validate("Overlay", json.loads(jobs.result_text(aws.get_job(it["id"]))))
    assert stub.violations == []


@pytest.mark.parametrize("code", ["busy", "backend_unavailable"])
def test_503_requeues_without_attempt_penalty(aws, w, stub, code):
    stub.mode = code
    out, it = search(aws, w)
    assert out == "requeued"
    assert_requeued(aws, it)
    assert w.server_down_until > time.time()               # the worker waits REQUEUE_S before it polls
    assert stub.violations == []


@pytest.mark.parametrize("code", ["deadline_expired", "query_too_many_rows"])
def test_contract_error_ends_the_job_with_its_code(aws, w, stub, code):
    stub.mode = code
    out, it = search(aws, w)
    assert out == "error"
    assert aws.get_job(it["id"])["error_code"] == code
    assert aws.counter(jobs.QUEUE_SHARED[0]) == 0          # the slot is released


@pytest.mark.parametrize("mode", ["slow", "stall", "cut"])
@pytest.mark.parametrize("kind", ["search", "page", "overlay"])
def test_no_full_answer_requeues(aws, w, stub, mode, kind):
    """No answer before the timeout, half a body then nothing, half a body then close."""
    stub.mode = mode
    spec = {"search": {"query": "radar"}, "page": {"doc_id": DOC, "page": 3, "w": 512},
            "overlay": {"request_id": jobs.uuid7(), "doc_id": DOC, "page": 3}}[kind]
    t0 = time.monotonic()
    out, it = run(aws, w, kind, spec)
    assert out == "requeued", out
    assert time.monotonic() - t0 < STALL_S                 # the worker did not wait for the stub
    assert_requeued(aws, it)
    assert not aws.s3.list_objects_v2(Bucket=aws.bucket, Prefix="pages/").get("Contents")


@pytest.mark.parametrize("health, mode, answers", [((200, True), "ok", True), ((503, False), "ok", False),
                                                   ((200, False), "ok", False), ((200, True), "slow", False)])
def test_healthz_any_contract_answer_counts(aws, w, stub, health, mode, answers):
    """200 ready=true: healthy. 503 or ready=false (Qdrant/backend down) or timeout: failed check."""
    stub.health, stub.mode = health, mode
    assert w.server.answers() is answers
    w.beat_once()
    assert aws.workers()["stub-test"]["ready"] is True        # one check never says ready=false
    assert stub.violations == []


def test_two_failed_checks_say_not_ready_and_one_good_check_recovers(aws, w, stub):
    stub.mode = "slow"
    w.beat_once()
    assert aws.workers()["stub-test"]["ready"] is True
    w.beat_once()
    assert aws.workers()["stub-test"]["ready"] is False
    w.beat_once()
    assert aws.workers()["stub-test"]["ready"] is False
    stub.mode, stub.health = "ok", (503, False)               # backend still not ready
    w.beat_once()
    assert aws.workers()["stub-test"]["ready"] is False
    stub.mode, stub.health = "ok", (200, True)                # recovered
    w.beat_once()
    assert aws.workers()["stub-test"]["ready"] is True and w.health_fails == 0


def test_failed_checks_must_be_consecutive(aws, w, stub):
    for mode in ("slow", "ok", "slow", "ok"):
        stub.mode = mode
        w.beat_once()
        assert aws.workers()["stub-test"]["ready"] is True


def test_another_status_on_the_port_is_a_failed_check(aws, w, stub):
    stub.health = (404, False)                                # not the contract: another process
    assert w.server.answers() is False


def test_server_search_stopped_reports_not_ready_after_two_checks(aws):
    wk = worker.Worker(aws, worker.SearchServer("http://127.0.0.1:9"), "down")   # nothing listens
    wk.beat_once()
    assert aws.workers()["down"]["ready"] is True
    wk.beat_once()
    assert aws.workers()["down"]["ready"] is False
