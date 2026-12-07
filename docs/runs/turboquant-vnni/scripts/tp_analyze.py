#!/usr/bin/env python3
"""TP analysis: divide the time of each query into parts. Reads only the
text exports of tp_run.sh / tp_export.sh.

  tp_analyze.py DIR LABEL         LABEL = cold-full | warm-full

Inputs in DIR: tp.log (the Qdrant pids of the pass), LABEL.queries.jsonl (or LABEL-before.),
LABEL.trace.txt.gz (sched + block, no stacks), LABEL.cpu.txt.gz (CPU samples).

1. Stage windows from the query timestamps (CLOCK_MONOTONIC, the perf clock):
   prefetch = [t0s, t1] on qdrant-pf, rerank = [t1s, t2] on qdrant-tq.
2. Thread states of each Qdrant process from sched_switch / sched_wakeup:
   on-CPU, off-CPU in D (uninterruptible: the ZFS read wait), off-CPU in S,
   run queue (woken or preempted, not yet on a CPU).
   Each window is cut into parts with this order: if any thread of the
   process is on a CPU -> "cpu"; else if any thread is in D -> "read wait";
   else if any thread is runnable -> "run queue"; else -> "idle in Qdrant"
   (no thread works: HTTP transfer, request parse, hand-off between threads).
   The client part = client stage time - Qdrant `time`.
3. Read wait: the parts where the NVMe has >= 1 read in flight = "drive";
   the rest = "ZFS and kernel" (issue path, completion path, wake-up).
   Per D wait with reads in it: issue path (D start -> first issue), drive
   (union of in-flight), completion path (last completion -> wake-up),
   wake-up delay (wake-up -> on CPU).
4. Block reads in the windows: count, size, drive latency, queue depth.
5. CPU samples (499 Hz, about 2.0 ms each) of each process in its windows,
   by function group; and of the ZFS kernel threads in the prefetch windows.
"""
import bisect
import collections
import gzip
import os
import json
import re
import statistics as st
import sys

HDR = re.compile(r"^\s*(.+?)\s+(\d+)/(\d+)\s+(?:\[(\d+)\]\s+)?(\d+)\.(\d+):\s+(\S+):\s*(.*)$")
SW = re.compile(r"prev_pid=(\d+) .*?prev_state=(\S+) ==> next_comm=.* next_pid=(\d+) ")
WK = re.compile(r" pid=(\d+) prio=")
ISS = re.compile(r"^(\d+),(\d+) (\S+) (\d+) \(.*?\) (\d+) \+ (\d+)")
CMP = re.compile(r"^(\d+),(\d+) (\S+) \(.*?\) (\d+) \+ (\d+)")
CPUHDR = re.compile(r"^\s*(.+?)\s+(\d+)/(\d+)\s+\[(\d+)\]\s+(\d+)\.(\d+):\s*$")
SAMPLE_NS = 1e9 / 499


def ns(sec, frac):
    return int(sec) * 1_000_000_000 + int(frac.ljust(9, "0")[:9])


def pids(d, label):
    for line in open(f"{d}/tp.log"):
        m = re.search(rf"## pass {label} .*qdrant-pf pid (\d+), qdrant-tq pid (\d+)", line)
        if m:
            return int(m.group(1)), int(m.group(2))
    raise SystemExit(f"no pids for {label} in tp.log")


def nvme_dev(d):
    for line in open(f"{d}/tp.log"):
        if line.startswith("disks:"):
            m = re.search(r"dev == (\d+)", line)   # the first disk is nvme1n1
            v = int(m.group(1))
            return f"{v >> 20},{v & 0xFFFFF}"
    raise SystemExit("no block filter in tp.log")


TID2COMM = {}


def load_trace(path):
    ev, tid2pid = [], {}
    with gzip.open(path, "rt", errors="replace") as f:
        for line in f:
            m = HDR.match(line)
            if not m:
                continue
            comm, pid, tid, cpu, s, fr, name, rest = m.groups()
            tid2pid[int(tid)] = int(pid)
            TID2COMM[int(tid)] = comm
            ev.append((ns(s, fr), name, rest, int(tid)))
    ev.sort(key=lambda e: e[0])
    return ev, tid2pid


def thread_intervals(ev, tid2pid, procs):
    """Per tracked thread: list of (start, end, kind), kind in cpu, D, S, runq.
    Tracked: the threads of `procs` and the ZFS read completion threads (z_rd_int)."""
    track = {t for t, p in tid2pid.items() if p in procs}
    track |= {t for t, c in TID2COMM.items() if c.startswith("z_rd_int")}
    iv = collections.defaultdict(list)
    on = {}                     # tid -> on-CPU start
    off = {}                    # tid -> (off start, state)
    wake = {}                   # tid -> wake-up time while off
    dwaits = collections.defaultdict(list)   # tid -> (d_start, wake, on_cpu)
    for t, name, rest, cur in ev:
        if name == "sched:sched_wakeup" or name == "sched:sched_wakeup_new":
            m = WK.search(rest)
            if m and int(m.group(1)) in track:
                w = int(m.group(1))
                if w in off and w not in wake:
                    wake[w] = t
        elif name == "sched:sched_switch":
            m = SW.search(rest)
            if not m:
                continue
            p, state, n = int(m.group(1)), m.group(2), int(m.group(3))
            if p in track:
                if p in on:
                    iv[p].append((on.pop(p), t, "cpu"))
                st_ = "R" if state.startswith("R") else ("D" if "D" in state else "S")
                off[p] = (t, st_)
                if st_ == "R":
                    wake[p] = t       # preempted: runnable at once
                else:
                    wake.pop(p, None)
            if n in track:
                if n in off:
                    s0, st_ = off.pop(n)
                    w = wake.pop(n, t)
                    w = max(s0, min(w, t))
                    if st_ != "R" and w > s0:
                        iv[n].append((s0, w, st_))
                    if t > w:
                        iv[n].append((w, t, "runq"))
                    if st_ == "D":
                        dwaits[n].append((s0, w, t))
                on[n] = t
    return iv, dwaits


def thread_cpu(lists, wins):
    """Exact on-CPU thread time (sum over threads) of `lists` inside the windows."""
    tot = 0
    for a, b in wins:
        for lst in lists:
            for s_, e_, k_ in lst:
                if k_ == "cpu" and e_ > a and s_ < b:
                    tot += min(e_, b) - max(s_, a)
    return tot


def merge(iv):
    iv = sorted(iv)
    out = []
    for a, b in iv:
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def overlap(union, a, b):
    """Length of [a, b] covered by the sorted disjoint list `union`."""
    tot = 0
    i = bisect.bisect_left(union, [a, a]) - 1
    i = max(i, 0)
    while i < len(union) and union[i][0] < b:
        lo, hi = max(union[i][0], a), min(union[i][1], b)
        if hi > lo:
            tot += hi - lo
        i += 1
    return tot


PRIO = {"cpu": 0, "D": 1, "runq": 2, "S": 3}


def partition(ivs, a, b):
    """Cut [a, b] by the highest-priority state of any thread. Returns ns per part
    and the D segments (for the drive split)."""
    pts = {a, b}
    act = []
    for lst in ivs:
        for s, e, k in lst:
            if e > a and s < b:
                act.append((max(s, a), min(e, b), k))
                pts.add(max(s, a))
                pts.add(min(e, b))
    pts = sorted(pts)
    starts = collections.defaultdict(list)
    for s, e, k in act:
        starts[s].append((e, k))
    live = []
    res = collections.Counter()
    dseg = []
    for i in range(len(pts) - 1):
        x, y = pts[i], pts[i + 1]
        live = [(e, k) for e, k in live if e > x] + starts.get(x, [])
        ks = [k for e, k in live if e > x]
        best = min(ks, key=lambda k: PRIO[k]) if ks else "S"
        res[best] += y - x
        if best == "D":
            dseg.append((x, y))
    return res, dseg


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0


def cat(stack, comm):
    leaf = stack[0] if stack else ""
    s = " ".join(stack)
    if comm.startswith("z_rd_int"):
        if "fletcher" in leaf:
            return "ZFS thread: checksum (fletcher_4)"
        if "memcpy" in leaf and "arc_buf_fill" in s:
            return "ZFS thread: copy into ARC buffer"
        if "lz4" in s.lower():
            return "ZFS thread: lz4 decompress"
        return "ZFS thread: other (zio, locks, slab, wake-up)"
    if comm.startswith(("z_rd_iss", "z_null", "z_wr_", "z_fr_", "arc_", "dbuf_", "dp_")):
        return "ZFS kernel threads"
    if leaf.startswith("k:"):
        if "clear_page" in leaf:
            return "kernel: zero new memory pages"
        if any(x in s for x in ("zfs_", "dmu_", "dbuf_", "arc_", "zio_", "zpl_", "abd_", "fletcher", "lz4")):
            return "kernel: ZFS read path (in the thread)"
        if "exc_page_fault" in s or "handle_mm_fault" in s:
            return "kernel: page fault, other"
        if "copy_mc" in leaf or "memcpy" in leaf or "copy_user" in leaf:
            return "kernel: copy"
        return "kernel: other"
    if "impl_score_dot_avx" in leaf or "encoded_vectors_u8" in leaf or "EncodedVectorsU8" in leaf:
        return "int8 scoring (HNSW walk)"
    if "dot_similarity_avx" in leaf or "simple_avx" in leaf:
        return "f32 MaxSim (rescore)"
    if "xor_popcnt" in leaf or "encoded_vectors_binary" in leaf or "EncodedVectorsBin" in leaf:
        return "binary MaxSim (rerank)"
    if "graph_layers" in leaf or "hnsw" in leaf.lower() or "visited" in leaf.lower():
        return "HNSW graph logic"
    if any(x in leaf for x in ("serde", "json", "actix", "http", "h1", "prost", "tonic")):
        return "HTTP and JSON"
    if any(x in leaf for x in ("memcpy", "memmove", "memset")):
        return "memcpy / memset"
    if any(x in leaf.lower() for x in ("malloc", "free", "alloc", "mi_", "je_", "realloc")):
        return "allocator"
    return "other user code"


def load_cpu(path, procs):
    out = []      # (t, pid, comm, category)
    with gzip.open(path, "rt", errors="replace") as f:
        cur = None
        stack = []
        for line in f:
            if not line.strip():
                if cur:
                    out.append((cur[0], cur[1], cur[2], cat(stack, cur[2])))
                cur, stack = None, []
                continue
            m = None if line.startswith("\t") else CPUHDR.match(line)
            if m:
                comm, pid, tid, cpu, s, fr = m.groups()
                cur = (ns(s, fr), int(pid), comm)
                stack = []
                continue
            if cur is not None:
                p = line.strip().split(" ", 1)
                if len(p) == 2:
                    sym = p[1].rsplit(" (", 1)[0]
                    stack.append(("k:" if p[0].startswith("ffffffff") else "") + sym)
        if cur:
            out.append((cur[0], cur[1], cur[2], cat(stack, cur[2])))
    return out


def main():
    d, label = sys.argv[1], sys.argv[2]
    PF, TQ = pids(d, label)
    NV = nvme_dev(d)
    qf = f"{d}/{label}.queries.jsonl"          # TP2 and the fixed tp_run.sh
    if not os.path.exists(qf):
        qf = f"{d}/{label}-before.queries.jsonl"  # TP run of 2026-12-07 (snap() defect)
    qs = [json.loads(l) for l in open(qf)]
    ev, tid2pid = load_trace(f"{d}/{label}.trace.txt.gz")
    iv, dwaits = thread_intervals(ev, tid2pid, {PF, TQ})
    by_proc = collections.defaultdict(list)
    zrd = []
    for tid, lst in iv.items():
        if TID2COMM.get(tid, "").startswith("z_rd_int"):
            zrd.append(lst)
        else:
            by_proc[tid2pid[tid]].append(lst)

    # block reads on the NVMe and on the HDDs
    pend, io = {}, []
    for t, name, rest, cur in ev:
        if name == "block:block_rq_issue":
            m = ISS.match(rest)
            if m and "R" in m.group(3):
                pend[(m.group(1) + "," + m.group(2), m.group(5))] = (t, int(m.group(4)))
        elif name == "block:block_rq_complete":
            m = CMP.match(rest)
            if m:
                k = (m.group(1) + "," + m.group(2), m.group(4))
                if k in pend:
                    t0, by = pend.pop(k)
                    io.append((t0, t, by, k[0]))
    nv_io = sorted(x for x in io if x[3] == NV)
    nv_union = merge([(a, b) for a, b, _, _ in nv_io])
    hdd_io = [x for x in io if x[3] != NV]

    parts = collections.defaultdict(float)
    n = len(qs)
    per_q = []
    drive_in_wait, zfs_in_wait = 0, 0
    win_pf, win_rr = [], []
    for q in qs:
        cl_pf = (q["t1"] - q["t0s"]) / 1e9
        cl_rr = (q["t2"] - q["t1s"]) / 1e9
        parts["client: encode prefetch request"] += (q["t0s"] - q["t0"]) / 1e9
        parts["client: union of ids, encode rerank request"] += (q["t1s"] - q["t1"]) / 1e9
        parts["prefetch: HTTP + JSON outside Qdrant `time`"] += cl_pf - q["srv_pf"]
        parts["rerank: HTTP + JSON outside Qdrant `time`"] += cl_rr - q["srv_rr"]
        a, b = q["t0s"], q["t1"]
        win_pf.append((a, b))
        res, dseg = partition(by_proc[PF], a, b)
        for k, v in res.items():
            parts[f"prefetch window: {k}"] += v / 1e9
        dr = sum(overlap(nv_union, x, y) for x, y in dseg)
        drive_in_wait += dr
        zfs_in_wait += sum(y - x for x, y in dseg) - dr
        a2, b2 = q["t1s"], q["t2"]
        win_rr.append((a2, b2))
        res2, _ = partition(by_proc[TQ], a2, b2)
        for k, v in res2.items():
            parts[f"rerank window: {k}"] += v / 1e9
        per_q.append((q["t2"] - q["t0"]) / 1e9)

    conc = collections.Counter()
    for a, b in win_pf:
        evs = []
        for lst in by_proc[PF]:
            for s_, e_, k_ in lst:
                if k_ == "cpu" and e_ > a and s_ < b:
                    evs += [(max(s_, a), 1), (min(e_, b), -1)]
        evs.sort()
        c, last = 0, a
        for t_, dl in evs:
            conc[c] += t_ - last
            c += dl
            last = t_
        conc[c] += b - last
    print(f"# {label}: {n} queries; qdrant-pf {PF}, qdrant-tq {TQ}; NVMe {NV}")
    tc = sum(conc.values()) or 1
    print("qdrant-pf threads on CPU at the same time, share of prefetch windows: "
          + ", ".join(f"{k}:{v / tc:.1%}" for k, v in sorted(conc.items())))
    print(f"client total: sum {sum(per_q):.3f} s, mean {st.mean(per_q) * 1e3:.1f} ms, p50 {st.median(per_q) * 1e3:.1f} ms")
    print("\n## time parts (mean ms per query; the prefetch and rerank windows include the HTTP parts)")
    for k in sorted(parts):
        print(f"  {k:52s} {parts[k] / n * 1e3:8.2f}")
    print(f"  read wait split: drive busy {drive_in_wait / n / 1e6:.2f} ms, ZFS and kernel {zfs_in_wait / n / 1e6:.2f} ms")

    # per D wait of qdrant-pf threads in the prefetch windows
    starts = [x[0] for x in nv_io]
    rows = []
    zero = 0
    for tid, lst in dwaits.items():
        if tid2pid.get(tid) != PF:
            continue
        for s0, w, on in lst:
            # ZFS issues the read before the thread sleeps: take each read
            # that is in flight at some time in [s0, w]
            i = bisect.bisect_left(starts, s0 - 20_000_000)
            ios = []
            while i < len(nv_io) and nv_io[i][0] < w:
                if nv_io[i][1] > s0:
                    ios.append(nv_io[i])
                i += 1
            if not ios:
                zero += 1
                continue
            u = merge([(a, b) for a, b, _, _ in ios])
            dev = sum(b - a for a, b in u)
            rows.append({"issue": ios[0][0] - s0, "dev": overlap(u, s0, w), "done": max(w - max(b for _, b, _, _ in ios), 0),
                         "wake": on - w, "total": on - s0, "n": len(ios), "bytes": sum(x[2] for x in ios)})
    print(f"\n## D waits of qdrant-pf threads: {len(rows)} with an NVMe read in flight, {zero} without")
    print("  issue = first issue - sleep start (negative: issued before the sleep); dev = drive busy inside the wait;"
          " done = last completion -> wake-up; wake = wake-up -> on CPU")
    if rows:
        for k in ("total", "issue", "dev", "done", "wake"):
            xs = [r[k] / 1e3 for r in rows]
            print(f"  {k:6s} µs: mean {st.mean(xs):7.1f}  p50 {pct(xs, .5):7.1f}  p90 {pct(xs, .9):7.1f}  p99 {pct(xs, .99):7.1f}")
        print(f"  reads per wait: mean {st.mean(r['n'] for r in rows):.2f}; KB per wait: mean {st.mean(r['bytes'] for r in rows) / 1024:.1f}")

    # block reads in the windows
    def in_win(x, wins):
        j = bisect.bisect_right(wins, (x[0], float("inf"))) - 1
        return j >= 0 and wins[j][0] <= x[0] <= wins[j][1]
    wpf = sorted(win_pf)
    nvw = [x for x in nv_io if in_win(x, wpf)]
    print(f"\n## NVMe reads in prefetch windows: {len(nvw)} ({len(nvw) / n:.1f} per query), "
          f"{sum(x[2] for x in nvw) / n / 1e6:.2f} MB per query")
    if nvw:
        lat = [(b - a) / 1e3 for a, b, _, _ in nvw]
        print(f"  drive latency µs: p50 {pct(lat, .5):.1f}  p90 {pct(lat, .9):.1f}  p99 {pct(lat, .99):.1f}  max {max(lat):.1f}")
        sz = collections.Counter(x[2] // 1024 for x in nvw)
        print("  sizes KB: " + ", ".join(f"{k}:{v}" for k, v in sorted(sz.items(), key=lambda x: -x[1])[:8]))
        evs = sorted([(a, 1) for a, _, _, _ in nv_io] + [(b, -1) for _, b, _, _ in nv_io])
        qd, last, hist = 0, None, collections.Counter()
        for t, dlt in evs:
            if last is not None and qd > 0 and in_win((last,), wpf):
                hist[qd] += t - last
            qd += dlt
            last = t
        tot = sum(hist.values()) or 1
        print("  queue depth (share of busy time): " + ", ".join(f"{k}:{v / tot:.1%}" for k, v in sorted(hist.items())[:8]))
    print(f"  HDD reads (wdtest) in all windows: {len(hdd_io)}")

    # CPU samples
    cpu = load_cpu(f"{d}/{label}.cpu.txt.gz", {PF, TQ})
    wrr = sorted(win_rr)
    groups = {"qdrant-pf in prefetch windows": collections.Counter(),
              "qdrant-tq in rerank windows": collections.Counter(),
              "ZFS kernel threads in prefetch windows": collections.Counter()}
    for t, pid, comm, c in cpu:
        if pid == PF and in_win((t,), wpf):
            groups["qdrant-pf in prefetch windows"][c] += 1
        elif pid == TQ and in_win((t,), wrr):
            groups["qdrant-tq in rerank windows"][c] += 1
        elif comm.startswith("z_rd_int") and in_win((t,), wpf):
            groups["ZFS kernel threads in prefetch windows"][c] += 1
    exact = {"qdrant-pf in prefetch windows": thread_cpu(by_proc[PF], wpf),
             "qdrant-tq in rerank windows": thread_cpu(by_proc[TQ], wrr),
             "ZFS kernel threads in prefetch windows": thread_cpu(zrd, wpf)}
    for g, c in groups.items():
        tot = sum(c.values())
        ms = exact[g] / n / 1e6
        print(f"\n## CPU, {g}: exact on-CPU thread time {ms:.1f} ms per query (sched trace);"
              f" split by {tot} samples")
        for k, v in c.most_common(12):
            print(f"  {k:44s} {v:6d}  {v / max(tot, 1):6.1%}  ≈ {v / max(tot, 1) * ms:6.2f} ms/query")


if __name__ == "__main__":
    main()
