"""The bulk page-cache uploader (docs/plans/page-cache-bulk-v1.md, B1): spool protocol, no
overwrite, throttle, time window, pause rules, stop, resume lists."""

from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from pdfrag_cloud import jobs, pagebulk
from pdfrag_cloud.pagebulk import Uploader

D1 = "4e066489-2c76-5da9-af8d-f97b13561463"
D2 = "795876e5-1aae-573d-b0c1-7af9b28d8cae"


def err(code: str, status: int) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
                       "PutObject")


class FakeS3:
    def __init__(self, existing=(), fail=None):
        self.objects: dict[str, dict] = {k: {} for k in existing}
        self.calls: list[dict] = []
        self.fail = list(fail or [])      # errors raised by the next calls, in order

    def put_object(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise self.fail.pop(0)
        if kw.get("IfNoneMatch") == "*" and kw["Key"] in self.objects:
            raise err("PreconditionFailed", 412)
        self.objects[kw["Key"]] = kw
        return {"VersionId": f"v{len(self.calls)}"}


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept: list[float] = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


class FakeProm:
    def __init__(self, values=None, error=None):
        self.values_by_query = values or {}
        self.error = error
        self.queries: list[str] = []

    def values(self, q):
        self.queries.append(q)
        if self.error:
            raise self.error
        for k, v in self.values_by_query.items():
            if k in q:
                return v
        return [0.0]


@pytest.fixture
def spool(tmp_path: Path) -> Path:
    s = tmp_path / "spool"
    s.mkdir()
    return s


def put(spool: Path, doc: str, page: int, data: bytes = b"\x89PNG-test", w: int = 256) -> Path:
    p = spool / f"{doc}.{page}.{w}.png"
    p.write_bytes(data)
    return p


def make(s3, spool, tmp_path, clock=None, **kw) -> Uploader:
    clock = clock or Clock()
    return Uploader(s3, "bucket", spool, tmp_path / "checkpoint.tsv", clock=clock, sleep=clock.sleep,
                    poll_s=1.0, **kw)


def test_uploads_with_the_worker_headers_and_no_overwrite(spool, tmp_path):
    put(spool, D1, 1, b"aaa")
    put(spool, D1, 2, b"bbbb")
    (spool / f"{D1}.3.256.png.part").write_bytes(b"x")       # incomplete: not taken
    (spool / "missing.tsv").write_text("x\n")
    (spool / pagebulk.DONE).write_text("{}\n")
    s3 = FakeS3()
    assert make(s3, spool, tmp_path).run() == 0
    assert [c["Key"] for c in s3.calls] == [f"pages/{D1}/1/256.png", f"pages/{D1}/2/256.png"]
    c = s3.calls[0]
    assert c["IfNoneMatch"] == "*" and c["Bucket"] == "bucket"
    assert c["ContentType"] == jobs.PAGE_CONTENT_TYPE == "image/png"
    assert c["CacheControl"] == jobs.PAGE_CACHE_CONTROL == "public, max-age=31536000, immutable"
    lines = (tmp_path / "checkpoint.tsv").read_text().splitlines()
    assert lines[0] == f"pages/{D1}/1/256.png\tv1\t{hashlib.sha256(b'aaa').hexdigest()}\t3"
    assert not (spool / f"{D1}.1.256.png").exists()
    assert (spool / f"{D1}.3.256.png.part").exists()


def test_existing_object_goes_to_the_exists_list(spool, tmp_path):
    put(spool, D1, 1)
    (spool / pagebulk.DONE).touch()
    up = make(FakeS3(existing=[f"pages/{D1}/1/256.png"]), spool, tmp_path)
    assert up.run() == 0
    assert up.c.exists == 1 and up.c.uploaded == 0
    assert (tmp_path / "checkpoint.tsv.exists").read_text() == f"pages/{D1}/1/256.png\n"
    assert not (tmp_path / "checkpoint.tsv").exists()


def test_retry_then_success_and_access_denied_stops(spool, tmp_path):
    put(spool, D1, 1)
    (spool / pagebulk.DONE).touch()
    clock = Clock()
    up = make(FakeS3(fail=[err("SlowDown", 503), err("InternalError", 500)]), spool, tmp_path, clock=clock)
    assert up.run() == 0 and up.c.uploaded == 1
    assert clock.slept[:2] == [1.0, 2.0]
    put(spool, D2, 1)
    up = make(FakeS3(fail=[err("AccessDenied", 403)]), spool, tmp_path)
    assert up.run() == 3
    assert (spool / f"{D2}.1.256.png").exists()               # kept for a later run


def test_a_failed_copy_stays_in_the_spool_and_is_not_retried_in_the_run(spool, tmp_path):
    put(spool, D1, 1)
    put(spool, D1, 2)
    (spool / pagebulk.DONE).touch()
    s3 = FakeS3(fail=[err("InvalidRequest", 400)])
    up = make(s3, spool, tmp_path)
    assert up.run() == 0
    assert up.c.failed == 1 and up.c.uploaded == 1
    assert (spool / f"{D1}.1.256.png").exists()
    assert "InvalidRequest" in (tmp_path / "checkpoint.tsv.failed").read_text()


def test_token_bucket_paces_the_bytes():
    clock = Clock()
    tb = pagebulk.TokenBucket(8_000, clock)                  # 1,000 bytes/s, burst 1 s
    assert tb.take(1000) == 0.0
    assert tb.take(500) == pytest.approx(0.5)
    clock.t += 0.5
    assert tb.take(0) == 0.0


def test_uploader_sleeps_for_the_rate(spool, tmp_path):
    for p in range(1, 4):
        put(spool, D1, p, b"x" * 1000)
    (spool / pagebulk.DONE).touch()
    clock = Clock()
    up = make(FakeS3(), spool, tmp_path, clock=clock, rate_mbit=0.008)   # 1,000 bytes/s
    assert up.run() == 0
    assert sum(clock.slept) == pytest.approx(2.0)            # first object from the burst


@pytest.mark.parametrize("window,hhmm,inside", [
    ("01:00-07:00", "03:30", True), ("01:00-07:00", "07:00", False), ("01:00-07:00", "00:59", False),
    ("22:00-06:00", "23:10", True), ("22:00-06:00", "05:59", True), ("22:00-06:00", "12:00", False)])
def test_window(window, hhmm, inside):
    h, m = map(int, hhmm.split(":"))
    assert pagebulk.in_window(pagebulk.parse_window(window), dt.datetime(2026, 12, 17, h, m)) is inside


def test_window_parse_errors():
    assert pagebulk.parse_window(None) is None
    for bad in ("1-7", "01:00-01:00", "25:00"):
        with pytest.raises(ValueError):
            pagebulk.parse_window(bad)


def test_outside_the_window_pauses_both_processes(spool, tmp_path):
    put(spool, D1, 1)
    (spool / pagebulk.DONE).touch()
    t = {"now": dt.datetime(2026, 12, 17, 12, 0)}
    clock = Clock()
    up = make(FakeS3(), spool, tmp_path, clock=clock, window=pagebulk.parse_window("01:00-07:00"),
              now=lambda: t["now"])

    def sleep(s):                                             # the window opens after 3 polls
        clock.sleep(s)
        assert (spool / pagebulk.PAUSE).exists()
        if len(clock.slept) == 3:
            t["now"] = dt.datetime(2026, 12, 18, 1, 30)

    up.sleep = sleep
    assert up.run() == 0
    assert up.c.reasons == {"window": 3} and up.c.uploaded == 1
    assert not (spool / pagebulk.PAUSE).exists()


def test_a_tripped_rule_pauses_and_holds(spool, tmp_path):
    put(spool, D1, 1)
    (spool / pagebulk.DONE).touch()
    prom = FakeProm(values={"rest_responses_total": [5.0]})  # live searches
    clock = Clock()
    up = make(FakeS3(), spool, tmp_path, clock=clock, prom=prom, hold_s=10.0, check_s=2.0)

    def sleep(s):
        clock.sleep(s)
        if clock.t >= 1004:
            prom.values_by_query = {}                         # traffic gone
    up.sleep = sleep
    assert up.run() == 0
    assert up.c.uploaded == 1
    assert up.c.reasons["qdrant_requests"] >= 1 and up.c.reasons["hold"] >= 1
    assert clock.t >= 1004 + 10 - 2                           # held after the last trip


def test_prometheus_down_means_pause(spool, tmp_path):
    prom = FakeProm(error=OSError("refused"))
    up = make(FakeS3(), spool, tmp_path, prom=prom)
    assert any(r.startswith("qdrant_requests:error") for r in up.pause_reasons())


def test_uplink_rule_subtracts_the_own_rate():
    prom = FakeProm()
    pagebulk.tripped_rules(prom, pagebulk.DEFAULT_RULES, 7e6)
    q = [q for q in prom.queries if "eno2" in q][0]
    assert "- 7000000.0" in q


def test_stop_file_ends_the_run(spool, tmp_path):
    put(spool, D1, 1)
    (spool / pagebulk.STOP).touch()
    s3 = FakeS3()
    assert make(s3, spool, tmp_path).run() == 0
    assert s3.calls == []


def test_conditional_write_with_moto(aws, tmp_path):
    """The real S3 API shape: If-None-Match on an existing key answers 412 (moto)."""
    import boto3
    from conftest import BUCKET, REGION

    s3 = boto3.client("s3", region_name=REGION)
    key = f"pages/{D1}/1/256.png"
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"worker")
    spool = tmp_path / "spool"
    spool.mkdir()
    put(spool, D1, 1, b"bulk")
    put(spool, D1, 2, b"bulk2")
    (spool / pagebulk.DONE).touch()
    up = Uploader(s3, BUCKET, spool, tmp_path / "cp.tsv", poll_s=0.0, sleep=lambda s: None)
    assert up.run() == 0
    assert up.c.exists == 1 and up.c.uploaded == 1
    assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == b"worker"   # not overwritten
    head = s3.head_object(Bucket=BUCKET, Key=f"pages/{D1}/2/256.png")
    assert head["ContentType"] == "image/png" and head["CacheControl"] == jobs.PAGE_CACHE_CONTROL
