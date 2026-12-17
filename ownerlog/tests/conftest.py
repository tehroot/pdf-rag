"""Synthetic fixtures only: generated queries, keys and ids. No real log record is used here."""
from __future__ import annotations

import gzip
import io
import json
import uuid
from pathlib import Path

import numpy as np
import pytest
from mapbuild.formats import encode_docpath_shard

from ownerlog.sync import DOCPATH_SHARDS, folder_hash

DOC_A = "0a000000-0000-5000-8000-000000000001"
DOC_B = "0b000000-0000-5000-8000-000000000002"
DOC_C = "0c000000-0000-5000-8000-000000000003"   # not on the map
DAY = 86400
T0 = 1_797_000_000.0          # a fixed UTC time (2026-12-11)


def make_map(root: Path, gen: str = "g9") -> Path:
    """3 topics (sizes 100, 100, 800), 2 regions; DOC_A pages 1-3 in topic 0, DOC_B page 1 in
    topic 1 and page 2 in topic 2."""
    docs = {DOC_A: [(1, 0.1, 0.1, 0), (2, 0.2, 0.1, 0), (3, 0.3, 0.1, 0)],
            DOC_B: [(1, 0.5, 0.5, 1), (2, 0.9, 0.9, 2)]}
    shards: dict[int, list] = {}
    for d, pages in docs.items():
        u = uuid.UUID(d).bytes
        shards.setdefault(u[0], []).append((u, pages))
    (root / "docpaths").mkdir(parents=True)
    for s in DOCPATH_SHARDS:
        entries = sorted(shards.get(int(s, 16), []))
        keys = np.array([list(u) for u, _ in entries], np.uint8).reshape(-1, 16)
        counts = [len(p) for _, p in entries]
        flat = [p for _, ps in entries for p in ps]
        buf = encode_docpath_shard(
            keys, counts, [p[0] for p in flat], list(range(len(flat))),
            [round(p[1] * 65535) for p in flat], [round(p[2] * 65535) for p in flat], [p[3] for p in flat])
        (root / "docpaths" / f"{s}.bin").write_bytes(buf)
    meta = {"generation": gen,
            "topics": [{"id": 0, "region": 0, "size": 100, "terms": ["alpha", "beta"], "center": [0.2, 0.1]},
                       {"id": 1, "region": 1, "size": 100, "terms": ["gamma"], "center": [0.5, 0.5]},
                       {"id": 2, "region": 1, "size": 800, "terms": ["delta"], "center": [0.9, 0.9]}],
            "regions": [{"id": 0, "size": 100, "terms": ["r0"], "topics": [0]},
                        {"id": 1, "size": 900, "terms": ["r1"], "topics": [1, 2]}]}
    (root / "meta.json").write_text(json.dumps(meta))
    h = folder_hash([root / "docpaths" / f"{s}.bin" for s in DOCPATH_SHARDS])
    (root / "relations.json").write_text(json.dumps({"files": {"docpaths": {"sha256": h}}}))
    return root


_n = 0


def rid(ts: float) -> str:
    """A UUIDv7-shaped synthetic request id."""
    global _n
    _n += 1
    return f"{int(ts * 1000):012x}"[-8:] + f"-{_n:04x}-7000-8000-{_n:012x}"


def record(query: str, hits, ts: float, client: str = "k1", tier: str = "anonymous", gen: str = "g9", **kw) -> dict:
    r = {"request_id": rid(ts), "ts_received": ts, "ts_done": ts + 1.0, "interface": "ui", "tier": tier,
         "client_key": client, "query_raw": query, "kb": None, "top_k": len(hits), "mode": None,
         "generation": "kb-test", "map_generation": gen, "status": "ok",
         "timings_ms": {"total_ms": 1000}, "hits": [{"doc_id": d, "page": p, "score": s} for d, p, s in hits],
         "internal": {"embedding": None}}
    r.update(kw)
    return r


class FakeS3:
    """list_buckets, list_objects_v2 (paginated, 2 keys a page), get_object. Records every call."""

    def __init__(self, objects: dict[str, bytes] | None = None, bucket: str = "pdf-rag-site-test"):
        self.bucket, self.objects, self.calls = bucket, dict(objects or {}), []
        self.gzipped: set[str] = set()     # keys served with Content-Encoding: gzip (as the map publish)

    def put(self, key: str, obj) -> None:
        self.objects[key] = obj if isinstance(obj, bytes) else json.dumps(obj).encode()

    def list_buckets(self):
        return {"Buckets": [{"Name": self.bucket}, {"Name": "other"}]}

    def get_paginator(self, op):
        assert op == "list_objects_v2"
        s3 = self

        class P:
            def paginate(self, Bucket, Prefix):
                s3.calls.append(("LIST", Prefix))
                keys = sorted(k for k in s3.objects if k.startswith(Prefix))
                for i in range(0, max(len(keys), 1), 2):
                    yield {"Contents": [{"Key": k} for k in keys[i:i + 2]]} if keys else {}

        return P()

    def get_object(self, Bucket, Key):
        assert Bucket == self.bucket
        self.calls.append(("GET", Key))
        if Key in self.gzipped:
            return {"Body": io.BytesIO(gzip.compress(self.objects[Key])), "ContentEncoding": "gzip"}
        return {"Body": io.BytesIO(self.objects[Key])}


@pytest.fixture
def map_root(tmp_path):
    return make_map(tmp_path / "map" / "g9")
