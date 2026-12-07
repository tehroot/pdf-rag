#!/usr/bin/env python3
"""TP2 summary: one line per pass, then the mean of the 2 rounds per
variant. Reads only the files of tp2_run.sh.

  tp2_summary.py DIR [REF_QUERIES_JSONL]

Per pass (50 queries):
  total     mean / p50 / p90 of t2 - t0 (client, the two stages), ms
  pf        mean of t1 - t0s (prefetch request on qdrant-pf), ms
  srv       mean of Qdrant's own `time` of the prefetch, ms
  reads     NVMe reads completed per query (diskstats, after merges)
  KiB/q     NVMe KiB read per query; KiB/rd = per read
  majflt    major faults of qdrant-pf per query (perf stat)
  cpu       task-clock of qdrant-pf per query, ms
  pc MiB    page cache of the f32 vector files after the pass - before
  set/top1  queries with a top-10 set / a top-1 id different from REF
            (or from the first pass). Run-to-run noise in TP itself:
            set 3-4, top-1 2 of 50 (ties in the scores)
"""
import collections
import json
import re
import statistics as st
import sys


def disk(path, dev):
    for line in open(path):
        p = line.split()
        if p[2] == dev:
            return int(p[3]), int(p[5])
    raise SystemExit(f"{dev} not in {path}")


def stat(path, ev):
    for line in open(path):
        p = line.split()
        if len(p) >= 2 and p[1] == ev:
            return float(p[0].replace(",", ""))
    return float("nan")


def main():
    d = sys.argv[1]
    log = open(f"{d}/tp2.log").read()
    nv = re.findall(r"nvme dev: (\S+)", log)[-1]
    labels = list(dict.fromkeys(re.findall(r"^## pass (\S+) ", log, re.M)))
    ref = None
    if len(sys.argv) > 2:
        ref = {q["i"]: q["top10"] for q in map(json.loads, open(sys.argv[2]))}
    hdr = (f"{'pass':18} {'n':>3} {'total':>7} {'p50':>7} {'p90':>7} {'pf':>7} {'srv':>7} "
           f"{'reads':>7} {'KiB/q':>8} {'KiB/rd':>7} {'majflt':>7} {'cpu':>7} {'pc MiB':>7} {'set':>4} {'top1':>4}")
    print(hdr)
    agg = collections.defaultdict(list)
    for L in labels:
        try:
            qs = [json.loads(x) for x in open(f"{d}/{L}.queries.jsonl")]
            r0, s0 = disk(f"{d}/{L}.before.diskstats", nv)
            r1, s1 = disk(f"{d}/{L}.after.diskstats", nv)
            f0 = int(open(f"{d}/{L}.before.fincore").read() or 0)
            f1 = int(open(f"{d}/{L}.after.fincore").read() or 0)
        except (OSError, ValueError) as e:
            print(f"{L:18} incomplete: {e}")
            continue
        n = len(qs)
        tot = sorted((q["t2"] - q["t0"]) / 1e6 for q in qs)
        pf = st.mean((q["t1"] - q["t0s"]) / 1e6 for q in qs)
        srv = st.mean(q["srv_pf"] * 1e3 for q in qs)
        if ref is None:
            ref = {q["i"]: q["top10"] for q in qs}
        diff = sum(1 for q in qs if set(q["top10"]) != set(ref.get(q["i"], [])))
        d1 = sum(1 for q in qs if q["top10"][:1] != ref.get(q["i"], [None])[:1])
        reads, kib = (r1 - r0) / n, (s1 - s0) / 2 / n
        maj = stat(f"{d}/{L}.stat-pf", "major-faults") / n
        cpu = stat(f"{d}/{L}.stat-pf", "msec") / n
        row = dict(total=st.mean(tot), p50=tot[n // 2], p90=tot[int(0.9 * n)], pf=pf, srv=srv,
                   reads=reads, kib=kib, kibrd=kib / reads if reads else 0.0, maj=maj, cpu=cpu,
                   pc=(f1 - f0) / 2**20, diff=diff, d1=d1)
        agg[L.rsplit("-", 1)[0] + "-" + L.rsplit("-", 1)[1][0]].append(row)
        print(f"{L:18} {n:3d} {row['total']:7.1f} {row['p50']:7.1f} {row['p90']:7.1f} {pf:7.1f} {srv:7.1f} "
              f"{reads:7.0f} {kib:8.0f} {row['kibrd']:7.1f} {maj:7.0f} {cpu:7.1f} {row['pc']:7.0f} {diff:4d} {d1:4d}")
    print("\nmean of the rounds (c = cold, w = warm):")
    print(hdr.replace("pass              ", "variant           "))
    for k, rows in agg.items():
        m = {f: st.mean(r[f] for r in rows) for f in rows[0]}
        print(f"{k:18} {len(rows):3d} {m['total']:7.1f} {m['p50']:7.1f} {m['p90']:7.1f} {m['pf']:7.1f} "
              f"{m['srv']:7.1f} {m['reads']:7.0f} {m['kib']:8.0f} {m['kibrd']:7.1f} {m['maj']:7.0f} "
              f"{m['cpu']:7.1f} {m['pc']:7.0f} {sum(r['diff'] for r in rows):4d} {sum(r['d1'] for r in rows):4d}")


if __name__ == "__main__":
    main()
