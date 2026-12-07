#!/usr/bin/env python3
"""T4: measure the current `original` quantization of tq50k (qdrant-tq).

  t4_bench.py g2                 once: the candidate sets C and the rerank
                                 truth G2 (f32 rank of C)
  t4_bench.py LABEL [VARIANTS]   all measurements for the current config;
                                 VARIANTS is a comma list (default "nors")
  t4_bench.py LABEL --cold V     one pass of K3 at 1 client, for the cold
                                 run (the caller empties the caches first)
  t4_bench.py LABEL --load S V   S seconds of 8-client K3 load, variant V,
                                 no records (for perf)

Only reads: the script sends queries to qdrant-tq and changes nothing.

The pooled prefetch stays at P0 (int8) for all of T4.

Candidate set C (one per query): the union of the P0 `rs2` prefetch
results from T3 (K1 `pooled_rows` 100 + K1c `pooled_cols` 100, in
t3_raw.jsonl). These are the pages that the production rerank gets.
Every config ranks the same C, so a difference is the rerank alone.

Query kinds:
  K3  the rerank alone: `original`, filter has_id C, limit 10. With
      `hnsw m = 0` this is a plain scan of C, the same as the rerank
      stage of the service query (qdrant-internals.md 8.x).
  K2  the service shape as in T3 (prefetch rs2, rerank), to tie T4 to
      the T3 numbers.

Rerank variants (the `params` of the rerank):
  nors       rescore false (production)
  rsN        rescore true, oversampling N: the binary top 10 x N of C
             is scored again with the f32 `original` (from disk or
             cache). Only for O0 (the O0r rows of the plan).

G2: `original`, filter has_id C, limit |C|, exact, quantization ignore:
the f32 MaxSim rank of C. A check: rs20 rescores all 200 and must equal
G2 (up to ties).

Quality against G2: top-1, top-5 overlap, top-10 overlap. Also ties:
the number of score ties in the top 10 (the 1-bit score is an integer
step; an 8-bit or 4-bit query gives finer scores, F15). K2 against R
(t3_reference.json) and against P0 rs2 (t3_raw.jsonl).
"""
import json
import os
import statistics as st
import sys
import threading
import time
import urllib.request

from t2_common import DST_C, DST_REST, HOME, log
from t3_bench import QUERIES, REF, RAW, DISKS, io_now, k2, k2_quality

C_FILE = os.path.join(HOME, "t4_candidates.json")
G2_FILE = os.path.join(HOME, "t4_g2.json")
RES = os.path.join(HOME, "t4_results.jsonl")
RAW4 = os.path.join(HOME, "t4_raw.jsonl")
URL = f"{DST_REST}/collections/{DST_C}/points/query?timeout=600"
CLIENTS = (1, 8, 16)
PASSES = 3
PREFETCH = {"hnsw_ef": 128, "quantization": {"rescore": True, "oversampling": 2.0}}   # P0 rs2


def variant(name):
    if name == "nors":
        return {"quantization": {"rescore": False}}
    if name.startswith("rs"):
        return {"quantization": {"rescore": True, "oversampling": float(name[2:])}}
    raise SystemExit(f"unknown variant {name}")


def k3(v, cand, params, limit=10):
    return {"query": v, "using": "original", "filter": {"must": [{"has_id": cand}]},
            "limit": limit, "with_payload": False, "params": params}


def post(body):
    req = urllib.request.Request(URL, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=620) as r:
        return [(p["id"], p["score"]) for p in json.load(r)["result"]["points"]]


def run(bodies, clients):
    """The same as t3_bench.run, but keeps the scores."""
    lat, res, lock, nxt = [None] * len(bodies), [None] * len(bodies), threading.Lock(), [0]

    def worker():
        while True:
            with lock:
                i = nxt[0]
                nxt[0] += 1
            if i >= len(bodies):
                return
            t = time.perf_counter()
            res[i] = post(bodies[i])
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
    return stats, res


def candidates(qs):
    rows = cols = None
    for line in open(RAW):
        r = json.loads(line)
        if r["label"] == "P0" and r["variant"] == "rs2":
            if r["kind"] == "K1":
                rows = r["ids"]
            elif r["kind"] == "K1c":
                cols = r["ids"]
    if rows is None or cols is None:
        raise SystemExit("P0 rs2 K1/K1c not in t3_raw.jsonl")
    return {q["query"]: sorted(set(a) | set(b)) for q, a, b in zip(qs, rows, cols)}


def g2(qs):
    if os.path.exists(G2_FILE):
        log("g2 exists, skipped")
        return
    cand = candidates(qs)
    json.dump(cand, open(C_FILE, "w"))
    sizes = [len(cand[q["query"]]) for q in qs]
    log("candidate sets: min", min(sizes), "mean", round(st.mean(sizes), 1), "max", max(sizes))
    exact = {"exact": True, "quantization": {"ignore": True}}
    bodies = [k3(q["vectors"], cand[q["query"]], exact, limit=len(cand[q["query"]])) for q in qs]
    stats, res = run(bodies, 1)
    json.dump({q["query"]: r for q, r in zip(qs, res)}, open(G2_FILE, "w"))
    log("G2 (f32 rank of C)", json.dumps(stats))
    bad = [q["query"] for q, r in zip(qs, res) if len(r) != len(cand[q["query"]])]
    if bad:
        raise SystemExit(f"G2: {len(bad)} queries returned fewer points than |C|")


def quality(qs, res, g2d):
    t1, o5, o10, ties = [], [], [], []
    for q, got in zip(qs, res):
        truth = [i for i, _ in g2d[q["query"]]]
        ids = [i for i, _ in got]
        t1.append(bool(ids) and ids[0] == truth[0])
        o5.append(len(set(ids[:5]) & set(truth[:5])) / 5)
        o10.append(len(set(ids[:10]) & set(truth[:10])) / 10)
        sc = [s for _, s in got]
        ties.append(sum(1 for a, b in zip(sc, sc[1:]) if a == b))
    return {"top1_vs_G2": round(st.mean(t1), 3), "overlap5_vs_G2": round(st.mean(o5), 3),
            "overlap10_vs_G2": round(st.mean(o10), 3), "ties_in_top10_mean": round(st.mean(ties), 2)}


def p0_k2():
    for line in open(RAW):
        r = json.loads(line)
        if r["label"] == "P0" and r["variant"] == "rs2" and r["kind"] == "K2":
            return r["ids"]
    return None


def write(rec, raw=None):
    open(RES, "a").write(json.dumps(rec) + "\n")
    if raw is not None:
        open(RAW4, "a").write(json.dumps(raw) + "\n")


def measure(label, vnames, qs):
    cand, g2d, ref, p0 = json.load(open(C_FILE)), json.load(open(G2_FILE)), json.load(open(REF)), p0_k2()
    for vname in vnames:
        params = variant(vname)
        # 1. warm pass: K3 quality (twice: the first pass loads the codes)
        bodies = [k3(q["vectors"], cand[q["query"]], params) for q in qs]
        run(bodies, 1)
        stats, res = run(bodies, 1)
        qual = quality(qs, res, g2d)
        write({"label": label, "variant": vname, "kind": "K3", "pass": "warm", **stats, **qual,
               "at": time.strftime("%Y-%m-%dT%H:%M:%S")},
              {"label": label, "variant": vname, "kind": "K3", "res": res})
        log(label, vname, "K3 warm", json.dumps(qual), f"p50 {stats['p50_s']} s, disk {stats['disk_read_mb']} MB")
        # 2. K3 measured passes
        for c in CLIENTS:
            stats, _ = run(bodies * PASSES, c)
            write({"label": label, "variant": vname, "kind": "K3", "pass": "measured", **stats,
                   "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
            log(label, vname, "K3", f"{c} clients", f"{stats['qps']} q/s, p50 {stats['p50_s']} s, "
                f"p99 {stats['p99_s']} s, disk {stats['disk_read_mb']} MB")
    # 3. K2 (the service shape) with the production rerank only
    bodies = [k2(q["vectors"], PREFETCH) for q in qs]
    stats, res = run(bodies, 1)
    ids = [[i for i, _ in r] for r in res]
    qual = k2_quality(qs, ids, ref, "R")
    if p0 is not None:
        qual.update(k2_quality(qs, ids, {q["query"]: i for q, i in zip(qs, p0)}, "P0rs2"))
    write({"label": label, "variant": "nors", "kind": "K2", "pass": "warm", **stats, **qual,
           "at": time.strftime("%Y-%m-%dT%H:%M:%S")},
          {"label": label, "variant": "nors", "kind": "K2", "res": res})
    log(label, "K2 warm", json.dumps(qual), f"p50 {stats['p50_s']} s")
    for c in CLIENTS:
        stats, _ = run(bodies * PASSES, c)
        write({"label": label, "variant": "nors", "kind": "K2", "pass": "measured", **stats,
               "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        log(label, "K2", f"{c} clients", f"{stats['qps']} q/s, p50 {stats['p50_s']} s, "
            f"p99 {stats['p99_s']} s, disk {stats['disk_read_mb']} MB")


def cold(label, vname, qs):
    cand, g2d = json.load(open(C_FILE)), json.load(open(G2_FILE))
    bodies = [k3(q["vectors"], cand[q["query"]], variant(vname)) for q in qs]
    stats, res = run(bodies, 1)
    qual = quality(qs, res, g2d)
    write({"label": label, "variant": vname, "kind": "K3", "pass": "cold", **stats, **qual,
           "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    log(label, vname, "K3 cold", json.dumps(qual), f"p50 {stats['p50_s']} s, p90 {stats['p90_s']} s, "
        f"disk {stats['disk_read_mb']} MB ({stats['disk_read_mb'] / stats['n']:.1f} MB per query)")


def load(secs, vname, qs):
    cand = json.load(open(C_FILE))
    bodies = [k3(q["vectors"], cand[q["query"]], variant(vname)) for q in qs]
    stop, n = time.time() + secs, 0
    while time.time() < stop:
        stats, _ = run(bodies, 8)
        n += stats["n"]
    log(f"load K3 {vname}: {n} queries in {secs} s")


if __name__ == "__main__":
    qs = json.load(open(QUERIES))
    a = sys.argv[1:]
    if a == ["g2"]:
        g2(qs)
    elif len(a) == 3 and a[1] == "--cold":
        cold(a[0], a[2], qs)
    elif len(a) == 4 and a[1] == "--load":
        load(int(a[2]), a[3], qs)
    elif len(a) in (1, 2):
        measure(a[0], (a[1] if len(a) == 2 else "nors").split(","), qs)
    else:
        raise SystemExit(__doc__)
