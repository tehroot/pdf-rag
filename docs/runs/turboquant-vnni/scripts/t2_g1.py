#!/usr/bin/env python3
"""T2 step 5: the pooled truth G1 on tq50k.

For each of the 50 production queries and each pooled vector
(pooled_rows, pooled_cols): the exact f32 MaxSim top 100 over all 50,087
pages. `exact: true` turns off the HNSW walk (full scan of the segment);
`quantization.ignore: true` turns off the int8 codes (f32 scores). So
the result has no HNSW error and no quantization error: it is the
correct answer of *pooled* search, the reference for T3.

Checks (written to g1_meta.json):
  R  repeat: the first 3 queries again; ids and scores must be equal
  M  MaxSim by hand: for 5 queries x 2 vectors, ranks 1 and 100: read the
     stored pooled vectors, compute sum_i max_j <q_i/|q_i|, p_j> in NumPy,
     compare with Qdrant's score (|difference| <= 1e-3)
Output g1.json has the same shape as production's ground_truth.json:
  {query text: {vector name: [[point id, score], ... 100]}}
Only qdrant-tq is read. Run as <user>.
"""
import json
import os
import sys
import time

import numpy as np

from t2_common import DST_C, DST_REST, HOME, log, rest

QV = "/srv/pdf-corpus/ingest/recall/query_vectors.json"
NAMES = ("pooled_rows", "pooled_cols")
LIMIT = 100
OUT = os.path.join(HOME, "g1.json")
META = os.path.join(HOME, "g1_meta.json")


def exact(qvec, name, limit=LIMIT):
    body = {"query": qvec, "using": name, "limit": limit, "with_payload": False,
            "params": {"exact": True, "quantization": {"ignore": True}}}
    return rest(DST_REST, f"/collections/{DST_C}/points/query?timeout=600", body, timeout=620)["points"]


def maxsim(qvec, pvec):
    q = np.asarray(qvec, np.float64)
    p = np.asarray(pvec, np.float64)
    q /= np.linalg.norm(q, axis=1, keepdims=True)      # Cosine: Qdrant normalizes the query
    p /= np.linalg.norm(p, axis=1, keepdims=True)      # stored vectors are normalized already
    return float((q @ p.T).max(axis=1).sum())          # max over page rows j, sum over query tokens i


def main():
    if os.path.exists(OUT):
        log(f"{OUT} exists; nothing done")
        return 0
    qs = json.load(open(QV))
    info = rest(DST_REST, f"/collections/{DST_C}")
    if info["status"] != "green":
        raise SystemExit(f"tq50k is {info['status']}, not green")
    log(f"{len(qs)} queries, tokens per query min {min(len(q['vectors']) for q in qs)} "
        f"max {max(len(q['vectors']) for q in qs)}, points {info['points_count']}")

    gt, times = {}, {n: [] for n in NAMES}
    t0 = time.time()
    for i, q in enumerate(qs):
        gt[q["query"]] = {}
        for name in NAMES:
            t = time.time()
            pts = exact(q["vectors"], name)
            times[name].append(round(time.time() - t, 3))
            gt[q["query"]][name] = [[p["id"], p["score"]] for p in pts]
        if (i + 1) % 10 == 0:
            log(f"{i + 1}/{len(qs)} queries")
    log(f"G1 done in {time.time() - t0:.0f} s")

    # R: repeat
    rep = []
    for q in qs[:3]:
        for name in NAMES:
            again = [[p["id"], p["score"]] for p in exact(q["vectors"], name)]
            rep.append(again == gt[q["query"]][name])
    # M: MaxSim by hand
    diffs = []
    for q in qs[:5]:
        for name in NAMES:
            row = gt[q["query"]][name]
            for rank in (0, len(row) - 1):
                pid, score = row[rank]
                p = rest(DST_REST, f"/collections/{DST_C}/points",
                         {"ids": [pid], "with_payload": False, "with_vector": [name]})[0]
                diffs.append(abs(maxsim(q["vectors"], p["vector"][name]) - score))
    checks = {
        "R": {"pairs": len(rep), "equal": sum(rep), "pass": all(rep)},
        "M": {"scores": len(diffs), "max_abs_diff": max(diffs), "pass": max(diffs) <= 1e-3},
        "full": {"pass": all(len(v[n]) == LIMIT for v in gt.values() for n in NAMES)},
    }
    sec = {n: {"median": float(np.median(t)), "max": max(t)} for n, t in times.items()}
    json.dump(gt, open(OUT, "w"))
    json.dump({"made": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "collection": DST_C,
               "points": info["points_count"], "limit": LIMIT,
               "params": {"exact": True, "quantization": {"ignore": True}},
               "seconds_per_query": sec, "times": times, "checks": checks}, open(META, "w"), indent=1)
    log("seconds per query", json.dumps(sec))
    for k, v in checks.items():
        log(k, "PASS" if v["pass"] else "FAIL", json.dumps(v))
    return 0 if all(v["pass"] for v in checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
