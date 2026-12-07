#!/usr/bin/env python3
"""T2 step 4: build the indexed segment of tq50k, then check the copy.

1. PATCH indexing_threshold 0 -> 20,000 (the production value). The
   optimizer turns the loaded segment into one indexed segment: HNSW on
   pooled_rows and pooled_cols, binary codes for `original`, int8 codes
   for the pooled vectors. The time from the PATCH to `green` with all
   vectors indexed is one rebuild sample for Q5.
2. Checks, written to t2_verify.json:
   C1 exact point count = pages in t2_docs.json
   C2 pages per doc_id on tq50k = the selection (facet)
   C3 50 random points, read from both instances: same payload, same
      row count per named vector, max |difference| of the f32 values
Run as <user>. Read-only on production.
"""
import json
import os
import random
import sys
import time

import numpy as np

from t2_common import DOCS, DST_C, DST_REST, HOME, SRC_C, grpc_client, log, rest

POLL_S = 30
MAX_WAIT_S = 6 * 3600


def build():
    t0 = time.time()
    # max_optimization_threads 5: the production value; after this PATCH the
    # only optimizer difference left is default_segment_number (1 against 18).
    rest(DST_REST, f"/collections/{DST_C}",
         {"optimizers_config": {"indexing_threshold": 20000, "max_optimization_threads": 5}},
         method="PATCH")
    log("PATCH indexing_threshold 20000, max_optimization_threads 5 sent")
    last = None
    while time.time() - t0 < MAX_WAIT_S:
        time.sleep(POLL_S)
        r = rest(DST_REST, f"/collections/{DST_C}")
        state = (r["status"], r["optimizer_status"] if isinstance(r["optimizer_status"], str) else "error",
                 r["segments_count"], r["indexed_vectors_count"], r["points_count"])
        if state != last:
            log("status %s, optimizer %s, segments %s, indexed vectors %s, points %s" % state)
            last = state
        if r["status"] == "green" and r["indexed_vectors_count"] >= 3 * r["points_count"] > 0:
            s = round(time.time() - t0)
            log(f"built: {s} s from the PATCH")
            return s, r
    raise SystemExit("not green after %d s" % MAX_WAIT_S)


def verify(sel):
    out = {}
    want = dict((d, n) for d, n in sel["doc_pages"])
    # C1
    n = rest(DST_REST, f"/collections/{DST_C}/points/count", {"exact": True})["count"]
    out["C1"] = {"count": n, "expected": sel["pages"], "pass": n == sel["pages"]}
    # C2
    hits = rest(DST_REST, f"/collections/{DST_C}/facet", {"key": "doc_id", "limit": 100000, "exact": True})["hits"]
    got = {h["value"]: h["count"] for h in hits}
    diff = {d: [want.get(d), got.get(d)] for d in set(want) | set(got) if want.get(d) != got.get(d)}
    out["C2"] = {"docs": len(got), "expected": len(want), "differences": diff, "pass": not diff}
    # C3
    ids = [p["id"] for p in rest(DST_REST, f"/collections/{DST_C}/points/query",
                                 {"query": {"sample": "random"}, "limit": 50})["points"]]
    src, dst = grpc_client(6333, 6334), grpc_client(6343, 6344)
    # 8 points per call: 50 points are about 80 MB, more than the 64 MB gRPC cap
    # (the first run stopped here with RESOURCE_EXHAUSTED).
    a, b = {}, {}
    for k in range(0, len(ids), 8):
        part = ids[k:k + 8]
        a.update({str(p.id): p for p in src.retrieve(SRC_C, part, with_payload=True, with_vectors=True)})
        b.update({str(p.id): p for p in dst.retrieve(DST_C, part, with_payload=True, with_vectors=True)})
    rows_ok = payload_ok = True
    maxdiff = {}
    zero_rows = 0
    for i in map(str, ids):
        payload_ok &= a[i].payload == b[i].payload
        for name, va in a[i].vector.items():
            x, y = np.asarray(va, np.float32), np.asarray(b[i].vector[name], np.float32)
            if x.shape != y.shape:
                rows_ok = False
                continue
            d = float(np.abs(x - y).max())
            maxdiff[name] = max(maxdiff.get(name, 0.0), d)
            if name == "original":
                zero_rows += int((np.abs(x).sum(axis=1) == 0).sum())
    out["C3"] = {"points": len(ids), "found_src": len(a), "found_dst": len(b),
                 "payload_equal": payload_ok, "rows_equal": rows_ok,
                 "max_abs_diff": maxdiff, "zero_rows_in_original": zero_rows,
                 "pass": len(a) == len(b) == len(ids) and payload_ok and rows_ok
                         and all(v <= 1e-6 for v in maxdiff.values())}
    return out


def main():
    sel = json.load(open(DOCS))
    if "--verify-only" in sys.argv:
        # The build is done: take the time from the log of the first run.
        build_s = int(sys.argv[sys.argv.index("--verify-only") + 1])
        info = rest(DST_REST, f"/collections/{DST_C}")
    else:
        build_s, info = build()
    res = {"made": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "build_s": build_s,
           "collection": {k: info[k] for k in ("status", "segments_count", "points_count",
                                               "indexed_vectors_count")},
           "config": info["config"]}
    res.update(verify(sel))
    json.dump(res, open(os.path.join(HOME, "t2_verify.json"), "w"), indent=1)
    for c in ("C1", "C2", "C3"):
        log(c, "PASS" if res[c]["pass"] else "FAIL", json.dumps({k: v for k, v in res[c].items() if k != "pass"}))
    return 0 if all(res[c]["pass"] for c in ("C1", "C2", "C3")) else 1


if __name__ == "__main__":
    sys.exit(main())
