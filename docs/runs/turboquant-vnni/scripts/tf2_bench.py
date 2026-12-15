#!/usr/bin/env python3
"""TF2: today's single query against the split query, with 1 and with 18
data segments. Only reads: the script sends queries and changes nothing.

  tf2_bench.py OUT DISKS quality           1 client, warm: all 4 paths; quality
  tf2_bench.py OUT DISKS warm LABEL        S18 and Xp18 at 1 and 8 clients, 3 passes;
                                           S1 and Xp1 at 1 client, 1 pass (same-day reference)
  tf2_bench.py OUT DISKS cold LABEL PATH   one pass of PATH at 1 client; the caller
                                           empties the caches first

OUT: the results folder (tf2_results.jsonl, tf2_raw.jsonl).
DISKS: as tf_bench.py, wd=sdg1,sdh1+nv=nvme1n1p1.

Paths (the 50 queries of recall/query_vectors.json; the bodies of TF):
  S1    single query (K2 body, rs2 prefetch, binary rerank) to tq50k (qdrant-tq, wdtest, 1 data segment)
  S18   the same to tq50k_s18 (18 data segments)
  Xp1   split: prefetch batch to tq50k_pooled (qdrant-pf, XFS, 1 segment),
        rerank (K3 body, has_id of the union) on tq50k
  Xp18  split: prefetch to tq50k_pooled_s18 (18 segments), rerank on tq50k_s18
Per query: total, prefetch and rerank time, and Qdrant's own `time` of
each request. Per pass: reads (count and MB) per disk group.
Quality: top-1 equal and mean top-10 overlap against S1 and against R
(t3_reference.json: exact prefetches, f32 rerank); candidates of Xp18
against Xp1.
"""
import json
import os
import statistics as st
import sys
import threading
import time
import urllib.request

from t3_bench import QUERIES, REF, k1, k2
from t4_bench import k3

TQ = "http://127.0.0.1:6343"
PF = "http://127.0.0.1:6353"
RS2 = {"hnsw_ef": 128, "quantization": {"rescore": True, "oversampling": 2.0}}
NORS = {"quantization": {"rescore": False}}
PASSES = 3
COLL = {"S1": "tq50k", "S18": "tq50k_s18"}
SPLIT = {"Xp1": ("tq50k_pooled", "tq50k"), "Xp18": ("tq50k_pooled_s18", "tq50k_s18")}


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def post(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=620) as r:
        d = json.load(r)
        return d["result"], d.get("time", 0.0)


def single(coll, v):
    t = time.perf_counter()
    res, srv = post(f"{TQ}/collections/{coll}/points/query?timeout=600", k2(v, RS2))
    return [p["id"] for p in res["points"]], {"total": time.perf_counter() - t, "srv": srv}


def split(pf_coll, tq_coll, v):
    t = time.perf_counter()
    res, srv1 = post(f"{PF}/collections/{pf_coll}/points/query/batch?timeout=600",
                     {"searches": [k1(v, "pooled_rows", RS2), k1(v, "pooled_cols", RS2)]})
    t1 = time.perf_counter()
    cand = list(dict.fromkeys(p["id"] for r in res for p in r["points"]))
    res2, srv2 = post(f"{TQ}/collections/{tq_coll}/points/query?timeout=600", k3(v, cand, NORS))
    t2 = time.perf_counter()
    return [p["id"] for p in res2["points"]], {"total": t2 - t, "prefetch": t1 - t, "rerank": t2 - t1,
                                                "srv_pf": srv1, "srv_rr": srv2, "cand": cand}


def fn(path):
    if path in COLL:
        return lambda v: single(COLL[path], v)
    return lambda v: split(*SPLIT[path], v)


def io_now(disks):
    rd = {}
    for line in open("/proc/diskstats"):
        f = line.split()
        rd[f[2]] = (int(f[3]), int(f[5]) * 512)
    return {g: (sum(rd.get(d, (0, 0))[0] for d in ds), sum(rd.get(d, (0, 0))[1] for d in ds))
            for g, ds in disks.items()}


def run(path, qs, clients, disks):
    f = fn(path)
    res, lock, nxt = [None] * len(qs), threading.Lock(), [0]

    def worker():
        while True:
            with lock:
                i = nxt[0]
                nxt[0] += 1
            if i >= len(qs):
                return
            res[i] = f(qs[i]["vectors"])

    io0 = io_now(disks)
    t0 = time.perf_counter()
    th = [threading.Thread(target=worker) for _ in range(clients)]
    [t.start() for t in th]
    [t.join() for t in th]
    el = time.perf_counter() - t0
    io1 = io_now(disks)
    n = len(qs)
    stats = {"path": path, "clients": clients, "n": n, "qps": round(n / el, 2)}
    for k in ("total", "prefetch", "rerank", "srv", "srv_pf", "srv_rr"):
        xs = sorted(r[1][k] for r in res if k in r[1])
        if xs:
            stats[f"{k}_mean_s"] = round(st.mean(xs), 4)
            stats[f"{k}_p50_s"] = round(st.median(xs), 4)
            stats[f"{k}_p90_s"] = round(xs[min(n - 1, int(0.9 * n))], 4)
    for g in disks:
        stats[f"reads_{g}_per_q"] = round((io1[g][0] - io0[g][0]) / n, 1)
        stats[f"mb_{g}_per_q"] = round((io1[g][1] - io0[g][1]) / 1e6 / n, 2)
    if path in SPLIT:
        stats["cand_mean"] = round(st.mean(len(r[1]["cand"]) for r in res), 1)
    return stats, res


def write(out, rec, res=None):
    open(os.path.join(out, "tf2_results.jsonl"), "a").write(json.dumps(rec) + "\n")
    if res is not None:
        raw = {**rec, "ids": [r[0] for r in res],
               "lat": [{k: round(v, 4) for k, v in r[1].items() if k != "cand"} for r in res],
               "cand": [r[1].get("cand") for r in res]}
        open(os.path.join(out, "tf2_raw.jsonl"), "a").write(json.dumps(raw) + "\n")


def qual(qs, got, ref):
    t1 = [bool(g) and g[0] == ref[q["query"]][0] for q, g in zip(qs, got)]
    ov = [len(set(g) & set(ref[q["query"]][:10])) / 10 for q, g in zip(qs, got)]
    return round(st.mean(t1), 3), round(st.mean(ov), 3)


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def quality(out, qs, disks):
    R = json.load(open(REF))
    got = {}
    for p in ("S1", "Xp1", "S18", "Xp18"):
        stats, res = run(p, qs, 1, disks)
        got[p] = res
        write(out, {"label": "TF2-quality", **stats, "at": now()}, res)
    S1 = {q["query"]: r[0] for q, r in zip(qs, got["S1"])}
    rec = {"label": "TF2-quality"}
    for p in got:
        ids = [r[0] for r in got[p]]
        rec[f"{p}_top1_vs_S1"], rec[f"{p}_overlap10_vs_S1"] = qual(qs, ids, S1)
        rec[f"{p}_top1_vs_R"], rec[f"{p}_overlap10_vs_R"] = qual(qs, ids, R)
    ov = [len(set(a[1]["cand"]) & set(b[1]["cand"])) / max(1, len(b[1]["cand"]))
          for a, b in zip(got["Xp18"], got["Xp1"])]
    rec["cand_overlap_Xp18_vs_Xp1"] = round(st.mean(ov), 4)
    write(out, rec)
    log("quality", json.dumps(rec))


def warm(out, label, qs, disks):
    plan = [(p, c, PASSES) for p in ("S18", "Xp18") for c in (1, 8)] + [("S1", 1, 1), ("Xp1", 1, 1)]
    for p, c, passes in plan:
        for i in range(passes):
            stats, res = run(p, qs, c, disks)
            write(out, {"label": label, "pass": i + 1, **stats, "at": now()}, res)
            log(label, json.dumps(stats))


def cold(out, label, path, qs, disks):
    stats, res = run(path, qs, 1, disks)
    write(out, {"label": label, "pass": "cold", **stats, "at": now()}, res)
    log(label, path, "cold", json.dumps(stats))


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 3:
        raise SystemExit(__doc__)
    out = a[0]
    disks = {g.split("=")[0]: g.split("=")[1].split(",") for g in a[1].split("+")}
    qs = json.load(open(QUERIES))
    if a[2] == "quality":
        quality(out, qs, disks)
    elif a[2] == "warm" and len(a) == 4:
        warm(out, a[3], qs, disks)
    elif a[2] == "cold" and len(a) == 5 and a[4] in (*COLL, *SPLIT):
        cold(out, a[3], a[4], qs, disks)
    else:
        raise SystemExit(__doc__)
