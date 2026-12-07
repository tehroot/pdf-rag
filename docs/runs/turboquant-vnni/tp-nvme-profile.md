# TP: profile of the cold split query on NVMe (2026-12-07)

State: done 2026-12-07 13:07–13:10 (rc=0), analysis done. qdrant-pf, nvtest and tq50k_pooled stay in place.

The production architecture is the split query with the pooled vectors
on NVMe ([`../../plans/pooled-nvme-split-v1.md`](../../plans/pooled-nvme-split-v1.md)).
TF measured it end to end: cold p50 0.339 s, of which prefetch 0.264 s
and rerank 0.075 s; warm 0.178 s (prefetch 0.110 s, rerank 0.068 s).
TF did not measure what happens inside a cold read: the 573 µs per
128 KB record of TF is the drive time, the ZFS time and the page-fault
time together. TP divides the time of each query into parts, so that
the largest wait is known before the hardware purchase and the
production build.

## 1. Questions

1. Of a cold query, how much is CPU, how much is a wait for a read, how
   much is a wait for a CPU (run queue), how much is HTTP and JSON?
2. Of a wait for a read: how much is the drive (block issue to
   completion), how much is ZFS and the kernel fault path?
3. What queue depth do the reads reach at the drive? (The source says:
   one synchronous page fault at a time per segment task.)
4. What size are the reads at the drive, and how many per query?
5. Where does the CPU time go: HNSW walk on int8, f32 MaxSim rescore,
   page-fault path, ZFS checksum and decompression, HTTP and JSON?
6. What does the rerank on `qdrant-tq` cost in the same terms?

## 2. Facts from the source and the host (checked 2026-12-07)

| Fact | Effect on TP |
|---|---|
| Multivector storage is always chunked mmap; Qdrant 1.19.2 has no io_uring variant for it ([qdrant-internals.md §6](../../components/qdrant-internals.md#6-io_uring)) | `async_scorer` / `io_uring` cannot change the f32 rescore reads. Each cold f32 row is a synchronous page fault. Not tested. |
| One `spawn_blocking` task per segment; the two prefetches run one after the other in the task ([qdrant-internals.md §8.3](../../components/qdrant-internals.md#83-planning-and-fan-out)) | `tq50k_pooled` has its data in 1 segment, so one thread does the work of a query. `tq50k` (50,087 pages) is about the size of one production segment (934,834 / 18 ≈ 52,000). TP measures the cost of one production segment task. Parallel segments: TF2. |
| C6 is disabled; deepest idle state C1E (10 µs) | a wake-up after a read costs at most about 10 µs of exit latency |
| `perf` 6.12 with libbpf, no BPF skeletons (`--off-cpu` not available); no `fio`, `bpftrace` or bcc | TP uses perf tracepoints and samples only. No package is installed. |
| `nvtest/qdrant-pf`: `recordsize` 128K, lz4, `primarycache=all`, ZFS prefetch on | the TF layout, not changed |
| Root disk 489 GB free | perf data and exports go to `~/tq-t2/results-2026-12-07/tp/` |

## 3. Method

[`scripts/tp_run.sh`](scripts/tp_run.sh), unit `tq-tp`, 4 passes of the
50 queries of Xp (TF), 1 client:

| Pass | Start state | Instrumentation |
|---|---|---|
| 0. preflight | — | each perf command for 1 s; any error stops the run |
| 1. cold-light | cold restart (as TF) | timestamps, `perf stat`, diskstats sampler, snapshots |
| 2. cold-full | cold restart | the same + 3 perf recordings (below) |
| 3. warm-full | directly after 2 | the same as 2 |
| 4. warm-light | directly after 3 | the same as 1 |

cold-light against cold-full, and warm-light against warm-full, give
the overhead of the perf recordings.

**Instrumentation:**

| Source | Records | Answers |
|---|---|---|
| [`scripts/tp_bench.py`](scripts/tp_bench.py) | per query: `CLOCK_MONOTONIC` before the prefetch, at the send, after the response; the same for the rerank; Qdrant's own `time` of each response | client time (HTTP, JSON) = client stage time − Qdrant `time`; the window of each stage, to cut the perf data |
| `perf stat -p` (each Qdrant process) | task-clock, context switches, page faults (major, minor), cycles, instructions | CPU time and fault count per pass |
| [`scripts/tp_sample.py`](scripts/tp_sample.py) | `/proc/diskstats` of the pool disks every 2 ms: reads, sectors, ms reading, in-flight | queue depth and read rate over time, also in the light passes |
| snapshots before and after | arcstats, `zpool iostat -l -w -r -q`, vmstat, cpuidle usage, per-thread `schedstat` and names | ZFS latency and size histograms of the pass; ARC hits and misses; per-thread run and run-queue time |
| perf `trace` | system-wide `sched_switch`, `sched_wakeup`, block issue and completion of the pool disks only, timestamps in `CLOCK_MONOTONIC` | per thread: on-CPU, off-CPU and run-queue time; per I/O: size, device time, queue depth |
| perf `block` | the kernel and user stack at each switch-out of a Qdrant thread (cgroup of each container) | the cause of each wait: page-fault read, lock, idle |
| perf `cpu` | system-wide CPU samples, 499 Hz, with stacks | CPU time by function, also in the ZFS kernel threads |

## 4. Accounting model (the analysis after the run)

For each query and stage, the time is divided into these parts.
`tp_analyze.py` is written after the run, from the data (read only).

```
client stage time (t1 − t0, t2 − t1s)
├── client and HTTP: encode, send, receive, decode  = client time − Qdrant `time`
└── Qdrant `time`, for the thread(s) that run the segment task:
    ├── on-CPU                          (from sched_switch)
    │     split by function from the CPU samples:
    │     HNSW int8 walk · f32 MaxSim rescore · page-fault kernel path ·
    │     memcpy · other
    ├── off-CPU, waiting for a read     (switch-out stack in the fault path)
    │     ├── drive time               (block issue → completion in the window)
    │     └── ZFS and kernel time      (the rest: ARC, zio pipeline,
    │                                   checksum and lz4 in ZFS threads,
    │                                   wake-up)
    ├── run-queue wait                  (sched_wakeup → sched_switch in)
    └── other waits                     (locks, other threads)
```

Per query also: number of reads at the drive, bytes, size histogram,
drive latency p50 and p99, queue depth reached.

## 5. Effect on the host

| Kind | What |
|---|---|
| **Restarted** | `qdrant-tq` and `qdrant-pf` 2 times, with an export and import of `wdtest` and `nvtest` (as TF) |
| **Only read** | `tq50k`, `tq50k_pooled` (queries); `/proc`, `/sys` |
| **Written** | `~/tq-t2/results-2026-12-07/tp/` on the root disk: perf data and text exports, about 1–3 GB [estimate] |
| **Load** | perf adds CPU work during the full passes (measured by light against full) |
| **Not touched** | production Qdrant, `tank` (no I/O), pool and dataset properties, host settings (C-states, EPP, governor), packages |

Time: about 10–15 min [estimate].

## 6. Steps

| Step | Who | What |
|---|---|---|
| 1 | Claude | copy `tp_run.sh`, `tp_bench.py`, `tp_sample.py` to `~/tq-t2/` |
| 2 | Claude | `sudo systemd-run --unit=tq-tp --collect sh /home/<user>/tq-t2/tp_run.sh` |
| 3 | Claude | copy back `tp.log`, query files, reports and text exports; write `tp_analyze.py`; fill §7 |

## 7. Results

### 7.1 Run record

Unit `tq-tp`, 13:07:42–13:10:06, `## end rc=0`. Scripts: `tp_run.sh`
`f82e9d3806d0df20` (as run), `tp_bench.py` `49ff3b55485d8bdb`,
`tp_sample.py` `075e850cf7c5aa9a`. Binary of both instances
`984f46488bca713d` (official 1.19.2). Host: C6 disabled on all 96 CPUs,
governor `powersave`, EPP `balance_performance`, 163 GB RAM available.
ARC 7.7 GB after each cold restart.

| Pass | p50 s | p90 s | max s | sum of 50 s |
|---|---|---|---|---|
| cold-light | 0.343 | 0.452 | 0.541 | 17.60 |
| cold-full | 0.343 | 0.441 | 0.557 | 17.59 |
| warm-full | 0.184 | 0.207 | 0.220 | 9.35 |
| warm-light | 0.180 | 0.206 | 0.216 | 9.09 |

cold-light = TF (0.339 / 0.346 s). The perf recordings add no time to
the cold pass (17.59 against 17.60 s) and about 3 % to the warm pass.

**Defects, no effect on the data:**

1. `snap()` in `tp_run.sh` used the variable `P` of `pass()`. The pass
   files have the names `<label>-before.*`, and `export_perf` found no
   data. [`scripts/tp_export.sh`](scripts/tp_export.sh) (`253e86cb78d44b44`)
   made the exports by hand at 13:10:42, with the processes of the full
   passes still running. The run chowns the data files to `<user>`,
   so perf needs `-f`. `tp_run.sh` in the repo is fixed (`S`).
2. During the run, one of my read-only checks sent a heredoc on the
   stdin that `sudo -S` reads: 3 failed sudo attempts for `<user>`
   at about 13:08 in the auth log. Nothing ran.

Analysis: [`scripts/tp_analyze.py`](scripts/tp_analyze.py)
(`1b8cf0fd2d3f27dc`), output in
[`logs/tp_analysis_cold-2026-12-07.txt`](logs/tp_analysis_cold-2026-12-07.txt)
and [`logs/tp_analysis_warm-2026-12-07.txt`](logs/tp_analysis_warm-2026-12-07.txt).
The time parts come from the sched trace (exact); the split of CPU time
by function comes from the CPU samples (proportions only, because perf
in frequency mode gives uneven sample weights to short bursts).

### 7.2 Where the time of a cold query goes

Mean of the 50 queries of cold-full: **351.7 ms** (one `tq50k` query =
the work of about one production segment, §2).

| Part | ms | Share | Warm | Notes |
|---|---|---|---|---|
| **int8 scoring, HNSW walk** (CPU) | 72.2 | 20.5 % | 73.3 | `impl_score_dot_avx` (AVX2 u8 dot); the same cold and warm |
| **kernel fault path in the Qdrant thread** (CPU) | about 64 | 18 % | about 9 | ZFS read path 27.0 (`dmu_read` copy ARC → page cache, ARC buffer alloc), page-fault handling 24.1, zeroing of new pages 12.1 (`init_on_alloc`), minus the warm kernel baseline |
| **NVMe drive busy** (read wait) | 65.7 | 18.7 % | 0 | 283 reads per query, 128 KB each, queue depth 1 for 99.1 % of the busy time |
| **binary MaxSim, rerank** (CPU, `qdrant-tq`) | 48.4 | 13.8 % | 50.1 | stock kernel; the optg kernel of TD is +28–32 % on this part |
| **ZFS completion path** (read wait) | 27.9 | 7.9 % | 0 | `z_rd_int`: `fletcher_4` checksum 10.5, copy into the ARC buffer 8.3, zio and wake-up 5.3 ms of CPU |
| **test client** (Python JSON encode, id union) | 23.5 | 6.7 % | 23.6 | an artifact of `tp_bench.py`; the Java service has its own, smaller cost [estimate] |
| f32 MaxSim, rescore (CPU) | 10.6 | 3.0 % | 6.1 | cache misses on the newly read rows |
| other CPU in the rerank (kernel, HTTP, allocator) | 18.9 | 5.4 % | 13.3 | |
| other CPU in the prefetch (user code, HTTP, allocator) | 12.4 | 3.5 % | 11.0 | |
| other waits (S, run queue) | 3.9 | 1.1 % | 2.9 | the run-queue wait is 0.6 ms: no CPU shortage |

The prefetch window (261.0 ms) has: CPU 164.9 ms, read wait (D) 93.6 ms
(drive 65.7 + ZFS 27.9), other 2.6 ms. The rerank window (67.2 ms) has
CPU 65.9 ms; the rerank reads nothing from disk (1 HDD read in the
whole pass).

### 7.3 One 128 KB record, cold

Each of the 13,959 waits of the `qdrant-pf` search thread in state D has
exactly 1 NVMe read in flight (1.01 reads and 128.6 KB per wait). The
stack is always the ZFS mmap fault path: `filemap_fault →
filemap_read_folio → zpl_read_folio → zfs_getpage → zfs_fillpage →
dmu_read → zio_wait`.

| Step | µs per record (mean) | p50 | p99 |
|---|---|---|---|
| ZFS issues the read before the thread sleeps | −13.5 | −9.0 | −6.9 |
| drive busy (the read in flight) | 239.7 | 232.3 | 351.3 |
| completion path: drive done → thread woken (`z_rd_int`: checksum, copy) | 101.7 | 100.7 | 139.8 |
| wake-up → on CPU | 2.2 | 2.2 | 4.7 |
| **D wait, total** | **343.6** | 336.8 | 460.1 |
| CPU in the thread, kernel fault path (64 ms / 283 records) | about 225 | | |
| **per record, all** | **about 570** | | |

TF measured 573 µs per 128 KB record (cold − warm, divided by the
reads). The accounting closes.

Faults (perf stat, cold): 141,149 major faults per pass = 2,823 per
query = about 10 per record. The first fault of a record waits for the
drive. The other faults of the same record find the data in the ARC and
copy one 4 KB page each (`dmu_read`). Cause: Qdrant's default mmap
advice is `Random` (`MADV_RANDOM`, `common/common/src/mmap/advice.rs:17`;
config `storage.mmap_advice`), so the kernel does no read-ahead and
each 4 KB page is a separate fault. ARC: 13,826 demand data misses = 277
per query (= the reads).

### 7.4 What the numbers say

1. **The drive is 41 % of the cost of a cold record, ZFS and the kernel
   59 %** (240 of about 570 µs). Over the whole cold query, the drive is
   18.7 %.
2. **A faster drive gains less than the software.** Optane at about 60 µs
   per 128 KB read [estimate] saves about 180 µs × 283 ≈ 50 ms per
   segment query (about 15 %). The ZFS completion path (102 µs per
   record) and the kernel fault path (about 225 µs per record) are
   together 330 µs per record, or about 92 ms per query.
3. **The reads are serial in one segment** (queue depth 1 for 99.1 %).
   This agrees with the source (one synchronous fault at a time). With
   18 segments in parallel, the drive sees up to 18 reads at a time;
   TF2 measures that.
4. **No CPU shortage:** run-queue wait 0.6 ms per query; the wake-up
   after a read is 2.2 µs (C6 off).
5. **The largest single CPU part is the int8 HNSW walk** (72 ms, cold and
   warm), on an AVX2 kernel. It is not the part that TA–TD changed
   (binary MaxSim).

### 7.5 Levers, from the numbers (not tested)

Each lever is explained in detail (mechanism, source, expected effect,
risk, test) in [tp-levers.md](tp-levers.md).

| Lever | Part it removes | Expected [estimate] | Cost and risk |
|---|---|---|---|
| a read-ahead window on the pooled instance (correction, TP2: the rescore mapping is always `MADV_SEQUENTIAL`, so `storage.mmap_advice` does not apply; see [tp-levers.md](tp-levers.md) lever 1) | the per-page faults: read-ahead maps a row in one call | on ZFS small: ZFS sets the read-ahead window of its mounts to 0 (`zfs_vfsops.c:1334`) and `zpl_readahead` copies page by page; necessary for XFS | config only; more read amplification is possible |
| `init_on_alloc=0` (kernel boot parameter) | zeroing of new pages | about 12 ms | security hardening off for the host; a reboot |
| smaller `recordsize` (32K, 64K) | bytes per read: drive transfer, checksum, copy, zeroing | open: fewer bytes but more waits per row | a new dataset and a copy |
| the pooled instance on XFS or ext4 (mdadm mirror), not ZFS | the ZFS completion path and the ARC copy | up to about 100 µs + part of 225 µs per record | no ZFS checksums; needs a read-ahead window > 0 (the default 128 KiB of the block device applies) |
| Optane (or Z-NAND) | drive time 240 → about 60 µs | about 50 ms per segment query | about $400 for 2 × P4800X |
| int8 kernel with AVX-512 VNNI | the 72 ms int8 walk | open | a Qdrant patch (as TA/TB) |
| optg kernel for the rerank (TD) | part of the 48 ms binary MaxSim | about 11–15 ms | the patched build |
