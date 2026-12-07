#!/usr/bin/env python3
"""TF: today's single-collection query against the split query (pooled
vectors on qdrant-pf, NVMe). Only reads: the script sends queries and
changes nothing.

  tf_bench.py DISKS quality          1 client, warm: ids of S, Xt, Xp; quality
  tf_bench.py DISKS warm LABEL       S and Xp at 1 and 8 clients, 3 passes each
  tf_bench.py DISKS cold LABEL MODE  one pass of MODE (S or Xp) at 1 client;
                                     the caller empties the caches first

DISKS: the partitions to count reads on, as wd=sdg1,sdh1+nv=nvme1n1p1
(the caller reads them from `zpool status -LP`).

Query paths (the 50 queries of recall/query_vectors.json):
  S   single (today): the K2 body of t3_bench.py to tq50k on qdrant-tq:
      prefetch pooled_rows 100 + pooled_cols 100 (hnsw_ef 128, rescore
      true, oversampling 2.0 = production rs2), rerank `original`
      (binary, rescore false), limit 10.
  Xp  split, prefetch on NVMe:
      1. one batch request to tq50k_pooled on qdrant-pf: pooled_rows 100
         and pooled_cols 100 with the same params (rs2);
      2. the union of the ids; the K3 body of t4_bench.py to tq50k on
         qdrant-tq: `original`, filter has_id(union), rescore false,
         limit 10.
      The time of step 1 (prefetch) and step 2 (rerank) is recorded.
  Xt  split, prefetch on tq50k (qdrant-tq): the same two steps. Only in
      `quality`: Xt = S shows that the split method gives the service
      answer; Xp = Xt shows that the copy on qdrant-pf gives the same
      candidates.
Quality: top-1 equal and mean overlap of the top 10; against S and
against R (t3_reference.json: exact prefetches, f32 rerank). Candidates:
overlap of the Xp and Xt prefetch ids.
"""
import json
import os
import statistics as st
import sys
import threading
import time
import urllib.request

from t2_common import DST_C, DST_REST, HOME, log
from t3_bench import QUERIES, REF, k1, k2
from t4_bench import k3

PF_REST = "http://127.0.0.1:6353"
PF_C = "tq50k_pooled"
RS2 = {"hnsw_ef": 128, "quantization": {"rescore": True, "oversampling": 2.0}}
NORS = {"quantization": {"rescore": False}}
RES = os.path.join(HOME, "tf_results.jsonl")
RAW = os.path.join(HOME, "tf_raw.jsonl")
PASSES = 3


def post(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=620) as r:
        return json.load(r)["result"]


def single(v):
    t = time.perf_counter()
    ids = [p["id"] for p in post(f"{DST_REST}/collections/{DST_C}/points/query?timeout=600", k2(v, RS2))["points"]]
    return ids, {"total": time.perf_counter() - t}


def split(v, base, coll):
    t = time.perf_counter()
    res = post(f"{base}/collections/{coll}/points/query/batch?timeout=600",
               {"searches": [k1(v, "pooled_rows", RS2), k1(v, "pooled_cols", RS2)]})
    t1 = time.perf_counter()
    cand = list(dict.fromkeys(p["id"] for r in res for p in r["points"]))
    ids = [p["id"] for p in post(f"{DST_REST}/collections/{DST_C}/points/query?timeout=600",
                                 k3(v, cand, NORS))["points"]]
    t2 = time.perf_counter()
    return ids, {"total": t2 - t, "prefetch": t1 - t, "rerank": t2 - t1, "cand": cand}


PATHS = {"S": single, "Xp": lambda v: split(v, PF_REST, PF_C), "Xt": lambda v: split(v, DST_REST, DST_C)}


def io_now(disks):
    rd = {}
    for line in open("/proc/diskstats"):
        f = line.split()
        rd[f[2]] = int(f[5]) * 512
    out = {g: sum(rd.get(d, 0) for d in ds) for g, ds in disks.items()}
    arc = {}
    for line in open("/proc/spl/kstat/zfs/arcstats").readlines()[2:]:
        k, _, v = line.split()
        if k in ("hits", "misses"):
            arc[k] = int(v)
    return out, arc


def run(path, qs, clients, disks):
    fn = PATHS[path]
    res, lock, nxt = [None] * len(qs), threading.Lock(), [0]

    def worker():
        while True:
            with lock:
                i = nxt[0]
                nxt[0] += 1
            if i >= len(qs):
                return
            res[i] = fn(qs[i]["vectors"])

    io0, arc0 = io_now(disks)
    t0 = time.perf_counter()
    th = [threading.Thread(target=worker) for _ in range(clients)]
    [t.start() for t in th]
    [t.join() for t in th]
    el = time.perf_counter() - t0
    io1, arc1 = io_now(disks)
    stats = {"path": path, "clients": clients, "n": len(qs), "qps": round(len(qs) / el, 2)}
    for k in ("total", "prefetch", "rerank"):
        xs = sorted(r[1][k] for r in res if k in r[1])
        if xs:
            stats[f"{k}_p50_s"] = round(st.median(xs), 4)
            stats[f"{k}_p90_s"] = round(xs[min(len(xs) - 1, int(0.9 * len(xs)))], 4)
            stats[f"{k}_max_s"] = round(xs[-1], 4)
    for g in disks:
        stats[f"read_{g}_mb"] = round((io1[g] - io0[g]) / 1e6, 1)
    stats["arc_hits"], stats["arc_misses"] = arc1["hits"] - arc0["hits"], arc1["misses"] - arc0["misses"]
    return stats, res


def write(rec, res=None):
    open(RES, "a").write(json.dumps(rec) + "\n")
    if res is not None:
        raw = {**rec, "ids": [r[0] for r in res], "lat": [{k: round(v, 4) for k, v in r[1].items() if k != "cand"}
                                                          for r in res]}
        open(RAW, "a").write(json.dumps(raw) + "\n")


def qual(qs, got, ref):
    t1 = [bool(g) and g[0] == ref[q["query"]][0] for q, g in zip(qs, got)]
    ov = [len(set(g) & set(ref[q["query"]][:10])) / 10 for q, g in zip(qs, got)]
    return round(st.mean(t1), 3), round(st.mean(ov), 3)


def quality(qs, disks):
    R = json.load(open(REF))
    out = {}
    for p in ("S", "Xt", "Xp"):
        stats, res = run(p, qs, 1, disks)
        out[p] = res
        write({"label": "TF-quality", **stats, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}, res)
    S = {q["query"]: r[0] for q, r in zip(qs, out["S"])}
    rec = {"label": "TF-quality"}
    for p in ("S", "Xt", "Xp"):
        got = [r[0] for r in out[p]]
        rec[f"{p}_top1_vs_S"], rec[f"{p}_overlap10_vs_S"] = qual(qs, got, S)
        rec[f"{p}_top1_vs_R"], rec[f"{p}_overlap10_vs_R"] = qual(qs, got, R)
    ov = [len(set(a[1]["cand"]) & set(b[1]["cand"])) / max(1, len(b[1]["cand"])) for a, b in zip(out["Xp"], out["Xt"])]
    rec["cand_overlap_Xp_vs_Xt"] = round(st.mean(ov), 4)
    rec["cand_size_Xp"] = round(st.mean(len(r[1]["cand"]) for r in out["Xp"]), 1)
    rec["cand_size_Xt"] = round(st.mean(len(r[1]["cand"]) for r in out["Xt"]), 1)
    write(rec)
    log("quality", json.dumps(rec))


def warm(label, qs, disks):
    for p in ("S", "Xp"):
        for c in (1, 8):
            for i in range(PASSES):
                stats, res = run(p, qs, c, disks)
                write({"label": label, "pass": i + 1, **stats, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}, res)
                log(label, json.dumps(stats))


def cold(label, path, qs, disks):
    stats, res = run(path, qs, 1, disks)
    write({"label": label, "pass": "cold", **stats, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}, res)
    per = {g: round(stats[f"read_{g}_mb"] / len(qs), 1) for g in disks}
    log(label, path, "cold", json.dumps(stats), "MB per query:", json.dumps(per))


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 2:
        raise SystemExit(__doc__)
    disks = {g.split("=")[0]: g.split("=")[1].split(",") for g in a[0].split("+")}
    qs = json.load(open(QUERIES))
    if a[1] == "quality":
        quality(qs, disks)
    elif a[1] == "warm" and len(a) == 3:
        warm(a[2], qs, disks)
    elif a[1] == "cold" and len(a) == 4 and a[3] in ("S", "Xp"):
        cold(a[2], a[3], qs, disks)
    else:
        raise SystemExit(__doc__)
