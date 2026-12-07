# TP2: storage levers 1, 2 and 3 on one segment (2026-12-07)

State: done 2026-12-07 14:41–15:15. Phases zfs (its lever 2 part invalid: block clones), zfs-rs, ext4, profile, xfs and profile-xfs all rc=0. Result: ext4 or XFS + read-ahead 64 KiB, cold 346 → 237 ms per segment query (−31 %); XFS = ext4.

TP divided a cold split query (351.7 ms) into parts. ZFS and the kernel
fault path took 59 % of each cold 128 KiB record, the drive 41 %
([tp-nvme-profile.md](tp-nvme-profile.md) §7). TP2 tests the three
storage levers of [tp-levers.md](tp-levers.md) on the same data
(`tq50k_pooled`, 1 segment, about one production segment):

| Lever | What TP2 changes |
|---|---|
| 1. read-ahead window (and mmap advice) | `read_ahead_kb` of the file system; `QDRANT__STORAGE__MMAP_ADVICE` as a control |
| 2. ZFS `recordsize` | copies of the qdrant-pf storage in datasets with 64K and 32K records |
| 3. a plain file system in place of ZFS | ext4 on the ADATA partition (no mirror for the test) |

## 1. Questions

1. On ZFS: does a read-ahead window of 128 KiB on the ZFS
   mount reduce the faults and the kernel CPU per query?
2. On ZFS: do 64K or 32K records make a cold query faster or slower?
3. On ext4: what is a cold query with each read-ahead window? How
   many reads and bytes per query?
4. Which variant is the best for the pooled instance in production?

## 2. Facts and decisions (checked 2026-12-07)

| Fact | Effect on TP2 |
|---|---|
| `xfsprogs` is not installed; `mkfs.ext4` is | TP2 uses ext4. For this test, ext4 and XFS have the same read path for mmap faults (page cache, `filemap_fault`, block read-ahead). No package is installed. |
| Each f32 chunk file has two mappings: `rw-s` with the global advice, and `r--s` with a fixed `Advice::Sequential` for reads with the `Sequential` access pattern (`lib/common/common/src/universal_io/mmap/mod.rs:141-151, 582-588`). The rescore reads through the `r--s` mapping: its pages are the resident ones [measured: smaps, first cold pass]. `MMAP_ADVICE=normal` changes only the `rw-s` mapping (`rr 124` → `rr 0`, `sr 124` in both) | found during the run. **The window (`read_ahead_kb`), not the advice, is the lever.** The ext4 matrix was changed before the ext4 phase: windows 0 / 40 / 64 / 128 KiB, plus `normal` at 128 KiB as a control. `z-r128-normal` measures the ZFS window of 128 KiB (the advice part has no effect) |
| The advice is read only at the start; a file copies `read_ahead_kb` when it is opened | each variant gets a new `qdrant-pf` container after the setting |
| A chunk file = 819 rows × 40,960 bytes; a row = 10 aligned 4 KiB pages | the minimum for one cold row is 40 KiB and 1 read |
| `max_sectors_kb` 128, `fault_around_bytes` 65536 [measured] | a window up to 128 KiB is one drive request |
| The copy source of `tq50k_pooled` is `qdrant-tq` on `wdtest` (`tf_copy.py`), not `tank` | if the ext4 phase fails, the collection can be rebuilt without `tank` I/O (about 16 min) |
| Same image as TF/TP: `qdrant/qdrant:v1.19.2` `sha256:b7b0444c…` [measured at the start] | the binary does not change |

## 3. Method

Script [`scripts/tp2_run.sh`](scripts/tp2_run.sh), one phase per
systemd unit. Each variant runs 2 rounds; round 2 runs the variants in
the reverse order, so that a drift of the host does not favor one
variant. A round of a variant = a cold restart, one cold pass, one warm
pass. A pass = the 50 queries of Xp (`tp_bench.py`, as TP), 1 client.

Cold restart: stop both containers; export and import `wdtest`; on ZFS,
export and import `nvtest`, then set `read_ahead_kb` of the new nvtest
bdis; on ext4, unmount and mount (this drops the page cache of the file
system), with `read_ahead_kb` of the NVMe set before the mount; a new
`qdrant-pf` container with the advice; a check of the advice in
`/proc/PID/smaps` (`VmFlags`: `rr` = random, `sr` = sequential, none =
normal).

Per pass: query timestamps, perf stat per Qdrant process (major faults,
task-clock), the diskstats sampler (2 ms), snapshots before and after
(diskstats, vmstat, arcstats, page-cache bytes of the f32 vector files
with `fincore`). Summary: [`scripts/tp2_summary.py`](scripts/tp2_summary.py).

| Phase | Variants (advice, read-ahead) | Data |
|---|---|---|
| zfs | `z-r128-random` (today, same-day baseline), `z-r128-normal` (ZFS bdi 128 KiB), `z-r64-random`, `z-r32-random` | no data lost; 2 new datasets `nvtest/pf-r64`, `nvtest/pf-r32` (copies, sha256 checked) |
| ext4 | `e-ra0`, `e-ra40`, `e-ra64`, `e-ra128` (advice `random`, the default), `e-ra128-normal` (control: global advice `normal`) | **destroys `nvtest`**: copy to `/var/tmp/tp2-stage-pf` with sha256 check, `zpool destroy nvtest`, `mkfs.ext4 -T largefile -m 0`, copy back, sha256 check |
| profile | the best ext4 variant: cold-full + warm-full with the perf recordings of TP | for `tp_analyze.py` (the same accounting as TP) |

## 4. Effect on the host

- `tank` and production Qdrant: no request, no I/O.
- Host settings: only `read_ahead_kb` of the test NVMe (`nvme1n1`) and
  of the nvtest bdis. The ext4 phase ends with 128 (the default).
- After the ext4 phase, `nvtest` does not exist. `qdrant-pf` runs on
  ext4 at `/pftest/qdrant-pf` (not in `/etc/fstab`: after a reboot it
  is not mounted). `tf_restore.sh` must change before it runs: unmount
  `/pftest`, `wipefs`, then `zpool add tank cache`.
- `/var/tmp/tp2-stage-pf` (4.9 GB) stays until TP2 is done.

## 5. Results

### 5.1 Phase zfs, 2026-12-07 14:41–14:51 (rc=0)

Copies of the storage: sha256 the same for all 196 files. Image and
binary the same as TF/TP. Advice check of each restart as expected
(`random`: `rr 124, sr 124`; `normal`: `rr 0, sr 124`).

**Defect: the 64K and 32K copies were block clones.** `cp` (coreutils
9.7) uses `copy_file_range`, and ZFS 2.3 with `zfs_bclone_enabled=1`
then clones the blocks: the copies kept the 128K records of the source
(`zpool get bclonesaved nvtest` = 9.68G; the r64/r32 passes read
exactly 126.8 KiB per read, as 128K). **The r64 and r32 rows of this
phase are not a test of `recordsize`**; they are 2 more repeats of the
128K baseline. Fix: copy with a `tar` pipe and fail if `bclonesaved`
is not 0; phase `zfs-rs` repeats lever 2 (§5.2).

Mean of 2 rounds, 50 queries per pass, ms per query
([`logs/tp2_summary-zfs-2026-12-07.txt`](logs/tp2_summary-zfs-2026-12-07.txt)):

| Variant | cold mean | cold p50 | cold p90 | prefetch (Qdrant `time`) | NVMe reads / q | KiB / q | major faults / q | qdrant-pf CPU / q | warm mean |
|---|---|---|---|---|---|---|---|---|---|
| `z-r128-random` (today) | 344.0 | 328.6 | 461.3 | 243.0 | 284 | 35,958 | 2,823 | 158.9 | 178.9 |
| `z-r128-normal` (ZFS window 128 KiB) | **400.0** | 381.3 | 580.0 | 303.8 | 372 | 47,223 | 232 | 190.6 | 184.7 |
| `z-r64-random` (clone = 128K, see defect) | 355.0 | 337.9 | 450.5 | 252.7 | 283 | 35,956 | 2,823 | 168.5 | 183.8 |
| `z-r32-random` (clone = 128K, see defect) | 341.7 | 330.9 | 443.1 | 247.9 | 284 | 35,965 | 2,823 | 164.0 | 183.1 |

The baseline is the same as TP (TP cold-light 351.7 ms; here 344.0,
and 338–356 over the 3 copies of the 128K data). The top-10 sets differ
from the TP reference in 3–6 of 50 queries per pass, the top-1 in 0–3:
the same as between the TP passes (3–4 and 2), the known score ties.

**Lever 1 alone on ZFS is a loss: +56 ms cold (+16 %).** The window
does what it should to the faults: 2,823 → 232 major faults per query
(−92 %). But:

- ZFS reads 31 % more: 372 reads and 47.2 MB per query against 284 and
  36.0 MB. The forward window of 128 KiB from the first page of a row
  crosses into the next record in most cases, and ZFS reads that record
  from the drive, synchronously, in the fault.
- The qdrant-pf CPU rises 159 → 191 ms per query: the copy
  (`dmu_read` per page) is still there, and now for more pages.
- The page cache of the vector files grows 550 → 1,343 MiB per pass:
  2.4 × the pages for the same rows.

So on ZFS, keep the window at 0 (the ZFS default).

### 5.2 Phase zfs-rs (lever 2 again), 2026-12-07 14:53–15:00 (rc=0)

New copies with a `tar` pipe: sha256 the same for all 196 files,
`bclonesaved` 0. Output in `tp2/rs/`
([`logs/tp2_summary-zfs-rs-2026-12-07.txt`](logs/tp2_summary-zfs-rs-2026-12-07.txt)).
Mean of 2 rounds, ms per query:

| Variant | cold mean | cold p50 | cold p90 | prefetch (Qdrant `time`) | NVMe reads / q | KiB / q | KiB / read | major faults / q | qdrant-pf CPU / q | warm mean |
|---|---|---|---|---|---|---|---|---|---|---|
| `z-r128-random` (today) | 348.2 | 338.5 | 443.9 | 252.6 | 283 | 35,951 | 126.8 | 2,823 | 164.2 | 185.6 |
| `z-r64-random` | 338.0 | 326.7 | 430.8 | 242.1 | 386 | 24,605 | 63.8 | 2,823 | 162.5 | 179.9 |
| `z-r32-random` | 337.9 | 332.8 | 416.4 | 244.1 | 560 | 17,956 | 32.1 | 2,823 | 162.3 | 181.5 |

**Lever 2 is a small gain: about −10 ms cold (−3 %), within about 2 ×
the spread of the baseline** (the baseline means of the 3 sets of
128K passes today: 338–356 ms). The bytes per query fall by 32 % (64K)
and 50 % (32K); the reads per query rise by 36 % and 98 %. The two
effects almost cancel:

- The major faults (2,823) and the CPU of qdrant-pf (about 162 ms)
  do not change: each 4 KiB page is still one fault with one copy from
  the ARC. The record size changes only the drive part and the ZFS
  completion part.
- Per read, the drive time falls less than the size: 32 KiB is 1/4 of
  128 KiB, but a read has a fixed latency floor. On one segment (queue
  depth 1), more reads cost about as much as the bytes save.
- 32K has the best p90 (416 against 444 ms): fewer queries with many
  large reads.

[estimate] With 18 segments in parallel (production), the drive is
busier, so fewer bytes count more; TF2 can show if 32K helps more
there. But lever 2 does not touch the largest ZFS cost, the per-page
fault path.

### 5.3 Phase ext4 (levers 3 + 1), 2026-12-07 15:00–15:12 (rc=0)

Setup: stage copy on the root disk, sha256 the same for all 196 files;
`zpool destroy nvtest` 15:01:15; `mkfs.ext4 -T largefile -m 0`; copy
back to `/pftest/qdrant-pf`, sha256 the same; 948 GB free. Advice check
of each restart as expected. Output in `tp2/` with the labels `e-*`
([`logs/tp2_summary-ext4-2026-12-07.txt`](logs/tp2_summary-ext4-2026-12-07.txt)).
Mean of 2 rounds, ms per query; the ZFS baseline is the mean of the 4
baseline passes of §5.1 and §5.2:

| Variant | cold mean | cold p50 | cold p90 | prefetch (Qdrant `time`) | NVMe reads / q | KiB / q | KiB / read | major faults / q | qdrant-pf CPU / q | page cache / pass, MiB | warm mean |
|---|---|---|---|---|---|---|---|---|---|---|---|
| ZFS 128K, today | 346.1 | 333.6 | 452.6 | 247.8 | 284 | 35,955 | 126.8 | 2,823 | 161.6 | 550 (+ ARC) | 182.3 |
| `e-ra0` | 375.3 | 368.3 | 466.1 | 279.9 | 2,823 | 11,292 | 4.0 | 2,823 | 159.7 | 550 | 182.0 |
| `e-ra40` | 252.2 | 246.7 | 293.9 | 158.7 | 462 | 18,432 | 39.9 | 461 | 125.4 | 899 | 186.0 |
| **`e-ra64`** | **237.0** | **231.9** | **278.0** | **143.8** | 262 | 16,293 | 62.1 | 262 | 124.9 | 794 | 187.8 |
| `e-ra128` (kernel default) | 243.4 | 235.7 | 285.7 | 149.9 | 232 | 27,532 | 118.8 | 232 | 131.5 | 1,343 | 187.5 |
| `e-ra128-normal` (control) | 237.8 | 233.0 | 276.7 | 145.7 | 232 | 27,532 | 118.8 | 232 | 126.7 | 1,343 | 185.8 |

**Lever 3 (ext4 with a read-ahead window) is the large gain: cold
346 → 237 ms per query (−109 ms, −31 %), p90 453 → 278 ms (−39 %).**
Warm does not change (182–188 ms, inside the spread). The prefetch on
qdrant-pf falls 248 → 144 ms; the rerank on qdrant-tq does not change.

What the numbers show:

1. **The window is necessary.** With a window of 0, ext4 is slower than
   ZFS (375 ms): one 4 KiB drive read per page, 2,823 per query.
2. **The ZFS cost goes away.** At 64 KiB: 262 reads and 262 major
   faults per query, against 284 reads and 2,823 faults on ZFS. The
   qdrant-pf CPU falls 162 → 125 ms per query: no ARC copy, no
   checksum, no per-page fault.
3. **64 KiB and 128 KiB are the same within the spread** (237–243 ms;
   the spread between the rounds is up to 6 ms). 64 KiB reads 41 % fewer
   bytes and keeps 41 % fewer pages in the page cache. **40 KiB is
   worse** (252 ms): 462 reads per query for about 282 rows. A window
   of exactly one row is not one read per row; the cause is not
   measured [estimate: the kernel read-ahead state starts extra reads
   when it sees the next pages used].
4. **Fewer reads than rows at 64 and 128 KiB** (262 and 232 against
   about 282 rows): a part of the candidate rows are next to each other
   in the file, and one window covers 2 of them.
5. **The control confirms the source:** `normal` and `random` give the
   same reads, bytes and faults at 128 KiB (232, 27,532 KiB, 232); the
   time difference (238 against 243 ms) is inside the spread.
6. **RAM:** on ZFS the data is in the ARC and again in the page cache.
   On ext4 at 64 KiB, the page cache holds 794 MiB per pass, and there
   is no second copy.
7. The top-10 sets differ from the TP reference in 1–7 of 50 queries
   per pass, the top-1 in 0–3: inside the known tie noise. The data is
   the same (sha256).

### 5.4 Phase profile: ext4, window 64 KiB, 2026-12-07 15:14 (rc=0)

The first start (15:12) stopped in the perf preflight: the cgroup
variables were not set yet (`CGPF: parameter not set`). Nothing ran;
the output is kept in `tp2/prof-failed1/`. Fix: set them before the
preflight. Second start: cold-full and warm-full with the perf
recordings of TP, analysis with `tp_analyze.py`
([`logs/tp2_analysis_ext4-ra64-cold-2026-12-07.txt`](logs/tp2_analysis_ext4-ra64-cold-2026-12-07.txt),
[`…-warm-…`](logs/tp2_analysis_ext4-ra64-warm-2026-12-07.txt)).
Cold-full p50 230 ms, mean 234.7 ms: the same as the light passes, so
perf adds no measurable cost.

**Where the time of a cold query goes, ext4 + 64 KiB against TP (ZFS):**

| Part | ext4, ms | TP ZFS, ms | Warm (ext4) | Notes |
|---|---|---|---|---|
| **int8 scoring, HNSW walk** (CPU) | 81.1 | 72.2 | 72.3 | now 35 % of a cold query and the largest part. Cold − warm about 9 ms [estimate: cache and TLB misses after the new pages; within the sample error of about ±3 ms] |
| **binary MaxSim, rerank** (CPU, `qdrant-tq`) | 47.5 | 48.4 | about 48 | not changed: no storage part |
| **NVMe drive busy** (read wait) | 25.9 | 65.7 | 0 | 262 reads per query, 64 KiB each (12,132 of 13,123), 99.5 µs each, queue depth 1 for 100 % of the busy time |
| **test client** (Python JSON, id union) | 23.5 | 23.5 | 23.5 | the same |
| **kernel in the Qdrant thread** (page fault, other kernel, zeroing, copy) | 19.7 | about 73 | 8.8 | cold − warm: about 11 ms, against about 64 ms on ZFS |
| other CPU in the rerank | 14.5 | 18.9 | 14 | |
| other CPU in the prefetch (user code, HTTP, allocator, graph) | 11.7 | 12.4 | 11.3 | |
| f32 MaxSim, rescore (CPU) | 7.3 | 10.6 | 5.9 | |
| other waits (S, run queue) | 3.8 | 3.9 | 2.9 | run queue 0.8 ms: no CPU shortage |
| completion path (drive done → thread woken) | 1.1 | 27.9 | 0 | block layer; ZFS had `z_rd_int` checksum and ARC copy |
| **total** | **234.7** | **351.7** | 185.1 | sum of the rows 236 (sample split rounding) |

**One cold read on ext4** (13,116 D waits, each with exactly 1 NVMe read
in flight, 62.1 KiB per wait):

| Step | µs (mean) | p50 | p99 | TP ZFS (per 128 KiB record) |
|---|---|---|---|---|
| read issued before the thread sleeps | −3.3 | −2.9 | −1.7 | −13.5 |
| drive busy | 99.5 | 97.3 | 146.7 | 239.7 |
| completion → thread woken | 4.3 | 3.5 | 10.3 | 101.7 |
| wake-up → on CPU | 2.8 | 2.1 | 5.8 | 2.2 |
| **D wait, total** | **106.6** | 105.3 | 153.7 | 343.6 |
| kernel CPU in the thread (11 ms / 262 reads) | about 42 | | | about 225 |
| **per read, all** | **about 150** | | | **about 570** |

The cold − warm gap is now about 50 ms per segment query (234.7 −
185.1), against about 165 ms on ZFS (351.7 − 186.9). Of these 50 ms:
drive 26, kernel 11, int8 walk about 9, f32 and other about 4.

### 5.5 Phase xfs, 2026-12-07 15:27–15:39 (rc=0)

**Host change, approved by the user 2026-12-07:** `xfsprogs`
6.13.0-2+deb13u1 and its dependency `libinih1` 59-1 installed with
`dpkg -i`. apt could not fetch them: the LAB egress allowlist blocks
the Fastly address of `deb.debian.org` that apt used (no firewall
change was made). The two `.deb` files were downloaded on the Mac,
checked against the SHA256 of the C240's signed apt index
(`79e00160…2d74`, `22e51939…9c4a`), copied to `~/tq-t2/debs/` and
checked again. The package trigger rebuilt the initrd of
6.12.118+deb13 (`update-initramfs`); no reboot is necessary.

Method: `mkfs.xfs` (defaults: crc, reflink) on the same ADATA
partition; this replaces the ext4 test file system. Copy from
`/var/tmp/tp2-stage-pf`, sha256 check against `tp2/src.sha256`.
Variants `x-ra0`, `x-ra40`, `x-ra64`, `x-ra128` (advice `random`),
2 rounds; then the profile at 64 KiB (`tp2/prof-xfs/`).

Setup: stage copy sha256 the same (196 files); `mkfs.xfs` defaults:
`crc=1`, `finobt=1`, `rmapbt=1`, `reflink`, 96 allocation groups; copy
on XFS sha256 the same. `df` shows 24 GB used: 4.9 GB of data plus the
XFS metadata reservation. Summary:
[`logs/tp2_summary-xfs-2026-12-07.txt`](logs/tp2_summary-xfs-2026-12-07.txt).
Mean of 2 rounds, ms per query, with ext4 (§5.3) and ZFS (§5.1, §5.2) for comparison:

| Window | ZFS cold mean | XFS cold mean | ext4 cold mean | ZFS cold p90 | XFS cold p90 | ext4 cold p90 | reads / q XFS, ext4 (ZFS) | KiB / q XFS, ext4 (ZFS) | qdrant-pf CPU / q ZFS / XFS / ext4 | warm ZFS / XFS / ext4 |
|---|---|---|---|---|---|---|---|---|---|---|
| 0 (ZFS default) | **346.1** (today) | 373.5 | 375.3 | 452.6 | 464.2 | 466.1 | 2,823 (284) | 11,292 (35,955) | 161.6 / 160.1 / 159.7 | 182.3 / 184.8 / 182.0 |
| 40 KiB | not tested | 253.1 | 252.2 | — | 296.8 | 293.9 | 462 | 18,432 | — / 126.5 / 125.4 | — / 185.5 / 186.0 |
| **64 KiB** | not tested | **237.4** | **237.0** | — | 274.0 | 278.0 | 262 | 16,293 | — / 124.4 / 124.9 | — / 184.9 / 187.8 |
| 128 KiB (block default) | 400.0 | 233.3 | 243.4 | 580.0 | 277.7 | 285.7 | 232 (372) | 27,532 (47,223) | 190.6 / 123.8 / 131.5 | 184.7 / 178.2 / 187.5 |

ZFS values: §5.1 and §5.2 (recordsize 128K; the mean of the 4 baseline
passes for window 0). On ZFS, a window of 0 still reads whole 128 KiB
records (284 reads per query) but faults each 4 KiB page; on XFS and
ext4, a window of 0 reads each 4 KiB page from the drive.

**XFS and ext4 are the same for this load.** The reads, bytes and
faults per query are exactly the same numbers: the read path is the
kernel page cache and read-ahead, not the file system. The time
differences (0–10 ms) are inside the spread between the rounds.

Profile at 64 KiB ([`logs/tp2_analysis_xfs-ra64-cold-2026-12-07.txt`](logs/tp2_analysis_xfs-ra64-cold-2026-12-07.txt)):
one D wait (one 64 KiB read) = 101.3 µs: drive 94.3, completion → woken
3.6, wake-up → on CPU 3.4 (ext4: 106.6 = 99.5 + 4.3 + 2.8). Drive busy
24.5 ms per query (ext4 25.9). The profiled cold pass was slower than
the light passes (mean 246.8 ms, one query at 417 ms; prefetch CPU 131.8
against 118.4 ms on ext4, of which the kernel page-fault part 16.1
against 10.9 ms). The 4 light passes at 64 KiB do not show this (CPU
124.4 against 124.9 ms per query), so it is one-pass variance
[estimate], not an XFS cost.

## 6. Conclusions

1. **Use ext4 or XFS (on an mdadm mirror) for the pooled instance, not
   ZFS. The two are the same for this load (§5.5); choose by operation
   (XFS: reflink copies, online grow, no fsck at mount; ext4: simpler
   repair tools, can shrink).** One segment query cold: 346 → 237 ms (−31 %), p90 453 → 278 ms
   (−39 %); warm the same. Per cold read: about 570 → about 150 µs.
   The ZFS ARC copy, checksum and per-page fault path go away.
2. **Keep a read-ahead window of 64–128 KiB on the NVMe** (`read_ahead_kb`;
   the kernel default 128 is good; 64 KiB reads 41 % fewer bytes and
   keeps fewer pages in RAM at the same speed). **Never 0**: 375 ms.
   40 KiB is worse than 64 (252 ms).
3. **`storage.mmap_advice` is not a lever** for the rescore: the f32 rows
   are read through a mapping with a fixed `MADV_SEQUENTIAL` (source and
   smaps), and the `normal` control gives the same reads and time.
4. **On ZFS, the levers 1 and 2 are not worth it:** a ZFS read-ahead
   window is a loss (+56 ms); `recordsize` 64K/32K is about −10 ms
   (−3 %). They do not remove the per-page fault path.
5. **The cold query is now mostly CPU.** Of 235 ms: int8 HNSW walk 81,
   binary rerank 48, test client 24, kernel 20, other CPU 34, drive 26.
   The next levers are the CPU levers: the int8 VNNI kernel (lever 7)
   and the optg rerank kernel (lever 8).
6. **A faster drive is now worth less [estimate].** The drive part is
   26 ms per segment query (262 × 99.5 µs). An Optane read of 64 KiB is
   about 25–35 µs [estimate], which saves about 17–19 ms (about 8 %) on
   one segment at queue depth 1. With 18 segments in parallel, the
   drive sees up to 18 reads at a time; a NAND drive with good parallel
   reads can be enough. TF2 (segments) decides this.
7. **`init_on_alloc=0` (lever 4) is no longer worth a test:** the
   zeroing is 0.9 ms per query on ext4.

### 6.1 What the pooled copy loses without ZFS (decision: XFS, 2026-12-07)

| ZFS feature | Loss for the pooled copy | How to reduce it |
|---|---|---|
| checksums on all data, self-repair from the mirror | the largest loss: XFS checksums only metadata; mdadm RAID 1 finds that copies differ but not which is correct. A flipped bit in an f32 row gives a slightly wrong ranking, no error | enterprise drives with end-to-end protection; monthly mdadm `check` with an alarm on `mismatch_cnt`; rebuild from the main collection; `dm-integrity` gives repair at a write cost |
| snapshots, `zfs send` | no instant rollback | Qdrant snapshots, rebuild from the main collection, `cp --reflink` on XFS |
| ARC (recency + frequency, own cap) | the page cache has simpler lists and no own cap; the rescore pages are in a sequential mapping, and reclaim probably ignores accesses through it (not checked in 6.12) | a cgroup memory limit, enough free RAM. XFS keeps the data in RAM once, ZFS kept it twice |
| copy-on-write transaction groups | the XFS journal covers metadata only | Qdrant uses its WAL and `fsync`: a normal setup |
| lz4 compression | none: f32 does not compress (`nvtest` 1.00×) | — |
| one storage tool | mdadm, mdmonitor, XFS tools, `/etc/fstab` to operate | runbook, mdmonitor e-mail |
| resilver of used blocks only | md resyncs the whole device (minutes on NVMe) | write-intent bitmap |

Kept: the mirror redundancy (mdadm), TRIM, and the source data on
`tank` (ZFS).

## 7. State after TP2

- `nvtest` does not exist. The ADATA partition holds **XFS** at
  `/pftest` (since 15:29; the ext4 test file system is gone; not in
  `/etc/fstab`). `qdrant-pf` runs on `/pftest/qdrant-pf`, advice
  `random`, `read_ahead_kb` 64 on `nvme1n1` (the profile sets 64 and does
  not set it back). It stays for TF2. `read_ahead_kb` is a runtime
  setting: after a reboot it is 128 again (also good).
- `xfsprogs` 6.13.0 and `libinih1` are installed (§5.5); the `.deb`
  files are in `~/tq-t2/debs/`.
- `/var/tmp/tp2-stage-pf`: the copy of the TF state of the storage
  (4.9 GB, sha256 in `tp2/src.sha256`).
- `tf_restore.sh` is updated for this state (unmount `/pftest`,
  `wipefs` of any ext4 or XFS signature, `read_ahead_kb` 128, then
  `zpool add tank cache`); not run.
- Output on the C240: `~/tq-t2/results-2026-12-07/tp2/` (the ZFS and
  ext4 passes), `tp2/rs/` (zfs-rs), `tp2/prof/` (ext4 profile, 57 MB
  with perf data), `tp2/prof-xfs/` (XFS profile, with perf data),
  `tp2/prof-failed1/` (the preflight failure, §5.4).
