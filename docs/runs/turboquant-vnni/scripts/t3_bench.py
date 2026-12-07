#!/usr/bin/env python3
"""T3: measure the current pooled quantization of tq50k (qdrant-tq).

  t3_bench.py reference          once: the exact service answer (R)
  t3_bench.py LABEL              all measurements for the current config
  t3_bench.py LABEL --load S V   S seconds of 8-client service load with
                                 variant V, no records (for perf)

Only reads: the script sends queries to qdrant-tq and changes nothing.

Query kinds (the 50 queries of recall/query_vectors.json):
  K1  one prefetch on pooled_rows (and once on pooled_cols, for quality),
      limit 100, hnsw_ef 128
  K2  the service shape: prefetch pooled_rows 100 + pooled_cols 100,
      rerank on `original`, limit 10, rerank `rescore: false`
      (the production request, query-path.md 4.3, without payload)

Variants of the prefetch params (both prefetches, and K1):
  rs1   rescore true,  oversampling 1.0
  rs2   rescore true,  oversampling 2.0   (production)
  nors  rescore false                     (added 2026-12-03, user decision:
                                           no f32 read in the prefetch)

For each variant:
  1. warm pass, 1 client: K1 rows, K1 cols, K2; the result ids give the
     quality figures
  2. measured: K1 rows and K2 at 1, 8 and 16 clients, 3 passes of the
     50 queries each; p50, p90, p99, max, queries per second

Quality:
  K1 against G1 (exact f32 pooled top 100, g1.json): recall@100,
     recall@50, top-1 (the same definitions as recall_check.py)
  K2 against R (the reference: exact prefetches, rerank with
     quantization ignored, so f32 on all three stages): top-1 agreement
     and mean overlap of the top 10
  K2 against P0 rs2 (the production config), when P0 is measured

Reads from the wdtest disks (sdg, sdh) and the ARC counters are
recorded for each run.
"""
import json
import os
import statistics as st
import sys
import threading
import time
import urllib.request

from t2_common import DST_C, DST_REST, HOME, log

QUERIES = "/srv/pdf-corpus/ingest/recall/query_vectors.json"
G1 = os.path.join(HOME, "g1.json")
REF = os.path.join(HOME, "t3_reference.json")
RAW = os.path.join(HOME, "t3_raw.jsonl")
RES = os.path.join(HOME, "t3_results.jsonl")
DISKS = {"sdg", "sdh"}                      # pool wdtest
URL = f"{DST_REST}/collections/{DST_C}/points/query?timeout=600"
EF = 128
VARIANTS = {
    "rs1": {"hnsw_ef": EF, "quantization": {"rescore": True, "oversampling": 1.0}},
    "rs2": {"hnsw_ef": EF, "quantization": {"rescore": True, "oversampling": 2.0}},
    "nors": {"hnsw_ef": EF, "quantization": {"rescore": False}},
}
CLIENTS = (1, 8, 16)
PASSES = 3


def k1(v, using, params):
    return {"query": v, "using": using, "limit": 100, "with_payload": False, "params": params}


def k2(v, params, rerank=None):
    return {"prefetch": [{"query": v, "using": "pooled_rows", "limit": 100, "params": params},
                         {"query": v, "using": "pooled_cols", "limit": 100, "params": params}],
            "query": v, "using": "original", "limit": 10, "with_payload": False,
            "params": rerank or {"quantization": {"rescore": False}}}


def post(body):
    req = urllib.request.Request(URL, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=620) as r:
        return [p["id"] for p in json.load(r)["result"]["points"]]


def io_now():
    rd = {}
    for line in open("/proc/diskstats"):
        f = line.split()
        if f[2] in DISKS:
            rd[f[2]] = int(f[5]) * 512
    arc = {}
    for line in open("/proc/spl/kstat/zfs/arcstats").readlines()[2:]:
        k, _, v = line.split()
        if k in ("hits", "misses"):
            arc[k] = int(v)
    return rd, arc


def run(bodies, clients):
    """Send all bodies with CLIENTS threads; return latencies, ids, io."""
    lat, ids, lock, nxt = [None] * len(bodies), [None] * len(bodies), threading.Lock(), [0]

    def worker():
        while True:
            with lock:
                i = nxt[0]
                nxt[0] += 1
            if i >= len(bodies):
                return
            t = time.perf_counter()
            ids[i] = post(bodies[i])
            lat[i] = time.perf_counter() - t

    (rd0, arc0) = io_now()
    t0 = time.perf_counter()
    th = [threading.Thread(target=worker) for _ in range(clients)]
    [t.start() for t in th]
    [t.join() for t in th]
    el = time.perf_counter() - t0
    (rd1, arc1) = io_now()
    s = sorted(lat)
    pct = lambda p: round(s[min(len(s) - 1, int(p * len(s)))], 4)
    stats = {"clients": clients, "n": len(s), "qps": round(len(s) / el, 2), "p50_s": round(st.median(s), 4),
             "p90_s": pct(0.90), "p99_s": pct(0.99), "max_s": round(s[-1], 4),
             "disk_read_mb": round(sum(rd1[d] - rd0[d] for d in DISKS) / 1e6, 1),
             "arc_hits": arc1["hits"] - arc0["hits"], "arc_misses": arc1["misses"] - arc0["misses"]}
    return stats, ids


def k1_quality(qs, ids, g1, using):
    r100, r50, t1 = [], [], []
    for q, got in zip(qs, ids):
        g = g1[q["query"]][using]
        truth = [x[0] for x in g]
        r100.append(len(set(got) & set(truth)) / len(truth))
        r50.append(len(set(got[:50]) & set(truth[:50])) / 50)
        t1.append(bool(got) and got[0] == truth[0])
    return {"recall@100": round(st.mean(r100), 4), "recall@50": round(st.mean(r50), 4),
            "top1": round(st.mean(t1), 3)}


def k2_quality(qs, ids, ref, name):
    t1 = [bool(got) and got[0] == ref[q["query"]][0] for q, got in zip(qs, ids)]
    ov = [len(set(got) & set(ref[q["query"]])) / 10 for q, got in zip(qs, ids)]
    return {f"top1_vs_{name}": round(st.mean(t1), 3), f"overlap10_vs_{name}": round(st.mean(ov), 3)}


def p0_ref():
    if not os.path.exists(RAW):
        return None
    for line in open(RAW):
        r = json.loads(line)
        if r["label"] == "P0" and r["variant"] == "rs2" and r["kind"] == "K2":
            return r["ids"]
    return None


def reference(qs):
    if os.path.exists(REF):
        log("reference exists, skipped")
        return
    exact = {"exact": True, "quantization": {"ignore": True}}
    bodies = [k2(q["vectors"], exact, {"quantization": {"ignore": True}}) for q in qs]
    stats, ids = run(bodies, 1)
    json.dump({q["query"]: i for q, i in zip(qs, ids)}, open(REF, "w"))
    log("reference (exact prefetches, f32 rerank)", json.dumps(stats))
    log("query rows:", [len(q["vectors"]) for q in qs])


def measure(label, qs):
    g1, ref, p0 = json.load(open(G1)), json.load(open(REF)), p0_ref()
    out, raw = open(RES, "a"), open(RAW, "a")
    for vname, params in VARIANTS.items():
        # 1. warm pass with the quality figures
        for kind, using in (("K1", "pooled_rows"), ("K1c", "pooled_cols"), ("K2", None)):
            bodies = [k2(q["vectors"], params) if kind == "K2" else k1(q["vectors"], using, params) for q in qs]
            stats, ids = run(bodies, 1)
            if kind == "K2":
                qual = k2_quality(qs, ids, ref, "R")
                if p0 is not None:
                    qual.update(k2_quality(qs, ids, {q["query"]: i for q, i in zip(qs, p0)}, "P0rs2"))
            else:
                qual = k1_quality(qs, ids, g1, using)
            rec = {"label": label, "variant": vname, "kind": kind, "pass": "warm", **stats, **qual,
                   "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
            out.write(json.dumps(rec) + "\n"); out.flush()
            raw.write(json.dumps({"label": label, "variant": vname, "kind": kind, "ids": ids}) + "\n"); raw.flush()
            log(label, vname, kind, "warm", json.dumps(qual), f"p50 {stats['p50_s']} s")
            if label == "P0" and vname == "rs2" and kind == "K2":
                p0 = ids
        # 2. measured passes
        for kind in ("K1", "K2"):
            bodies = [k2(q["vectors"], params) if kind == "K2" else k1(q["vectors"], "pooled_rows", params)
                      for q in qs] * PASSES
            for c in CLIENTS:
                stats, _ = run(bodies, c)
                rec = {"label": label, "variant": vname, "kind": kind, "pass": "measured", **stats,
                       "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
                out.write(json.dumps(rec) + "\n"); out.flush()
                log(label, vname, kind, f"{c} clients", f"{stats['qps']} q/s, p50 {stats['p50_s']} s, "
                    f"p99 {stats['p99_s']} s, disk {stats['disk_read_mb']} MB")


def load(secs, vname, qs):
    bodies = [k2(q["vectors"], VARIANTS[vname]) for q in qs]
    stop = time.time() + secs
    n = 0
    while time.time() < stop:
        stats, _ = run(bodies, 8)
        n += stats["n"]
    log(f"load {vname}: {n} queries in {secs} s")


if __name__ == "__main__":
    qs = json.load(open(QUERIES))
    if sys.argv[1] == "reference":
        reference(qs)
    elif len(sys.argv) == 5 and sys.argv[2] == "--load":
        load(int(sys.argv[3]), sys.argv[4], qs)
    else:
        measure(sys.argv[1], qs)
