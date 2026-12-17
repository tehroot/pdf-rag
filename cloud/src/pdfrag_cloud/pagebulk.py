"""Bulk page cache: the uploader (docs/plans/page-cache-bulk-v1.md, step B1).

PageBulk (Java, in the server-search image) writes complete page copies into a spool
directory as <doc>.<page>.<w>.png. This process uploads them to the site bucket as
pages/<doc>/<page>/<w>.png, with the same headers as the worker's on-demand copies, and:

- never overwrites: every PUT carries If-None-Match: * ; a 412 means the object exists
  (the worker made it meanwhile), so the copy goes to the "exists" list, not to S3;
- throttles: a token bucket on the uploaded bytes (--rate-mbit, default 7 Mbit/s);
- pauses: outside the time window (--window), on a pause rule (Prometheus of c240mon), or
  when Prometheus does not answer. While paused it writes spool/PAUSE, so PageBulk stops
  making copies too. A rule that trips holds the pause for --hold-s after all rules are clear;
- stops: spool/STOP ends both processes after the current object;
- resumes: the checkpoint file (key, VersionId, SHA-256, bytes; one line per upload) is also
  a skip list for PageBulk (--skip) and the rollback list (delete-objects with VersionId);
- ends when spool/DONE exists (PageBulk finished) and the spool holds no copy.

Credentials and bucket: the standard AWS environment variables of the bulk IAM user (plan
§3.4, C1: PutObject on pages/*/256.png only) and PDF_RAG_SITE_BUCKET, from a root-only
EnvironmentFile. Exit codes: 0 done or stopped, 2 usage, 3 access denied (check the key).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import jobs

log = logging.getLogger("pdfrag_cloud.pagebulk")

SPOOL_NAME = re.compile(r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.([1-9][0-9]*)\.(256|512|1024)\.png$")
PAUSE, STOP, DONE = "PAUSE", "STOP", "DONE"
RETRY_CODES = {"InternalError", "ServiceUnavailable", "SlowDown", "RequestTimeout", "ConditionalRequestConflict",
               "500", "503", "409"}
DENIED_CODES = {"AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "ExpiredToken", "403"}

# Pause rules (plan §3.5): (name, PromQL, threshold). The rule trips when the query returns any
# series with a value above the threshold. "{rate}" is replaced with the upload rate in bit/s.
# Tank HDD = the node_disk_info model HUH721010* (the sd* names change between boots).
TANK = 'node_disk_info{model=~"HUH721010.*"}'
DEFAULT_RULES: list[tuple[str, str, float]] = [
    ("qdrant_requests", 'sum(rate(rest_responses_total{job="qdrant"}[1m])) + '
                        'sum(rate(grpc_responses_total{job="qdrant"}[1m]))', 2.0),
    ("tank_read_await", f'max((rate(node_disk_read_time_seconds_total[1m]) / '
                        f'clamp_min(rate(node_disk_reads_completed_total[1m]), 1)) * on(device) group_left {TANK})', 0.020),
    ("tank_util", f'max(rate(node_disk_io_time_seconds_total[1m]) * on(device) group_left {TANK})', 0.40),
    ("uplink_other", 'rate(node_network_transmit_bytes_total{device="eno2"}[1m]) * 8 - {rate}', 10e6),
    ("load1", "node_load1", 24.0),
    ("swap_used", "node_memory_SwapTotal_bytes - node_memory_SwapFree_bytes", 1 << 30),
]


# --- small parts (each tested on its own) -------------------------------------------------------
def parse_window(s: str | None) -> tuple[dt.time, dt.time] | None:
    """'HH:MM-HH:MM' (local time; may wrap past midnight) or None for no window."""
    if not s:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})", s.strip())
    if not m:
        raise ValueError(f"window must be HH:MM-HH:MM, got {s!r}")
    a, b = dt.time(int(m[1]), int(m[2])), dt.time(int(m[3]), int(m[4]))
    if a == b:
        raise ValueError("window start and end are equal")
    return a, b


def in_window(window: tuple[dt.time, dt.time] | None, now: dt.datetime) -> bool:
    if window is None:
        return True
    a, b, t = window[0], window[1], now.time()
    return a <= t < b if a < b else (t >= a or t < b)


class TokenBucket:
    """Bytes per second with a burst of one second. take(n) returns the seconds to wait."""

    def __init__(self, rate_bps: float, clock: Callable[[], float]):
        self.rate = rate_bps / 8.0
        self.cap = self.rate
        self.tokens = self.cap
        self.clock = clock
        self.t = clock()

    def take(self, n: int) -> float:
        now = self.clock()
        self.tokens = min(self.cap, self.tokens + (now - self.t) * self.rate)
        self.t = now
        self.tokens -= n
        return 0.0 if self.tokens >= 0 else -self.tokens / self.rate


class Prometheus:
    """Instant queries against the c240mon Prometheus (127.0.0.1:9090)."""

    def __init__(self, url: str, timeout: float = 5.0):
        self.url = url.rstrip("/")
        self.timeout = timeout

    def values(self, query: str) -> list[float]:
        q = urllib.parse.urlencode({"query": query})
        with urllib.request.urlopen(f"{self.url}/api/v1/query?{q}", timeout=self.timeout) as r:
            body = json.load(r)
        if body.get("status") != "success":
            raise RuntimeError(f"prometheus: {body.get('error')}")
        return [float(s["value"][1]) for s in body["data"]["result"]]


def tripped_rules(prom, rules, rate_bps: float) -> list[str]:
    """Names of the rules above their threshold. A failed query counts as tripped (fail safe)."""
    out = []
    for name, query, limit in rules:
        try:
            vals = prom.values(query.replace("{rate}", repr(float(rate_bps))))
        except Exception as e:  # noqa: BLE001 - no data = no confidence = pause
            out.append(f"{name}:error:{type(e).__name__}")
            continue
        if any(v > limit for v in vals):
            out.append(name)
    return out


def error_code(e: Exception) -> str:
    resp = getattr(e, "response", None) or {}
    code = str((resp.get("Error") or {}).get("Code") or "")
    status = str((resp.get("ResponseMetadata") or {}).get("HTTPStatusCode") or "")
    return code or status


# --- the uploader ---------------------------------------------------------------------------------
@dataclass
class Counters:
    uploaded: int = 0
    exists: int = 0
    failed: int = 0
    bytes: int = 0
    paused_s: float = 0.0
    reasons: dict = field(default_factory=dict)

    def line(self) -> str:
        return json.dumps(self.__dict__, separators=(",", ":"))


class Uploader:
    def __init__(self, s3, bucket: str, spool: Path, checkpoint: Path, *, rate_mbit: float = 7.0,
                 prom=None, rules=None, window=None, hold_s: float = 300.0, check_s: float = 30.0,
                 poll_s: float = 5.0, retries: int = 5, clock=time.monotonic, sleep=time.sleep,
                 now=dt.datetime.now):
        self.s3, self.bucket, self.spool, self.checkpoint = s3, bucket, spool, checkpoint
        self.rate_bps = rate_mbit * 1e6
        self.bucket_tokens = TokenBucket(self.rate_bps, clock)
        self.prom, self.rules = prom, DEFAULT_RULES if rules is None else rules
        self.window, self.hold_s, self.check_s, self.poll_s, self.retries = window, hold_s, check_s, poll_s, retries
        self.clock, self.sleep, self.now = clock, sleep, now
        self.c = Counters()
        self.hold_until = float("-inf")
        self.next_check = float("-inf")
        self.paused_reason: list[str] = []
        self.failed_keys: set[str] = set()   # kept in the spool for a later run, skipped in this one
        self.exists_file = checkpoint.with_name(checkpoint.name + ".exists")
        self.failed_file = checkpoint.with_name(checkpoint.name + ".failed")

    # pause state ------------------------------------------------------------------------------
    def pause_reasons(self) -> list[str]:
        t = self.clock()
        if not in_window(self.window, self.now()):
            return ["window"]
        if self.prom is not None and t >= self.next_check:
            self.next_check = t + self.check_s
            self.paused_reason = tripped_rules(self.prom, self.rules, self.rate_bps)
            if self.paused_reason:
                self.hold_until = t + self.hold_s
        if self.paused_reason:
            return self.paused_reason
        if t < self.hold_until:
            return ["hold"]
        return []

    def set_pause(self, on: bool) -> None:
        p = self.spool / PAUSE
        if on and not p.exists():
            p.write_text("uploader\n")
        elif not on and p.exists():
            p.unlink()

    # one object ---------------------------------------------------------------------------------
    def upload(self, path: Path, key: str) -> str:
        """'uploaded', 'exists' or 'failed'. Raises PermissionError on access denied."""
        data = path.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        wait = self.bucket_tokens.take(len(data))
        if wait > 0:
            self.sleep(wait)
        for attempt in range(self.retries):
            try:
                r = self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, IfNoneMatch="*",
                                       ContentType=jobs.PAGE_CONTENT_TYPE, CacheControl=jobs.PAGE_CACHE_CONTROL)
            except Exception as e:  # noqa: BLE001 - classified below
                code = error_code(e)
                if code in ("PreconditionFailed", "412"):
                    _append(self.exists_file, f"{key}\n")
                    return "exists"
                if code in DENIED_CODES:
                    raise PermissionError(f"{code} on {key}") from e
                if (code in RETRY_CODES or code == "") and attempt < self.retries - 1:
                    self.sleep(min(60.0, 2.0 ** attempt))
                    continue
                _append(self.failed_file, f"{key}\t{code or type(e).__name__}\n")
                return "failed"
            _append(self.checkpoint, f"{key}\t{r.get('VersionId', '')}\t{sha}\t{len(data)}\n")
            self.c.bytes += len(data)
            return "uploaded"
        return "failed"  # not reached: the last attempt returns above

    def copies(self) -> list[tuple[Path, str]]:
        out = []
        for p in sorted(self.spool.iterdir()):
            m = SPOOL_NAME.match(p.name)
            if m and (key := f"pages/{m[1]}/{m[2]}/{m[3]}.png") not in self.failed_keys:
                out.append((p, key))
        return out

    # main loop ----------------------------------------------------------------------------------
    def run(self) -> int:
        last_log = self.clock()
        while True:
            if (self.spool / STOP).exists():
                log.info("STOP: %s", self.c.line())
                return 0
            reasons = self.pause_reasons()
            if reasons:
                self.set_pause(True)
                for r in reasons:
                    self.c.reasons[r.split(":")[0]] = self.c.reasons.get(r.split(":")[0], 0) + 1
                self.sleep(self.poll_s)
                self.c.paused_s += self.poll_s
                continue
            self.set_pause(False)
            batch = self.copies()
            if not batch:
                if (self.spool / DONE).exists():
                    log.info("done: %s", self.c.line())
                    return 0
                self.sleep(self.poll_s)
                continue
            for path, key in batch:
                if (self.spool / STOP).exists() or self.pause_reasons():
                    break
                try:
                    res = self.upload(path, key)
                except PermissionError as e:
                    log.error("access denied, stop: %s (%s)", e, self.c.line())
                    return 3
                setattr(self.c, res, getattr(self.c, res) + 1)
                if res == "failed":
                    self.failed_keys.add(key)
                else:
                    path.unlink()
                if self.clock() - last_log >= 60:
                    last_log = self.clock()
                    log.info("progress: %s", self.c.line())


def _append(path: Path, line: str) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="pdf-rag bulk page cache: upload the PageBulk spool to S3")
    ap.add_argument("--spool", required=True, type=Path)
    ap.add_argument("--checkpoint", required=True, type=Path)
    ap.add_argument("--bucket", default=os.environ.get("PDF_RAG_SITE_BUCKET"))
    ap.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
    ap.add_argument("--rate-mbit", type=float, default=7.0)
    ap.add_argument("--window", help="local time HH:MM-HH:MM, e.g. 01:00-07:00 (default: none)")
    ap.add_argument("--prometheus", default="http://127.0.0.1:9090", help="'off' disables the pause rules")
    ap.add_argument("--hold-s", type=float, default=300.0)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not a.bucket:
        ap.error("--bucket or PDF_RAG_SITE_BUCKET is required")
    if a.rate_mbit <= 0:
        ap.error("--rate-mbit must be > 0")
    try:
        window = parse_window(a.window)
    except ValueError as e:
        ap.error(str(e))
    import boto3

    up = Uploader(boto3.client("s3", region_name=a.region), a.bucket, a.spool, a.checkpoint,
                  rate_mbit=a.rate_mbit, window=window, hold_s=a.hold_s,
                  prom=None if a.prometheus == "off" else Prometheus(a.prometheus))
    return up.run()


if __name__ == "__main__":
    sys.exit(main())
