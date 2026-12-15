#!/usr/bin/env python3
"""TF2 step 1: the 18-segment copies of the two test collections.

  tf2_copy.py pooled   tq50k_pooled (qdrant-pf) -> tq50k_pooled_s18 (qdrant-pf, XFS /pftest)
  tf2_copy.py full     tq50k (qdrant-tq)        -> tq50k_s18        (qdrant-tq, wdtest)

Reads only the source collection; writes only the new collection, on the
same instance. Production gets no request.

Config: read from the source at run time (as tf_copy.py). Differences:
  - default_segment_number 18 at creation: Qdrant makes 18 empty
    appendable segments (local_shard/mod.rs:673-679), and each upsert
    goes to the smallest appendable segment (update/points/upsert.rs:261),
    so the points spread evenly over the 18 segments.
  - indexing_threshold 0 during the copy (no index build while the
    points arrive).
  - after the copy: PATCH indexing_threshold 20,000 (the source value) and
    default_segment_number 36. Why 36: with a segment count >= the
    default, the indexing optimizer indexes 2 segments together
    (indexing_optimizer.rs:181-200), and the result would be about 9
    segments. With 36, each of the 18 segments is indexed alone, and the
    merge optimizer plans nothing ((19 + 2) - 36 < 0, merge_optimizer.rs:132).
    The value 36 is not a production value; it only holds the layout.
Copy:
  pooled: scroll of the source, 64 points per call, pooled_rows and
          pooled_cols, no payload (as tf_copy.py).
  full:   per document (t2_docs.json, 660 documents), scroll with the
          filter doc_id, 8 points per call (the multivector batch gotcha),
          all vectors and the payload; 4 worker processes. Checkpoint
          tf2_copy_full.done: a restart skips the finished documents.
The point ids stay the same. Then: exact count = source, wait for green
with all vectors indexed, the segment layout (telemetry), the config
check against the source. Run as <user>.
"""
import json
import os
import sys
import time
from multiprocessing import Pool

from t2_common import DOCS, HOME, grpc_client, log, rest

JOBS = {
    "pooled": {"port": (6353, 6354), "src": "tq50k_pooled", "dst": "tq50k_pooled_s18",
               "names": ["pooled_rows", "pooled_cols"], "payload": False, "batch": 64},
    "full": {"port": (6343, 6344), "src": "tq50k", "dst": "tq50k_s18",
             "names": None, "payload": True, "batch": 8},
}
SEGMENTS = 18
BUILD_DEFAULT = 36
DONE = os.path.join(HOME, "tf2_copy_full.done")
_s = _d = _job = None


def base(job):
    return f"http://127.0.0.1:{job['port'][0]}"


def config(src, job):
    c, p = src["config"], src["config"]["params"]
    opt = {k: v for k, v in c["optimizer_config"].items() if v is not None}
    opt["default_segment_number"] = SEGMENTS
    opt["indexing_threshold"] = 0
    names = job["names"] or list(p["vectors"])
    return {
        "vectors": {n: p["vectors"][n] for n in names},
        "shard_number": p["shard_number"],
        "replication_factor": p["replication_factor"],
        "on_disk_payload": p["on_disk_payload"],
        "hnsw_config": c["hnsw_config"],
        "quantization_config": c["quantization_config"],
        "wal_config": c["wal_config"],
        "optimizers_config": opt,
    }


def count(b, coll, flt=None):
    body = {"exact": True}
    if flt:
        body["filter"] = flt
    return rest(b, f"/collections/{coll}/points/count", body)["count"]


def _init(job):
    global _s, _d, _job
    _job = job
    _s = _d = grpc_client(*job["port"])


def _points(recs):
    from qdrant_client import models
    return [models.PointStruct(id=r.id, vector=r.vector, payload=r.payload or {}) for r in recs]


def copy_doc(item):
    from qdrant_client import models
    doc, expected = item
    flt = models.Filter(must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc))])
    t0, off, n = time.time(), None, 0
    while True:
        recs, off = _s.scroll(_job["src"], scroll_filter=flt, limit=_job["batch"], offset=off,
                              with_payload=True, with_vectors=True)
        if recs:
            _d.upsert(_job["dst"], points=_points(recs), wait=True)
            n += len(recs)
        if off is None:
            break
    return {"doc": doc, "pages": n, "expected": expected, "s": round(time.time() - t0, 2)}


def copy_full(job):
    docs = [tuple(d) for d in json.load(open(DOCS))["doc_pages"]]
    done = {json.loads(x)["doc"] for x in open(DONE)} if os.path.exists(DONE) else set()
    todo = [d for d in docs if d[0] not in done]
    total = sum(n for _, n in todo)
    log(f"full copy: {len(docs)} documents, {len(done)} done before, {len(todo)} to copy ({total} points), 4 workers")
    t0, pages, bad = time.time(), 0, 0
    with Pool(4, initializer=_init, initargs=(job,)) as pool, open(DONE, "a") as f:
        for i, r in enumerate(pool.imap_unordered(copy_doc, todo), 1):
            if r["pages"] != r["expected"]:
                bad += 1
                log("COUNT MISMATCH", json.dumps(r))
                continue                      # not in DONE: a restart repeats it
            f.write(json.dumps(r) + "\n")
            f.flush()
            pages += r["pages"]
            if i % 25 == 0 or i == len(todo):
                rate = pages / (time.time() - t0)
                log(f"{i}/{len(todo)} docs, {pages}/{total} points, {rate:.1f} points/s, "
                    f"ETA {(total - pages) / max(rate, 0.01) / 60:.0f} min")
    log(f"full copy done: {pages} points in {time.time() - t0:.0f} s, {bad} mismatches")
    if bad:
        raise SystemExit("COPY MISMATCH: run again (the checkpoint skips the good documents)")


def copy_pooled(job):
    from qdrant_client import models
    c = grpc_client(*job["port"])
    want = count(base(job), job["src"])
    t0, off, n = time.time(), None, 0
    while True:
        recs, off = c.scroll(job["src"], limit=job["batch"], offset=off, with_payload=False,
                             with_vectors=job["names"])
        if recs:
            c.upsert(job["dst"], points=[models.PointStruct(id=r.id, vector=r.vector) for r in recs], wait=True)
            n += len(recs)
            if n % (job["batch"] * 100) < job["batch"]:
                log(f"copied {n}/{want}, {n / (time.time() - t0):.0f} points/s")
        if off is None:
            break
    log(f"pooled copy done: {n} points in {time.time() - t0:.0f} s")


def layout(b, coll):
    """Points per segment from the telemetry; prints the error and goes on if the shape differs."""
    try:
        t = rest(b, "/telemetry?details_level=4")
        for col in t["collections"]["collections"]:
            if col["id"] != coll:
                continue
            for sh in col["shards"]:
                segs = sh["local"]["segments"]
                rows = sorted((s["info"]["num_points"], s["info"]["segment_type"]) for s in segs)
                log(f"layout {coll}: {len(segs)} segments, points per segment {[r[0] for r in rows]}, "
                    f"types {sorted({r[1] for r in rows})}")
    except Exception as e:      # telemetry shape only; the run goes on
        log(f"layout {coll}: telemetry not read: {e!r}")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in JOBS:
        raise SystemExit(__doc__)
    job = JOBS[sys.argv[1]]
    b = base(job)
    src = rest(b, f"/collections/{job['src']}")
    want = count(b, job["src"])
    names = [c["name"] for c in rest(b, "/collections")["collections"]]
    if job["dst"] not in names:
        body = config(src, job)
        log("create", job["dst"], json.dumps(body))
        rest(b, f"/collections/{job['dst']}", body, method="PUT")
        for field, info in src.get("payload_schema", {}).items():
            rest(b, f"/collections/{job['dst']}/index?wait=true",
                 {"field_name": field, "field_schema": info["data_type"]}, method="PUT")
            log(f"payload index {field} {info['data_type']}")
    have = count(b, job["dst"])
    if have == want:
        log(f"{job['dst']} has {have} points = {job['src']}; copy skipped")
    else:
        copy_full(job) if job["payload"] else copy_pooled(job)
        have = count(b, job["dst"])
        if have != want:
            raise SystemExit(f"COUNT MISMATCH: {job['dst']} {have}, {job['src']} {want}")
        log(f"exact count {have} = {job['src']}")
    layout(b, job["dst"])

    thr = src["config"]["optimizer_config"]["indexing_threshold"]
    target = src["indexed_vectors_count"]
    rest(b, f"/collections/{job['dst']}",
         {"optimizers_config": {"indexing_threshold": thr, "default_segment_number": BUILD_DEFAULT}}, method="PATCH")
    log(f"indexing_threshold -> {thr}, default_segment_number -> {BUILD_DEFAULT}; "
        f"wait for green and {target} indexed vectors (the source value)")
    t0 = time.time()
    while True:
        r = rest(b, f"/collections/{job['dst']}")
        if r["status"] == "green" and r["indexed_vectors_count"] >= target:
            break
        if time.time() - t0 > 4 * 3600:
            raise SystemExit(f"NOT GREEN after 4 h: {r['status']}, indexed {r['indexed_vectors_count']}")
        time.sleep(15)
    log(f"green after {time.time() - t0:.0f} s: points {r['points_count']}, segments {r['segments_count']}, "
        f"indexed vectors {r['indexed_vectors_count']}")
    layout(b, job["dst"])
    s, d = src["config"], r["config"]
    same = {k: s[k] == d[k] for k in ("hnsw_config", "quantization_config", "wal_config")}
    same["vectors"] = all(s["params"]["vectors"][n] == d["params"]["vectors"][n] for n in d["params"]["vectors"])
    print("same as the source:", json.dumps(same))
    print("optimizer source:", json.dumps(s["optimizer_config"], sort_keys=True))
    print("optimizer copy:  ", json.dumps(d["optimizer_config"], sort_keys=True))
    if not all(same.values()):
        raise SystemExit("CONFIG DIFFERS from the source")


if __name__ == "__main__":
    sys.exit(main())
