#!/usr/bin/env python3
"""TF step 2: make tq50k_pooled on qdrant-pf and copy the pooled vectors
of tq50k (qdrant-tq) into it. Reads qdrant-tq only; writes qdrant-pf only.

Config: read from tq50k at run time, so that the two collections are the
same except for the vectors:
  - vectors: only pooled_rows and pooled_cols, with their tq50k params
    (size 320, Cosine, on_disk true, max_sim). No `original`.
  - hnsw_config, quantization_config (int8, quantile 0.99, always_ram),
    wal_config, optimizer_config, shard_number, on_disk_payload: the
    tq50k values.
  - one difference during the copy: indexing_threshold 0 (no HNSW build
    while the points arrive; as t2_collection.py). After the copy it is
    set to the tq50k value (20,000), and the optimizer builds the index
    once.
Copy: gRPC scroll of tq50k, 64 points per call, vectors pooled_rows and
pooled_cols, no payload; gRPC upsert of the same points, wait=true. The
point ids stay the same, so the split query can rerank by has_id. A
restart copies all points again (upsert is idempotent).
Then: exact count check, wait for green, print the config and segments.
Run as <user>.
"""
import json
import sys
import time

from t2_common import DST_C, DST_REST, grpc_client, log, rest

PF_REST = "http://127.0.0.1:6353"
PF_C = "tq50k_pooled"
BATCH = 64
NAMES = ["pooled_rows", "pooled_cols"]


def config(src):
    c, p = src["config"], src["config"]["params"]
    opt = dict(c["optimizer_config"])
    opt["indexing_threshold"] = 0
    opt = {k: v for k, v in opt.items() if v is not None}
    return {
        "vectors": {n: p["vectors"][n] for n in NAMES},
        "shard_number": p["shard_number"],
        "replication_factor": p["replication_factor"],
        "on_disk_payload": p["on_disk_payload"],
        "hnsw_config": c["hnsw_config"],
        "quantization_config": c["quantization_config"],
        "wal_config": c["wal_config"],
        "optimizers_config": opt,
    }


def count(base, c):
    return rest(base, f"/collections/{c}/points/count", {"exact": True})["count"]


def main():
    src = rest(DST_REST, f"/collections/{DST_C}")
    want = count(DST_REST, DST_C)
    names = [c["name"] for c in rest(PF_REST, "/collections")["collections"]]
    if PF_C not in names:
        body = config(src)
        log("create", PF_C, json.dumps(body))
        rest(PF_REST, f"/collections/{PF_C}", body, method="PUT")
    have = count(PF_REST, PF_C)
    if have == want:
        log(f"{PF_C} has {have} points = {DST_C}; copy skipped")
    else:
        from qdrant_client import models
        s, d = grpc_client(6343, 6344), grpc_client(6353, 6354)
        t0, off, n = time.time(), None, 0
        while True:
            recs, off = s.scroll(DST_C, limit=BATCH, offset=off, with_payload=False, with_vectors=NAMES)
            if recs:
                d.upsert(PF_C, points=[models.PointStruct(id=r.id, vector=r.vector) for r in recs], wait=True)
                n += len(recs)
                if n % (BATCH * 100) < BATCH:
                    log(f"copied {n}/{want}, {n / (time.time() - t0):.0f} points/s")
            if off is None:
                break
        log(f"copy done: {n} points in {time.time() - t0:.0f} s")
        have = count(PF_REST, PF_C)
        if have != want:
            raise SystemExit(f"COUNT MISMATCH: {PF_C} {have}, {DST_C} {want}")
    thr = src["config"]["optimizer_config"]["indexing_threshold"]
    rest(PF_REST, f"/collections/{PF_C}", {"optimizers_config": {"indexing_threshold": thr}}, method="PATCH")
    log(f"indexing_threshold -> {thr}; wait for green")
    t0 = time.time()
    while True:
        r = rest(PF_REST, f"/collections/{PF_C}")
        if r["status"] == "green" and r["indexed_vectors_count"] >= 2 * want:
            break
        if time.time() - t0 > 7200:
            raise SystemExit(f"NOT GREEN after 2 h: {r['status']}, indexed {r['indexed_vectors_count']}")
        time.sleep(10)
    log(f"green after {time.time() - t0:.0f} s: points {r['points_count']}, segments {r['segments_count']}, "
        f"indexed vectors {r['indexed_vectors_count']}")
    print("config tq50k_pooled:", json.dumps(r["config"], sort_keys=True))
    s = src["config"]
    same = {k: s[k] == r["config"][k] for k in ("hnsw_config", "quantization_config", "wal_config")}
    same["vectors"] = all(s["params"]["vectors"][n] == r["config"]["params"]["vectors"][n] for n in NAMES)
    o1, o2 = dict(s["optimizer_config"]), dict(r["config"]["optimizer_config"])
    same["optimizer_config"] = o1 == o2
    print("same as tq50k:", json.dumps(same))
    if not all(same.values()):
        print("tq50k optimizer:", json.dumps(o1, sort_keys=True))
        print("pf    optimizer:", json.dumps(o2, sort_keys=True))


if __name__ == "__main__":
    sys.exit(main())
