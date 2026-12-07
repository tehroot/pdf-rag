# T4b: TurboQuant 2-bit codes on disk, cold from HDD and from NVMe (2026-12-04)

Not in the plan. It follows from T4 and the user's questions on
2026-12-04. Host: C240 `vector-store`, `10.40.0.167`. Claude ran all
commands. The user approved on 2026-12-04 ("Proceed"; production is not
in use, so the L2ARC move from `tank` is acceptable).

State: **done.** 2026-12-04 12:14:39 to 15:39:37. Parts 1, 2, 2b, 2c
and 3 all rc=0; baseline check PASS. Logs and records in
[`logs/`](logs/) (`t4b-2026-12-04.log`, `t4b_results-2026-12-04.jsonl`,
`t4b_raw-2026-12-04.jsonl.gz`, `t4b_patch-2026-12-04.jsonl`). Summary
in §4.6.

## 1. Purpose

T4 (§5.11, §5.12) showed:
- TurboQuant `bits2` on `original` finds the right documents: 96 % of
  the f32 top-10 documents, and its first document is always one of the
  first 3 f32 documents.
- But with `always_ram: true` it costs 88 B per vector: about 103 GB of
  RAM for the production corpus (935k pages, about 10k PDFs). The RAM
  grows linearly with the pages.

The rerank stage reads the codes of only the about 140–200 candidate
pages of a query, about 110 KB each. So the codes can stay **on disk**
(`always_ram: false`), and the RAM cost goes to about zero. The cost
moves to the reads of a cold query.

**Question:** what does a cold rerank cost when the codes are on disk:
(a) when the reads come from the spinning disks, (b) when they come from
an NVMe L2ARC? And does a warm query (codes in the ARC) cost more CPU
than with `always_ram: true` (O3 in T4)?

Access times for scale [typical values]: RAM about 0.1 µs per random
read, NVMe about 20–100 µs, a spinning disk about 5–10 ms. A query
reads about 140–200 pages × 110 KB ≈ 15–22 MB [estimate].

## 2. Effect on the host

| Kind | What |
|---|---|
| **Changed: `tank`** | The cache device ADATA LEGEND 840 `2L422LAE14UP` (`nvme1n1`, 954 GB, 284 GB used) is removed from `tank` at 12:14 and added to `wdtest` as a cache device for part 2. After part 2 it goes back to `tank` (empty; it fills again from normal reads). `tank` keeps two cache devices. No data of `tank` changes; only L2ARC content is lost. |
| **Changed: `tq50k`** | `original` quantization → `{"turbo": {"bits": "bits2", "always_ram": false}}`, then back to `{"binary": {"always_ram": true}}`. Two full rebuilds. |
| **Changed: global ZFS parameters** (part 2 only) | `l2arc_noprefetch` 1 → 0, `l2arc_headroom` 8 → 0, `l2arc_mfuonly` 0 → 0, for the L2ARC fill; restored right after the fill. They apply to all pools while set. |
| **Restarted** | `qdrant-tq` 1 + 2 + 3 times (clean memory, cold runs), each with `zpool export/import wdtest`. |
| **Only read** | Production Qdrant gets no request. |

**Device choice.** SMART of the two ADATA cache devices of `tank`:

| Device | Media and data integrity errors | Available spare | Written | Power-on hours |
|---|---|---|---|---|
| `2L422LAE14UP` (used here) | **0** | 80 % | 362 GB | 594 |
| `2L442LA1A5YX` (stays on `tank`) | **804** | 93 % | 1.38 TB | 776 |

`2L442LA1A5YX` has 804 media errors. An L2ARC read is checksummed, so a
bad block gives a miss, not bad data, but the device should be watched
(the open ADATA SMART monitoring item).

## 3. Steps

Script: [`scripts/t4b_run.sh`](scripts/t4b_run.sh), with
`t4_bench.py` and `t2_patch.py` as in T4.

| Step | Who | What |
|---|---|---|
| 0 | Claude, by hand | SMART check; `zpool remove tank …2L422LAE14UP-part1` (12:14) |
| part1 | unit `tq-t4b1` | restart `qdrant-tq` (clean memory); PATCH bits2 `always_ram: false`; rebuild; warm measurement (K3, K2, perf: the same as T4); 2 cold K3 runs with no cache device on `wdtest` (reads from the WD disks) |
| 1→2 | Claude, by hand | `zpool add -n wdtest cache …` (dry run), then `zpool add wdtest cache …` |
| part2 | unit `tq-t4b2` | empty the ARC; set the 3 L2ARC parameters; `cat` the codes files once; wait until the ADATA holds ≥ 90 % of the codes; restore the parameters; 2 cold K3 runs (ARC empty, L2ARC full; the persistent L2ARC survives the export/import) |
| 2→3 | Claude, by hand | `zpool remove wdtest …`; `zpool add -n tank cache …`, then `zpool add tank cache …` |
| part3 | unit `tq-t4b3` | PATCH back to `{"binary": {"always_ram": true}}`; rebuild; baseline check |

A cold run = `docker stop`, `zpool export wdtest`, `zpool import`,
`docker start`, one K3 pass of the 50 queries at 1 client. The L2ARC
counters (`l2_hits`, `l2_read_bytes`, the read bytes of `nvme1n1`) are
logged before and after each cold run.

## 4. Results

### 4.1 Part 1: rebuild, warm, cold from the WD disks (12:14:39–13:49:14)

**Start:** restart of `qdrant-tq` at 12:15:14. Anonymous memory 5.71 GB
(T4 end: 12.34 GB; the restart freed the leftover heap of the
rebuilds, T4 §5.10).

**Rebuild:** PATCH `{"turbo": {"bits": "bits2", "always_ram": false}}`
at 12:15:14. GET shows `{"turbo": {"always_ram": false, "bits":
"bits2"}}`. Status yellow after 15 s, green after **5,116 s (1 h 25
min)**. Check P: PASS. Codes file `quantized.data` 5,537,419,624 B (the
same size as O3 in T4: `always_ram` changes where the codes are, not
their form).

**Memory** (`smaps_rollup` of `qdrant-tq`):

| Moment | Anonymous | File pages (mapped) |
|---|---|---|
| Start (binary `always_ram: true`, after restart) | 5.71 GB | 0.10 GB |
| After the rebuild (2-bit on disk) | **2.97 GB** | 0.10 GB |
| After the warm measurement | 2.65 GB | 1.26 GB |
| T4 O3 (2-bit `always_ram: true`), `numastat` after measurement | 8.56 GB total | — |

With the codes on disk, the anonymous memory falls by 2.7 GB: about
the 3.0 GB of binary codes that were in RAM before. The 2-bit codes are
now file pages: the kernel keeps the pages that queries touch (1.26 GB
after the warm runs) and can drop them under memory pressure.

**Warm** (the codes in ARC and page cache; O3 of T4, `always_ram: true`,
in brackets):

| Measure | O3d (on disk) | O3 (in RAM) |
|---|---|---|
| K3 top-1 vs G2, top-10 overlap | 0.80, 0.888 | 0.76, 0.898 |
| K3 1 / 8 / 16 clients | 8.75 / 57.3 / 89.5 q/s | 8.46 / 51.6 / — q/s |
| K3 p50 at 1 client | 0.112 s | 0.117 s |
| K2 top-1 = R, top-10 overlap with R | 0.76, 0.850 | 0.76, 0.852 |
| K2 1 / 8 / 16 clients | 3.13 / 20.7 / 35.9 q/s | 3.10 / 20.8 / 35.5 q/s |
| CPU per query (perf, 8 clients) | about 114 ms (5.85 CPUs, 2.12 GHz, IPC 2.62) | about 114 ms |
| Hot functions | VNNI `QuerySimd<4,2>` 54.9 %, `score_precomputed` 27.8 %, MaxSim loop 8.6 %, `dotprod_raw_best` 7.0 % | 54.0 / 28.0 / 9.1 / 7.3 % |

The quality differences (top-1 0.80 against 0.76) are 2 queries of 50,
inside the noise after a rebuild (T4 §5.3 point 7). **Warm, codes on
disk cost nothing:** the same speed, the same CPU, the same functions.

**Cold from the WD disks** (no cache device on `wdtest`; one K3 pass, 1
client, after `zpool export/import`):

| Run | top-1 vs G2 | top-10 overlap | p50 | p90 | Disk read | Per query |
|---|---|---|---|---|---|---|
| O3d-hdd-1 | 0.80 | 0.888 | **2.29 s** | 3.04 s | 1,195 MB | **23.9 MB** |
| O3d-hdd-2 | 0.82 | 0.888 | 2.34 s | 3.05 s | 1,199 MB | 24.0 MB |

The L2ARC counters did not change (no cache device on `wdtest`).

**What part 1 shows.**
1. **The RAM cost is gone.** The process holds 2.97 GB anonymous memory
   with the 2-bit codes on disk, against 5.71 GB with binary codes in
   RAM, and about 8.6 GB with 2-bit codes in RAM (T4 O3).
2. **The read volume is as estimated.** C has 144 pages per query (mean)
   × 110 KB = 15.9 MB of codes; the disks read 23.9 MB, so the read
   amplification is about 1.5 × (f32 rescore in T4: about 4 ×).
3. **But from spinning disks it is slow:** p50 2.3 s. That is about
   16 ms per candidate page, about one disk seek per page at 1 client
   [inference]. The f32 rescore of 20 pages (T4 O0 `rs2` cold) read 5 ×
   more data (126 MB) in half the time (1.07 s): it needs only about 20
   seeks, because each f32 page is 1.6 MB in one place. On spinning
   disks the number of seeks sets the time, not the bytes.
4. **The quality is not changed by the location of the codes** (cold
   and warm give the same top-1 and overlap).

Part 2 measures the same cold read from NVMe, where a random read takes
about 0.02–0.1 ms in place of about 5–10 ms.


### 4.2 Part 2: L2ARC fill, cold from NVMe (13:49:50–14:02:42)

**Cache device:** `zpool add -n wdtest cache …2L422LAE14UP-part1` (dry
run) showed the ADATA under `cache`; then `zpool add` at 13:49. No `-f`
was necessary, although the device still had the L2ARC label of `tank`
(`zdb -l`: state 4).

**Fill:** one `cat` pass of the codes file (5.53 GB allocated) at 13:50,
with `l2arc_noprefetch` 0, `l2arc_headroom` 0, `l2arc_mfuonly` 0. The
L2ARC on the ADATA grew at about 15 MB/s, then slower; it reached
5.00 GB at 14:00:45 (target 90 %), and the parameters went back to
1 / 8 / 0. After the export/import of the first cold run: 4.60 GB.
`l2_rebuild_success` 6 → 7, `l2_rebuild_bufs` +37,814: **the persistent
L2ARC came back after the import.**

**Cold from the L2ARC** (ARC of `wdtest` empty; one K3 pass, 1 client):

| Run | top-1 | top-10 overlap | p50 | p90 | From the L2ARC (ADATA) | From the WD disks | L2ARC hits / misses |
|---|---|---|---|---|---|---|---|
| O3d-hdd-1 (part 1, for comparison) | 0.80 | 0.888 | 2.29 s | 3.04 s | 0 | 1,195 MB | — |
| O3d-nvme-1 | 0.78 | 0.888 | **0.873 s** | 1.250 s | 835 MB | 338 MB | 6,395 / 2,598 |
| O3d-nvme-2 | 0.80 | 0.888 | 0.867 s | 1.168 s | 838 MB | 339 MB | 6,411 / 2,603 |

The read bytes of `nvme1n1` (`/proc/diskstats`) equal the `l2_read_bytes`
change, so all L2ARC reads came from the ADATA.

**What part 2 shows.**
1. **The fill was incomplete: 71 % of the reads hit the L2ARC** (by
   count and by bytes). 29 % went to the WD disks, and they set most of
   the time: p50 0.87 s.
2. **Why** [inference]: at each `qdrant-tq` start, about 0.98 GB came
   from the L2ARC before the first query (`l2_read_bytes` between the
   fill and the first cold run). That is about the size of the int8
   pooled codes (2 × 520 MB, `always_ram`, read at the start). With
   `l2arc_headroom` 0, the feed wrote those blocks too, so the 5.0 GB on
   the ADATA held about 4 GB of `original` codes: about 72 % of 5.53 GB,
   the same as the hit rate.
3. **The total read volume did not change** (1,173 MB against 1,195 MB
   in part 1). The L2ARC changes where the reads come from, not how
   many there are.
4. A rough split [estimate]: if the time of the 29 % misses is 29 % of
   the HDD p50 (0.66 s), the 71 % from NVMe took about 0.2 s. Part 2b
   measures this directly.

**Part 2b** repeats part 2 with read passes until the ADATA holds the
whole codes file (target 100 %, up to 8 passes of 3 min, stop when a
pass adds less than 100 MB), then 60 s for the last log blocks of the
persistent L2ARC.

### 4.3 Part 2b: two read passes (14:03:51–14:12:45)

**Fill:** target 100 % of the codes file (5.53 GB). Pass 1 (14:04):
the ADATA grew from about 4.6 GB to 5.45 GB; pass 2 (14:07): to 5.76 GB,
above the target, so the fill stopped. After the export/import: 5.33 GB
(`l2_rebuild_success` +1 at each import).

**Cold from the L2ARC:**

| Run | top-1 | top-10 overlap | p50 | p90 | From the L2ARC | From the WD disks | L2ARC hits / misses | Hit rate |
|---|---|---|---|---|---|---|---|---|
| O3d-nvmeb-1 | 0.80 | 0.888 | **0.579 s** | 0.803 s | 990 MB | 183 MB | 7,573 / 1,413 | 84 % |
| O3d-nvmeb-2 | 0.80 | 0.888 | 0.565 s | 0.803 s | 988 MB | 183 MB | 7,561 / 1,412 | 84 % |

**What part 2b shows.**
1. **Still 16 % misses.** The target was wrong: the ADATA also holds
   about 1 GB of int8 pooled codes (§4.2 point 2), so 5.76 GB on the
   ADATA is only about 4.7 GB of `original` codes, 85 % of 5.53 GB: the
   same as the hit rate.
2. **The p50 falls in a line with the HDD bytes.** Three points (HDD MB
   per pass, p50): (1,195, 2.29 s), (338, 0.87 s), (183, 0.57 s). A line
   through them gives about 1.7–1.9 ms per MB from the WD disks and
   **about 0.22–0.26 s at 0 MB** [extrapolation]: the cold p50 with all
   reads from NVMe. Part 2c measures it.
3. **Even the hits are not free** [extrapolation]: 0.22–0.26 s cold
   against 0.112 s warm, for about 150 L2ARC reads per query: about
   0.7–1 ms per 128 KB read. This is slower than a raw NVMe read
   (about 0.1–0.2 ms); the ZFS read path and the serial page faults of
   the `mmap` probably add the rest [inference].

**Part 2c** repeats the fill with target 130 % (7.19 GB on the ADATA).

### 4.4 Part 2c: fill target 130 % (14:14:10–14:25:38)

**Fill:** target 7.19 GB on the ADATA. Three passes: 5.77 → 5.93 →
6.07 → 6.17 GB; pass 3 added less than 100 MB, so the fill stopped. The
feed added only about 0.7 MB/s in the last passes; why the last blocks
do not reach the L2ARC is not known. After the import: 5.70 GB.

**Cold from the L2ARC:**

| Run | top-1 | top-10 overlap | p50 | p90 | From the L2ARC | From the WD disks | L2ARC hits / misses | Hit rate |
|---|---|---|---|---|---|---|---|---|
| O3d-nvmec-1 | 0.80 | 0.888 | **0.405 s** | 0.523 s | 1,067 MB | 103 MB | 8,166 / 800 | 91 % |
| O3d-nvmec-2 | 0.82 | 0.888 | 0.407 s | 0.550 s | 1,067 MB | 103 MB | 8,163 / 798 | 91 % |

**All cold runs: p50 against the MB read from the WD disks**
(8 runs; least-squares line, Python `statistics.linear_regression`):

| Fit | Time per MB from the WD disks | p50 at 0 MB (all from NVMe) |
|---|---|---|
| All 8 runs | 1.72 ms | **0.255 s** |
| The 6 runs with L2ARC | 1.96 ms | **0.208 s** |

So the cold p50 with all reads from the NVMe L2ARC is **about 0.2–0.25 s**
[extrapolation from 91 % hits; not measured at 100 %].

### 4.5 Cache device back on `tank` (14:26)

`zpool remove wdtest …2L422LAE14UP-part1`; `zpool add -n tank cache …`
(dry run: the ADATA under `cache`, after the Samsung and the other
ADATA); `zpool add tank cache …`. `tank` has 3 cache devices again; the
ADATA is empty (0 B) and fills from normal reads. `tank` was DEGRADED
before and after (bay 9, mirror-0), with no new errors.

### 4.6 Summary of the cold runs

| Where the 2-bit codes come from | Cold p50 | Cold p90 | `original` RAM |
|---|---|---|---|
| RAM (`always_ram: true`, T4 O3) | 0.117 s | — | about 103 GB on production |
| Disk, warm (ARC/page cache) | 0.112 s | — | optional cache |
| Disk, cold, 91 % from the NVMe L2ARC | 0.405 s | 0.52–0.55 s | about 0 |
| Disk, cold, 100 % from NVMe | **about 0.2–0.25 s** [extrapolation] | — | about 0 |
| Disk, cold, all from the WD disks | 2.29 s | 3.04 s | about 0 |
| For comparison: binary + f32 rescore of 20 pages, cold from the WD disks (T4 O0 `rs2`) | 1.07 s | 1.22 s | 56 GB |

All are K3 (the rerank of C alone) at 1 client, 50 queries, 1 segment.

**What T4b shows.**
1. **2-bit codes on disk remove the RAM cost** and change nothing when
   warm (speed, CPU, quality).
2. **The cold cost depends on the device, not on the bytes.** A query
   reads about 24 MB in about 150 reads of 128 KB. From spinning disks
   that is about 2.3 s; from the NVMe L2ARC about 0.2–0.25 s (about
   0.1–0.15 s more than warm).
3. **On production the read count should not grow with the segments**
   [inference]: the rerank reads the codes of the about 200 candidates
   only, wherever they are. That is different from the f32 rescore,
   which runs per segment (T4 §5.3 point 5). Not measured.
4. **The L2ARC must hold the codes before the queries.** A fill by a
   sequential read works, but not completely (91 % after 5 passes
   here). For production the 2-bit codes are about 103 GB; the 3 cache
   devices of `tank` have about 3.7 TB.

### 4.7 Part 3: back to binary (14:26:50–15:39:37)

PATCH `{"binary": {"always_ram": true}}` at 14:26:51. Status yellow
after 15 s, green after **4,366 s (1 h 13 min)**. Check P: PASS.
`settle`: 82.5G used. **Baseline check: PASS** (15:39:37).

End state: `tq50k` green, 2 segments, 150,261 indexed vectors;
`qdrant-tq` anonymous memory 6.55 GB (after a rebuild, as in T4
§5.10); `wdtest` has no cache device; `tank` has its 3 cache devices.

## 5. Open items

- Why the L2ARC fill stops at about 91 % (feed rate falls to about
  0.7 MB/s). Not investigated.
- The cold cost at more than 1 client, and on a collection with many
  segments.
- ADATA `2L442LA1A5YX` (on `tank`) has 804 media errors: add it to the
  ADATA SMART monitoring item.
