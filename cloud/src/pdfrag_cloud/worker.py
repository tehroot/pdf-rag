"""Home search-worker: takes jobs from the DynamoDB table, calls server-search on 127.0.0.1,
writes results to the job item and to S3 (pages/, log/). From roman's cloud/worker.py.

It opens only outbound HTTPS connections (DynamoDB and S3 us-east-1) plus the local
server-search. public-search-v2 §2: poll the dispatch-lease index every 1 s (+-20 %), claim
with a conditional write (attempts = fencing token), renew the lease every 20 s, end the job
with a fenced write that also releases its queue slot.

    pdf-rag-search-worker --name c240
    (environment: PDF_RAG_JOBS_TABLE, PDF_RAG_SITE_BUCKET, AWS credentials;
     file ~/.config/pdf-rag-search-worker.env, mode 600)
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import logging
import random
import socket
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import jobs
from .aws import LEASE_S, MAX_ATTEMPTS

log = logging.getLogger("pdf-rag-search-worker")

POLL_S = 1.0                  # wait between polls (with +-20 % jitter)
POLL_LIMIT = 50               # candidates per poll; tried in random order (limits v3 §4; was 10)
REPOLL_S = 0.05              # the wait after a full poll while a slot is free (limits v3 §4)
SLOTS = 2                     # jobs at once (Qdrant cold reads, public-search-v2 §3)
RENEW_S = 20                  # lease renewal (the lease lasts LEASE_S = 60 s)
HEARTBEAT_S = 30
BACKOFF_MIN_S, BACKOFF_MAX_S = 5, 300
MAX_JOB_AGE_S = 120           # a job older than this is not run (the caller has gone): deadline_expired
SEARCH_DEADLINE_S = 60        # deadline_ms for server-search = created + this
MAX_RESULT_PACKED_BYTES = 300_000    # result_gz in the item (DynamoDB item limit 400 KB)
MAX_RESULT_TEXT_BYTES = 4_000_000    # the JSON text the Lambda returns (Lambda response limit 6 MB)
REQUEUE_S = 2                 # server-search busy: back to the queue after this
SEARCH_TIMEOUT_S = SEARCH_DEADLINE_S + 10   # socket timeout of POST /v1/search
FETCH_TIMEOUT_S = 30          # socket timeout of the page and overlay GETs
HEALTH_TIMEOUT_S = 5          # socket timeout of GET /healthz (each heartbeat)
HEALTH_FAILS_NOT_READY = 2    # consecutive failed /healthz checks before the heartbeat says ready=false


class Unavailable(Exception):
    """server-search did not answer, or answered 503: the job goes back to the queue."""


class JobFailed(Exception):
    """server-search refused the job (4xx/5xx with a contract code): the job ends with that code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code if code in jobs.ERRORS else "internal"


def worker_client_config():
    """botocore settings (roman): timeouts, retries, and account_id_endpoint_mode="disabled" so the
    DynamoDB endpoint stays dynamodb.<region>.amazonaws.com (the LAB firewall's DYNAMODB ranges)."""
    from botocore.config import Config as BotoConfig

    return BotoConfig(connect_timeout=5, read_timeout=30, retries={"mode": "standard", "max_attempts": 4},
                      account_id_endpoint_mode="disabled")


class SearchServer:
    """HTTP client of server-search on the loopback address. No proxy (a proxy from the
    environment must never see the queries)."""

    def __init__(self, base: str = "http://127.0.0.1:8085"):
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _call(self, method: str, path: str, body: dict | None, timeout: float) -> tuple[int, bytes, dict]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with self.opener.open(req, timeout=timeout) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            try:
                return e.code, e.read(), dict(e.headers)
            except (OSError, http.client.HTTPException) as e2:
                raise Unavailable(type(e2).__name__) from None
        # http.client.HTTPException: the connection closed in the body (IncompleteRead), for
        # example when server-search stops mid-answer. That is "unavailable", not a failed job.
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as e:
            raise Unavailable(type(e).__name__) from None

    def answers(self) -> bool:
        """GET /healthz: True only when server-search answers 200 with ready != false.
        A 503 (ready=false) means Qdrant or a required backend is unavailable, so the worker
        must report ready=false (letting /api/health flip to status=offline instead of accepting
        jobs that cannot run)."""
        try:
            status, raw, _ = self._call("GET", "/healthz", None, HEALTH_TIMEOUT_S)
        except Unavailable:
            return False
        if status != 200:
            return False
        try:
            body = json.loads(raw)
        except (ValueError, TypeError):
            return True
        return not isinstance(body, dict) or body.get("ready") is not False

    def call(self, method: str, path: str, body: dict | None = None, timeout: float = 70) -> tuple[bytes, dict]:
        status, raw, headers = self._call(method, path, body, timeout)
        if status == 200:
            return raw, headers
        if status == 503:
            raise Unavailable("503")
        try:
            code = json.loads(raw)["error"]["code"]
        except (ValueError, KeyError, TypeError):
            code = "internal"
        raise JobFailed(code)


class Worker:
    def __init__(self, cloud, server: SearchServer, name: str | None = None, slots: int = SLOTS):
        self.cloud, self.server = cloud, server
        self.name = name or socket.gethostname()
        self.slot_count = slots
        self.last_poll_full = False
        self.slots = threading.BoundedSemaphore(slots)
        self.pool = ThreadPoolExecutor(slots, thread_name_prefix="job")
        self.stop = threading.Event()
        self.running: set[str] = set()
        self.server_down_until = 0.0
        self.health_fails = 0                 # consecutive failed /healthz checks
        self._reconcile: dict = {}

    # --- loop ---------------------------------------------------------------------------------
    def run_forever(self) -> None:
        threading.Thread(target=self._beat, name="heartbeat", daemon=True).start()
        log.info("search worker %s: waiting for jobs", self.name)
        backoff = 0.0
        while not self.stop.is_set():
            try:
                if time.time() < self.server_down_until:
                    self.stop.wait(1)
                    continue
                self.poll_once()
                backoff = 0.0
                self.stop.wait(self.next_wait())
            except Exception:  # noqa: BLE001 - network outage: back off, never stop
                backoff = min(BACKOFF_MAX_S, max(BACKOFF_MIN_S, backoff * 2))
                log.exception("poll failed; next try in about %.0f s", backoff)
                self.stop.wait(backoff * random.uniform(0.8, 1.2))

    def _beat(self) -> None:
        while not self.stop.is_set():
            self.beat_once()
            self.stop.wait(HEARTBEAT_S)

    def beat_once(self) -> None:
        # `ready`: server-search is running (it answers /healthz). The broker counts only a ready
        # worker as online, so a stopped server-search gives 503 home_offline, not jobs that expire.
        # One slow check under load must not take the site offline: ready=false only after
        # HEALTH_FAILS_NOT_READY consecutive failed checks (30-60 s); one good check resets it.
        self.health_fails = 0 if self.server.answers() else self.health_fails + 1
        ready = self.health_fails < HEALTH_FAILS_NOT_READY
        if self.health_fails:
            log.warning("server-search did not answer /healthz (%d in a row); ready=%s", self.health_fails, ready)
        try:
            self.cloud.heartbeat(self.name, {"jobs": len(self.running), "ready": ready}, time.time())
        except Exception:  # noqa: BLE001
            log.warning("heartbeat failed", exc_info=True)
        try:
            self._reconcile = self.cloud.reconcile(self._reconcile)
        except Exception:  # noqa: BLE001
            log.warning("queue counter reconcile failed", exc_info=True)

    def next_wait(self) -> float:
        """The wait before the next poll: short when the last poll was full (more jobs may wait) and
        a slot is free; else POLL_S with +-20 % jitter."""
        if self.last_poll_full and self.free_slots() > 0:
            return REPOLL_S
        return POLL_S * random.uniform(0.8, 1.2)

    def free_slots(self) -> int:
        return self.slot_count - len(self.running)

    def poll_once(self) -> int:
        """Claim jobs while a slot is free; returns the number started."""
        started = 0
        ids = self.cloud.poll(time.time(), POLL_LIMIT)
        self.last_poll_full = len(ids) >= POLL_LIMIT
        random.shuffle(ids)
        for jid in ids:
            if not self.slots.acquire(blocking=False):
                break
            item = self.cloud.claim(jid, self.name, time.time())
            if item is None:
                self.slots.release()
                continue
            self.running.add(jid)
            self.pool.submit(self._run_slot, item)
            started += 1
        return started

    def _run_slot(self, item: dict) -> None:
        try:
            self.run(item)
        finally:
            self.running.discard(item["id"])
            self.slots.release()

    # --- one job --------------------------------------------------------------------------------
    def run(self, item: dict) -> str:
        """Run a claimed job; returns what happened (for logs and tests)."""
        jid, attempt = item["id"], int(item["attempts"])
        now = time.time()
        if attempt > MAX_ATTEMPTS:
            self.cloud.finish(item, self.name, attempt, "error", now, error_code="internal")
            return "error"
        if now - float(item["created"]) > MAX_JOB_AGE_S:
            self.cloud.finish(item, self.name, attempt, "error", now, error_code="deadline_expired")
            return "expired"
        lost, stop = threading.Event(), threading.Event()

        def lease() -> None:
            while not stop.wait(RENEW_S):
                try:
                    if not self.cloud.renew(jid, self.name, attempt, time.time(), LEASE_S):
                        lost.set()
                except Exception:  # noqa: BLE001
                    log.warning("lease renewal failed for %s", jid, exc_info=True)

        threading.Thread(target=lease, name=f"lease-{jid}", daemon=True).start()
        try:
            spec = json.loads(item["spec"])
            result = RUNNERS[item["kind"]](self, item, spec)
            packed = jobs.pack_result(result)
            if len(result.encode()) > MAX_RESULT_TEXT_BYTES or len(packed) > MAX_RESULT_PACKED_BYTES:
                log.error("job %s: result too large (%d bytes, %d packed)", jid, len(result.encode()), len(packed))
                raise JobFailed("internal")
            if lost.is_set():
                return "lost"
            if not self.cloud.finish(item, self.name, attempt, "done", time.time(), result=packed):
                return "lost"
            return "done"
        except Unavailable as e:
            log.warning("job %s: server-search unavailable (%s); back to the queue", jid, e)
            self.server_down_until = time.time() + REQUEUE_S
            return "requeued" if self.cloud.requeue(jid, self.name, attempt, time.time(), REQUEUE_S) else "lost"
        except JobFailed as e:
            return "error" if self.cloud.finish(item, self.name, attempt, "error", time.time(),
                                                error_code=e.code) else "lost"
        except Exception:  # noqa: BLE001 - the job fails, the worker goes on; details stay in the journal
            log.error("job %s (%s) failed\n%s", jid, item.get("kind"), traceback.format_exc())
            return "error" if self.cloud.finish(item, self.name, attempt, "error", time.time(),
                                                error_code="internal") else "lost"
        finally:
            stop.set()


# --- runners: (worker, item, spec) -> the result JSON text --------------------------------------
def run_search(w: Worker, item: dict, spec: dict) -> str:
    body = {k: spec[k] for k in ("query", "kb", "top_k", "mode") if k in spec}
    body.update(request_id=item["id"], deadline_ms=int((float(item["created"]) + SEARCH_DEADLINE_S) * 1000))
    raw, _ = w.server.call("POST", "/v1/search", body, timeout=SEARCH_TIMEOUT_S)
    resp = json.loads(raw)
    internal = resp.pop("internal", None)         # query vectors: the log only, never the browser
    # ensure_ascii=False: non-ASCII text costs 2-3 UTF-8 bytes a character, not 6 (\uXXXX).
    text = json.dumps(resp, ensure_ascii=False, separators=(",", ":"))
    w.cloud.put_log(log_key(item), log_record(item, spec, resp, internal))   # before the finish
    return text


def run_page(w: Worker, item: dict, spec: dict) -> str:
    doc, page, width = spec["doc_id"], int(spec["page"]), int(spec["w"])
    if not jobs.DOC_ID_RE.match(doc) or width not in jobs.PAGE_WIDTHS:
        raise JobFailed("bad_request")
    raw, headers = w.server.call("GET", f"/v1/page/{doc}/{page}?w={width}", timeout=FETCH_TIMEOUT_S)
    etag = (headers.get("ETag") or headers.get("Etag") or "").strip('"')
    if hashlib.sha256(raw).hexdigest() != etag:
        raise JobFailed("internal")               # a damaged transfer never reaches S3
    key = f"pages/{doc}/{page}/{width}.png"
    w.cloud.put_page(key, raw)
    return json.dumps({"key": key})


def run_overlay(w: Worker, item: dict, spec: dict) -> str:
    rid, doc, page = spec["request_id"], spec["doc_id"], int(spec["page"])
    if not jobs.REQUEST_ID_RE.match(rid) or not jobs.DOC_ID_RE.match(doc):
        raise JobFailed("bad_request")
    raw, _ = w.server.call("GET", f"/v1/overlay/{rid}/{doc}/{page}", timeout=FETCH_TIMEOUT_S)
    json.loads(raw)                               # must be JSON
    return raw.decode()


RUNNERS = {"search": run_search, "page": run_page, "overlay": run_overlay}


def log_key(item: dict) -> str:
    """log/anonymous/ and log/account/ are kept without a time limit (the user, 2026-12-17)."""
    part = "anonymous" if item.get("tier") == "anonymous" else "account"
    d = time.strftime("%Y/%m/%d", time.gmtime(float(item["created"])))
    return f"log/{part}/{d}/{item['id']}.json"


def log_record(item: dict, spec: dict, resp: dict, internal) -> dict:
    """The query log record (public-search-v1 §4.6 fields that exist here), vectors included.
    client_key: a hash of the job owner (the anonymous key is already a daily HMAC).
    terms, terms_source: the accepted search-terms version and where it came from ("request": the
    search body; "account": the account's record), or None (plan search-terms-v1 §5).
    country: the caller's country (ISO 3166-1 alpha-2) from the job item, or None (unknown, or an item
    from before the field). The user, 2026-12-17: terms-v1 covers it ("we already say we're collecting
    basically all of this information"); no new terms version."""
    return {"request_id": item["id"], "ts_received": item["created"], "ts_done": time.time(),
            "interface": "ui", "tier": item.get("tier"),
            "client_key": hashlib.sha256(str(item.get("owner")).encode()).hexdigest()[:24],
            "query_raw": spec.get("query"), "kb": spec.get("kb"), "top_k": spec.get("top_k"),
            "mode": spec.get("mode"), "generation": resp.get("generation"),
            "map_generation": resp.get("map_generation"), "models": resp.get("models"),
            "status": "ok", "timings_ms": resp.get("timings"),
            "hits": [{"doc_id": h.get("doc_id"), "page": h.get("page"), "score": h.get("score")}
                     for h in resp.get("hits") or []],
            "terms": spec.get("terms"), "terms_source": spec.get("terms_source"),
            "country": item.get("country"),
            "internal": internal}


def main(argv: list[str] | None = None) -> int:
    from .aws import Cloud

    ap = argparse.ArgumentParser(description="pdf-rag home search worker")
    ap.add_argument("--name", default=socket.gethostname())
    ap.add_argument("--search-url", default="http://127.0.0.1:8085")
    ap.add_argument("--slots", type=int, default=SLOTS)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    Worker(Cloud(client_config=worker_client_config()), SearchServer(a.search_url), a.name, a.slots).run_forever()
    return 0
