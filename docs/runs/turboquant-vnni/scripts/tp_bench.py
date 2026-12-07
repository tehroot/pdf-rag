#!/usr/bin/env python3
"""TP: one pass of the split query Xp (TF) with a timestamp at each step,
so that the perf data can be cut per query and per stage. Only reads:
the script sends queries and changes nothing.

  tp_bench.py LABEL OUTFILE

Xp, as in tf_bench.py: (1) one batch request to tq50k_pooled on qdrant-pf
(NVMe): pooled_rows 100 + pooled_cols 100, hnsw_ef 128, rescore true,
oversampling 2.0; (2) the union of the ids; (3) the rerank on tq50k
(qdrant-tq): `original`, has_id(union), rescore false, limit 10.
50 queries of recall/query_vectors.json, 1 client, in file order.

One JSON line per query:
  t0      CLOCK_MONOTONIC ns before the prefetch request is encoded
  t0s     the prefetch request body is encoded; the send starts
  t1      the prefetch response is decoded
  t1s     the rerank request body is encoded; the send starts
  t2      the rerank response is decoded
  srv_pf  Qdrant's own `time` of the prefetch response (s)
  srv_rr  Qdrant's own `time` of the rerank response (s)
  cand    number of candidates; top10 ids
perf runs with `-k CLOCK_MONOTONIC`, so its timestamps and t0..t2 use
the same clock.
"""
import json
import sys
import time
import urllib.request

from t2_common import DST_C, DST_REST
from t3_bench import QUERIES, k1
from t4_bench import k3

PF_REST = "http://127.0.0.1:6353"
PF_C = "tq50k_pooled"
RS2 = {"hnsw_ef": 128, "quantization": {"rescore": True, "oversampling": 2.0}}
NORS = {"quantization": {"rescore": False}}


def now():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def post(url, body):
    """Returns (ts_send, decoded response)."""
    data = json.dumps(body).encode()
    ts = now()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=620) as r:
        return ts, json.load(r)


def one(v):
    t0 = now()
    t0s, r1 = post(f"{PF_REST}/collections/{PF_C}/points/query/batch?timeout=600",
                   {"searches": [k1(v, "pooled_rows", RS2), k1(v, "pooled_cols", RS2)]})
    t1 = now()
    cand = list(dict.fromkeys(p["id"] for res in r1["result"] for p in res["points"]))
    t1s, r2 = post(f"{DST_REST}/collections/{DST_C}/points/query?timeout=600", k3(v, cand, NORS))
    t2 = now()
    return {"t0": t0, "t0s": t0s, "t1": t1, "t1s": t1s, "t2": t2,
            "srv_pf": r1.get("time"), "srv_rr": r2.get("time"),
            "cand": len(cand), "top10": [p["id"] for p in r2["result"]["points"]]}


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    label, out = sys.argv[1], sys.argv[2]
    qs = json.load(open(QUERIES))
    tot = []
    with open(out, "a") as f:
        for i, q in enumerate(qs):
            rec = one(q["vectors"])
            rec.update({"label": label, "i": i, "query": q["query"]})
            f.write(json.dumps(rec) + "\n")
            f.flush()
            tot.append((rec["t2"] - rec["t0"]) / 1e9)
    tot.sort()
    print(f"{label}: {len(tot)} queries, p50 {tot[len(tot) // 2]:.3f} s, "
          f"p90 {tot[int(0.9 * len(tot))]:.3f} s, max {tot[-1]:.3f} s, sum {sum(tot):.2f} s", flush=True)


if __name__ == "__main__":
    main()
