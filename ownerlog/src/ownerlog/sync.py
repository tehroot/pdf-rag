"""T1, T2: incremental, read-only copy of the S3 query log and the public map files (plan §4.1).

S3 calls: ListObjectsV2 and GetObject only. Nothing is written, copied or deleted in S3.

Log keys: log/{anonymous|account}/YYYY/MM/DD/<request_id>.json, the day of the job's
`created` time (UTC). The worker writes the record when the search ends, so a search that
starts just before midnight can appear in the old day folder after a run. Each run therefore
lists from the day before the previous run's day up to today.
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import re
from pathlib import Path

from .datadir import write_atomic, write_json

TIERS = ("anonymous", "account")
KEY_RE = re.compile(
    r"^log/(?P<tier>anonymous|account)/(?P<y>\d{4})/(?P<m>\d{2})/(?P<d>\d{2})/"
    r"(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.json$")
GEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
DOCPATH_SHARDS = [f"{i:02x}" for i in range(256)]


def find_site_bucket(s3) -> str:
    """The one bucket named pdf-rag-site-*. The name is never printed."""
    names = [b["Name"] for b in s3.list_buckets().get("Buckets", []) if b["Name"].startswith("pdf-rag-site-")]
    if len(names) != 1:
        raise SystemExit(f"expected 1 site bucket, found {len(names)}; pass --bucket")
    return names[0]


def _days(start: dt.date, end: dt.date):
    d = start
    while d <= end:
        yield d
        d += dt.timedelta(days=1)


def prefixes(state: dict, today: dt.date) -> list[str]:
    last = state.get("last_run_day")
    if not last:
        return [f"log/{t}/" for t in TIERS]
    start = min(dt.date.fromisoformat(last), today) - dt.timedelta(days=1)
    return [f"log/{t}/{d:%Y/%m/%d}/" for t in TIERS for d in _days(start, today)]


def sync_log(s3, bucket: str, data: Path, today: dt.date | None = None) -> dict:
    today = today or dt.datetime.now(dt.timezone.utc).date()
    state_p = data / "state" / "sync.json"
    state = json.loads(state_p.read_text()) if state_p.exists() else {}
    gens = set(state.get("map_generations", []))
    refused = set(state.get("refused_keys", []))     # not fetched again; counted on each listing
    listed = new = bad = 0
    pager = s3.get_paginator("list_objects_v2")
    for pre in prefixes(state, today):
        for page in pager.paginate(Bucket=bucket, Prefix=pre):
            for o in page.get("Contents", []):
                key = o["Key"]
                m = KEY_RE.match(key)
                if not m:
                    bad += 1
                    continue
                listed += 1
                dest = data / "raw" / key[len("log/"):]
                if key in refused:
                    bad += 1
                    continue
                if dest.exists():
                    continue
                body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
                try:
                    rec = json.loads(body)
                except ValueError:
                    rec = None
                if not isinstance(rec, dict) or rec.get("request_id") != m["id"]:
                    refused.add(key)
                    bad += 1
                    continue
                write_atomic(dest, body)
                new += 1
                g = rec.get("map_generation")
                if isinstance(g, str) and GEN_RE.match(g):
                    gens.add(g)
    state.update(last_run_day=today.isoformat(), map_generations=sorted(gens), refused_keys=sorted(refused),
                 last_run=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
    write_json(state_p, state)
    return {"listed": listed, "new": new, "refused": bad, "map_generations": sorted(gens)}


def folder_hash(paths: list[Path]) -> str:
    """relations.json hash rule: sha256 of the concatenated lower-case hex sha256 of the files."""
    return hashlib.sha256("".join(hashlib.sha256(p.read_bytes()).hexdigest() for p in paths).encode()).hexdigest()


def sync_map(s3, bucket: str, data: Path, gen: str) -> dict:
    """Copy the public map files that the join needs (meta.json, relations.json, docpaths/) of one
    generation, once. The docpaths hash is checked against relations.json."""
    if not GEN_RE.match(gen):
        raise ValueError("bad map generation")
    root = data / "map" / gen
    if (root / "COMPLETE").exists():
        return {"generation": gen, "fetched": 0}
    fetched = 0

    def get(rel: str) -> bytes:
        nonlocal fetched
        dest = root / rel
        if not dest.exists():
            r = s3.get_object(Bucket=bucket, Key=f"map/{gen}/{rel}")
            body = r["Body"].read()
            if (r.get("ContentEncoding") or "").lower() == "gzip":   # the map publish gzips the binary files
                body = gzip.decompress(body)
            write_atomic(dest, body)
            fetched += 1
        return dest.read_bytes()

    get("meta.json")
    rel = json.loads(get("relations.json"))
    for s in DOCPATH_SHARDS:
        get(f"docpaths/{s}.bin")
    want = rel["files"]["docpaths"]["sha256"]
    got = folder_hash([root / "docpaths" / f"{s}.bin" for s in DOCPATH_SHARDS])
    if got != want:
        raise SystemExit(f"map {gen}: docpaths hash does not match relations.json")
    write_atomic(root / "COMPLETE", b"")
    return {"generation": gen, "fetched": fetched}
