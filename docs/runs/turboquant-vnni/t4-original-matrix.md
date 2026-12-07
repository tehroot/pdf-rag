# T4: the `original` matrix (2026-12-04)

Plan section: "T4: the `original` matrix (Q3, Q7)" in
[`../../plans/turboquant-vnni-test-v1.md`](../../plans/turboquant-vnni-test-v1.md).
Host: C240 `vector-store`, `10.40.0.167`. Claude ran all commands. The
user approved T4 on 2026-12-03 ("keep going with T4").

State: **done.** 2026-12-04 00:20:49 to 10:22:44, `## end rc=0`, baseline
check PASS. Summary in §5.11. Logs and records in [`logs/`](logs/)
(`t4-2026-12-04.log`, `t4_results-2026-12-04.jsonl`, `t4_raw-2026-12-04.jsonl.gz`,
`t4_candidates-2026-12-04.json`, `t4_g2-2026-12-04.json`, `t4_patch-2026-12-04.jsonl`).

## 1. Purpose

T3 showed that the final answer loses most of its quality in the rerank
on the 1-bit `original`, not in the prefetch: the service top-1 agrees
with the exact reference R for only 0.58 of the queries, with every
pooled config (T3 §5.2, §5.3). T4 changes only the rerank stage.

- **Q3:** does TurboQuant on `original` give a better rerank than the
  binary copy, at the same RAM or a known RAM cost?
- **Q7 (A1):** does an 8-bit or 4-bit *query* on the same 1-bit pages
  raise the agreement, with no disk read and no RAM cost? What CPU time
  does it add?
- **New:** how much does an f32 rescore of the rerank (O0r) give, and
  how much does it cost cold? This is the "rescore on the rerank" form
  of the user's question in T3 about where the rescore is worth its
  disk reads.
- **T2 7a check:** does a `query_encoding` change rebuild the segment
  (F13)? T2 recorded no rebuild; the second reading of the source says
  that the rebuild probably ran hidden by the error status
  ([t2-test-collection.md](t2-test-collection.md) §5a). O5 and O6 time
  it directly.

Decision values of the plan (proposed; the user sets them): adopt a
config only if top-1 agreement is clearly above 0.54 (for example 0.80
or more), the rerank p50 stays at or below 0.05 s warm, and the RAM size
fits with the ingest JVM running.

## 2. Effect on the host

| Kind | What |
|---|---|
| **Changed** | `tq50k` config: the quantization of `original` changes 6 times (O5, O6, O1–O4), then back to the exact baseline text `{"binary": {"always_ram": true}}`. Each change is a full rebuild of the 82 GB segment on `wdtest`. |
| **Restarted** | `qdrant-tq` 4 times for the cold runs. Each time: `docker stop`, `zpool export wdtest`, `zpool import wdtest`, `docker start`, `memory.swap.max=0` again. The export empties the ARC and page cache of pool `wdtest` only. |
| **Only read** | Nothing in production. Production Qdrant gets no request from T4. `tank` gets no I/O. |
| **Load** | 7 rebuilds (about 1–2 h each), the query load of `t4_bench.py` (up to 16 clients), and the G2 and cold runs, which read f32 `original` rows from the `wdtest` disks. |

RAM: the TurboQuant codes of `original` on the test collection are
about 1× (bits1) to 4× (bits4) the 3.0 GB binary codes [estimate from
the plan's production sizes]. The host had 152 GB available on
2026-12-03 18:00.

## 3. Concepts

### 3.1 The configs

The pooled vectors stay at P0 (int8, collection level) for all of T4.

| ID | `original` quantization | Rerank params | Rebuild |
|---|---|---|---|
| O0 | binary 1 bit (production) | `rescore: false` | none (the state after T3) |
| O0r | binary 1 bit | `rescore: true`, oversampling 1, 2, 5, 20 (`rs1` … `rs20`) | none (request parameter) |
| O5 | binary 1 bit, `query_encoding: scalar8bits` | `rescore: false` | full |
| O6 | binary 1 bit, `query_encoding: scalar4bits` | `rescore: false` | full |
| O1 | TurboQuant `bits1` | `rescore: false` | full |
| O2 | TurboQuant `bits1_5` | `rescore: false` | full |
| O3 | TurboQuant `bits2` | `rescore: false` | full |
| O4 | TurboQuant `bits4` | `rescore: false` | full |

O5 and O6 run first. They have no RAM cost (the same 1-bit page codes),
so they are the production candidates.

**O0r on one segment against 18.** With `rescore: true` and limit 10,
each segment rescores its own binary top 10 × oversampling from f32.
Production has 18 segments, so `rs1` there rescores up to 180 pages.
The test collection has 1 segment, so `rs1` rescores 10, `rs2` 20, `rs5`
50, and `rs20` all of C. `rs20` must equal G2: a check of the method.

### 3.2 The candidate set C and the rerank truth G2

For each query, C is the union of the P0 `rs2` prefetch results that
T3 recorded: `pooled_rows` top 100 plus `pooled_cols` top 100
(`t3_raw.jsonl`). The two lists overlap, so |C| is 100–200 (148 for the
first query). These are the pages that the production rerank gets.
Every config ranks the same C, so a difference between configs is the
rerank alone.

G2 is the f32 MaxSim rank of C: a query on `original` with the filter
`has_id: C`, `limit` |C|, `exact: true` and `quantization.ignore: true`.
This is the plan's fallback G2, because T2a (the export) did not run.

### 3.3 The query kinds and the measures

| Kind | What | Measures |
|---|---|---|
| K3 | the rerank alone: `original`, filter `has_id: C`, limit 10. `original` has `hnsw m = 0`, so this is a plain scan of C, the same as the rerank stage of the service query. | top-1, top-5 overlap, top-10 overlap against G2; score ties in the top 10; p50/p90/p99 and q/s at 1, 8, 16 clients |
| K2 | the service shape of T3: both prefetches with P0 `rs2`, rerank `rescore: false` | top-1 and top-10 overlap against R and against T3 P0 `rs2`; q/s at 1, 8, 16 clients |

**Score ties.** The 1-bit score of one token pair is 320 − 2h (B3), so a
page score is an even integer. The test query on 2026-12-03 gave
2644, 2616, 2578, … for the top 10. Ties are frequent, and a tie puts
the order to chance. An 8-bit or 4-bit query (B4) gives finer scores.
The mean number of ties in the top 10 is thus also the check that O5 and
O6 really encode the query with more bits.

**Cold runs (O0 only).** After an export and import of `wdtest`, one K3
pass at 1 client for `nors`, `rs1`, `rs2` and `rs5`. The disk read per
query shows the cost of the f32 rescore of the rerank. `wdtest` has no
L2ARC, so the latencies are not production values (T3 §2).

**perf.** For each config, `perf stat` under 20 s of 8-client K3 load
(CPU time per query = task-clock ÷ queries), and `perf record` with
`nors`: the hot function shows the kernel (SSE popcount for O0; the SSE
bit-plane kernel for O5 and O6, F15; the TurboQuant kernel for O1–O4).
For O0 also `perf stat` with `rs2`.

**Memory.** `numastat -p` and `/proc/<pid>/smaps_rollup` (anonymous
against file pages) of `qdrant-tq` at each config. This also answers the
T3 open item: why the process memory fell from 16.96 GB (P0) to 5.12 GB
(P1).

## 4. Steps

Script `scripts/t4_run.sh` (unit `tq-t4`), with `scripts/t4_bench.py`
and `scripts/t2_patch.py` (the PATCH and the rebuild watch of T2/T3).
Log: `~/tq-t2/results-2026-12-04/t4.log`. Records: `t4_results.jsonl`,
`t4_raw.jsonl`, `t4_candidates.json`, `t4_g2.json`.

1. Wait until unit `tq-t3` has ended. Stop if `t3.log` does not end with
   `## end rc=0`.
2. Record the conditions and the state.
3. G2: write C and compute G2 (about 50 f32 reads of 100–200 pages).
4. O0: K3 with `nors`, `rs1`, `rs2`, `rs5`, `rs20`; K2; perf with
   `nors` and `rs2`.
5. Cold: 4 × (restart with an empty cache, one K3 pass). Then wait for
   `green` (a restart leaves the status `grey` until an update; an empty
   `PATCH {"optimizers_config": {}}` is the trigger).
6. O5, O6, O1, O2, O3, O4: PATCH `original` (`t2_patch.py`: records the
   rebuild time and check P), wait until ZFS has freed the old segment,
   measure with `nors`, perf.
7. Back to `{"binary": {"always_ram": true}}`, then the baseline check
   against the config after T2 part 1.

Check before the start (2026-12-03, during T3, one query, a few pages
read): the K3 shape works; |C| = 148 for query 1; the binary scores are
even integers; the exact scores are fractional (11.51, 11.21, …).

## 5. Results

### Conditions at the start (00:20:49)

The same as T3 (T3 §4): image digest `b7b0444c…`, kernel
6.12.118+deb13-amd64, governor `powersave`, `no_turbo` 0, swappiness 1,
`qdrant-tq` `swap.max` 0. `tank` DEGRADED (bay 9), no data errors.
`tq50k` green, 2 segments, 150,261 indexed vectors. `qdrant-tq` memory:
`smaps_rollup` Rss 5.21 GB, anonymous 5.16 GB, file pages 0.05 GB.

### 5.1 The candidate sets C and G2 (00:20:50–00:23:56)

| Item | Value |
|---|---|
| \|C\| per query | min 130, mean 144.1, max 160 |
| Time per query (1 client) | p50 3.73 s, p90 4.94 s, max 5.84 s |
| Disk read | 21,879 MB for 50 queries: 438 MB per query |
| Check | every query returned \|C\| points: PASS |

**Read amplification.** One page of f32 `original` is about 1.6 MB
(1,255 tokens × 320 × 4 B, T0). 144 pages are thus about 230 MB, but
the disks delivered 438 MB per query: about 1.9 ×. `wdtest/qdrant-tq`
has `recordsize` 128K and ZFS prefetch on. The cause of the extra reads
is not measured.

**Memory after G2:** `Pss_File` 8.17 GB (was 0.05 GB), anonymous 5.19
GB. The f32 reads of G2 stay in the process as file pages of the
`original` mmap. **This closes the T3 open item** (T3 §7): the 16.96 GB
of the first P0 measurement in T3 was f32 file pages from the
reference R, not quantized data. `numastat -p` counts these file pages
as "Private" (13.74 GB at O0 below).

### 5.2 O0: binary 1 bit (production), with O0r (00:23:56–00:31:25)

No rebuild. Quantized files: `original` 3,020,811,627 B; `pooled_rows`
and `pooled_cols` 519,703,054 B each (the int8 of P0).

**K3 quality against G2** (warm, 1 client; the rerank of C alone):

| Variant | Pages rescored from f32 | top-1 | top-5 overlap | top-10 overlap | Ties in top 10 (mean) |
|---|---|---|---|---|---|
| **nors** (production) | 0 | **0.60** | **0.736** | **0.736** | 0.90 |
| rs1 | 10 | 0.94 | 0.904 | 0.740 | 0.48 |
| **rs2** | 20 | **1.00** | **0.984** | **0.936** | 0.46 |
| rs5 | 50 | 0.98 | 1.000 | 0.992 | 0.48 |
| rs20 | all of C | 1.00 | 1.000 | 0.996 | 0.48 |

**K3 speed** (warm; 3 passes of the 50 queries; q/s and p50 / p99 in s):

| Variant | 1 client | 8 clients | 16 clients |
|---|---|---|---|
| **nors** | 15.55 q/s, 0.065 / 0.080 | 68.2 q/s, 0.113 / 0.180 | 101.4 q/s, 0.137 / 0.274 |
| rs1 | 12.21 q/s, 0.081 / 0.096 | 67.3 q/s, 0.110 / 0.193 | 86.7 q/s, 0.164 / 0.277 |
| **rs2** | 10.68 q/s, 0.093 / 0.111 | 68.4 q/s, 0.111 / 0.168 | 85.3 q/s, 0.166 / 0.309 |
| rs5 | 7.51 q/s, 0.131 / 0.155 | 49.9 q/s, 0.149 / 0.225 | 79.0 q/s, 0.182 / 0.258 |
| rs20 | 4.00 q/s, 0.244 / 0.302 | 29.5 q/s, 0.256 / 0.376 | 50.5 q/s, 0.292 / 0.411 |

Disk reads in all warm passes: 0 MB.

**K2, the service shape** (prefetch P0 `rs2`, rerank `nors`; the same
config as T3 P0 `rs2`):

| Measure | Value |
|---|---|
| top-1 = R, top-10 overlap with R | 0.62, 0.716 (T3 P0 rs2: 0.58, 0.716) |
| top-1 = T3 P0 rs2, top-10 overlap with T3 P0 rs2 | **0.94, 0.968** |
| 1 / 8 / 16 clients | 3.87 / 24.5 / 33.3 q/s (T3 P0 rs2: 3.78 / 26.7 / 39.9) |
| Warm pass p50 | 2.39 s: the pooled f32 pages for the prefetch rescore were not in the cache after G2; the measured passes then had 0 MB disk |

**perf, 8-client K3 load:**

| Variant | Queries in 45 s | CPUs used | Clock | IPC | CPU time per query |
|---|---|---|---|---|---|
| nors | 3,200 (71.1 q/s) | 4.28 | 2.02 GHz | 3.41 | about 60 ms |
| rs2 | 2,650 (58.9 q/s) | 5.10 | 2.13 GHz | 2.60 | about 87 ms |

CPU time per query = task-clock ÷ (q/s × 20 s). The warm f32 rescore of
20 pages adds about 27 ms of CPU per query.

Hot functions with `nors` (`perf record`, 10 s):

| Share | Function |
|---|---|
| 49.0 % | `QuantizedMultivectorStorage<EncodedVectorsBin> … score_point_max_similarity` (42.2 + 6.8) |
| **30.7 %** | `impl_xor_popcnt_sse_uint128`: XOR + popcount, **SSE** |
| 17.5 % | `encoded_vectors_binary … xor_popcnt` (wrapper) |

The kernel is the SSE popcount (the expected O0 kernel, §3.3). The
MaxSim loop and the wrapper take 66.5 %, the kernel 30.7 %.

**Memory:** `numastat -p` 13.74 GB private (12.35 GB on node 0); this
includes 8.17 GB of f32 file pages from G2 (§5.1).

### 5.3 O0 cold (00:31:25–00:36:34)

Before each run: `docker stop`, `zpool export wdtest`, `zpool import`,
`docker start`. ARC size after each restart: 6.77 GB (the ARC of the
other pools; `wdtest` data is gone). One K3 pass, 1 client.

| Variant | top-1 vs G2 | top-10 overlap | p50 | p90 | Disk read per query |
|---|---|---|---|---|---|
| nors | 0.58 | 0.734 | 0.062 s | 0.076 s | 0 MB |
| rs1 | 0.94 | 0.736 | 0.576 s | 0.668 s | 67.4 MB |
| rs2 | 0.98 | 0.932 | 1.065 s | 1.224 s | 125.7 MB |
| rs5 | 0.98 | 0.996 | 2.205 s | 2.710 s | 268.5 MB |

Status after the 4 restarts: `green` (no trigger needed this time).
`smaps_rollup` after the cold runs: anonymous 5.51 GB, file pages
3.60 GB.

**What O0 shows.**
1. **The production rerank gets the f32 top-1 for only 30 of 50
   queries** (0.60), and 74 % of the f32 top 10. This is the rerank
   loss that T3 saw against R (0.58), now measured on the rerank alone.
2. **A small f32 rescore of the rerank removes almost all of the
   loss.** `rs2` (20 pages from f32): top-1 1.00, top-10 overlap 0.936.
   `rs5` (50 pages): top-10 overlap 0.992. The binary order is poor,
   but the true top 10 is almost always in the binary top 20–50.
3. **Warm, this costs little.** `rs2` p50 0.093 s against 0.065 s at
   1 client, and the same q/s at 8 clients (68.4 against 68.2). About
   27 ms CPU per query.
4. **Cold, it costs disk reads.** `rs2` reads 126 MB per query and
   takes 1.07 s p50 on `wdtest`; `rs5` 269 MB and 2.2 s. 20 pages of
   f32 are about 32 MB, so the read amplification is about 4 × (G2:
   1.9 ×). The cause is not measured (record size 128K, ZFS prefetch,
   or the layout of the multivector storage).
5. **On production the numbers change** [inference from §3.1]. The
   rescore runs per segment. With 18 segments and 200 candidates (about
   11 per segment), `rs1` and `rs2` would rescore almost all 200
   candidates: nearly G2 quality, but about 200 × 1.6 MB = 320 MB of
   f32 reads per cold query. That is the cost of R in T3 (6.1 s p50 on
   `wdtest`). The production cost of a rerank rescore is thus closer to
   `rs20` here than to `rs2`. A test on a collection with 18 segments
   is necessary before a decision.
6. **Ties: 0.90 per query with the binary score, 0.46–0.48 with f32
   scores.** f32 scores should almost never be equal, so the 0.46–0.48
   are probably identical pages (the corpus has duplicate PDFs,
   CLAUDE.md "dup audit") [inference]. The binary score adds about 0.4
   ties per query. This also explains why `rs20` gives top-10 overlap
   0.996 and not 1: equal scores can come in a different order. The
   `rs20` check against G2 thus passes (up to ties).
7. **The same config gives a different service answer after a
   rebuild.** K2 with the T3 P0 `rs2` config agrees with the T3 P0
   `rs2` answer for top-1 in 47 of 50 queries (0.94) and top-10 overlap
   0.968. Between the two runs, T3 rebuilt the pooled HNSW graph 5
   times. This is the noise floor of the service answer for one
   config: T3 P1 (0.94, 0.974) is inside it.
8. **The plan's speed value for Q3 is not met by production itself.**
   The value is "rerank p50 at or below 0.05 s warm"; O0 `nors` has
   0.065 s at 1 client on this host. The user must set this value
   again, for example relative to O0.
9. **`query_encoding` change starts a rebuild.** At 00:36:50, 15 s
   after the O5 PATCH, the status was `yellow` (T2 step 7a did not show
   this, because the status was `red` then). The rebuild time comes in
   §5.4.

### 5.4 O5: binary, `query_encoding: scalar8bits` (00:36:35–02:04:15)

**Rebuild:** PATCH at 00:36:35 (`{"binary": {"always_ram": true,
"query_encoding": "scalar8bits"}}`). Status yellow after 15 s, green
after **4,891 s (1 h 22 min)**. Check P: PASS. `settle`: 82.5G used.
A change of `query_encoding` alone is thus a full rebuild of the
segment (F13 confirmed; T2 open item 7a closed).

**Quantized files:** `original` 3,020,836,256 B (O0: 3,020,811,627 B;
+24,629 B). The page codes stay 1 bit; only the query is encoded with
more bits. `pooled_*` unchanged (519,703,054 B).

**K3 quality against G2** (warm, 1 client; O0 `nors` and O0 `rs2` in
brackets):

| top-1 | top-5 overlap | top-10 overlap | Ties in top 10 (mean) |
|---|---|---|---|
| **0.64** (0.60 / 1.00) | **0.788** (0.736 / 0.984) | **0.756** (0.736 / 0.936) | **0.48** (0.90 / 0.46) |

**K3 speed** (warm; change against O0 `nors` in brackets):

| 1 client | 8 clients | 16 clients |
|---|---|---|
| 3.21 q/s, 0.302 / 0.388 s (−79 %) | 25.0 q/s, 0.301 / 0.410 s (−63 %) | 45.9 q/s, 0.321 / 0.433 s (−55 %) |

**K2, the service shape** (prefetch P0 `rs2`, rerank `nors`):

| Measure | O5 | O0 |
|---|---|---|
| top-1 = R, top-10 overlap with R | 0.64, 0.732 | 0.62, 0.716 |
| top-1 = T3 P0 rs2, top-10 overlap with T3 P0 rs2 | **0.72, 0.790** | 0.94, 0.968 |
| 1 / 8 / 16 clients | 1.96 / 14.9 / 24.8 q/s | 3.87 / 24.5 / 33.3 q/s |
| p50 at 1 client | 0.504 s | 0.254 s |

The K2 warm pass had p50 2.73 s. The rebuild writes the whole segment
again, also the pooled f32 files, so their pages were not in the cache.
The measured passes then had 0 MB disk.

**perf, 8-client K3 load** (O0 `nors` in brackets):

| Queries in 45 s | CPUs used | Clock | IPC | CPU time per query |
|---|---|---|---|---|
| 1,050 (3,200) | 6.84 (4.28) | 2.65 GHz (2.02) | 2.00 (3.41) | about 293 ms (60 ms) |

Hot functions with `nors`:

| Share | Function |
|---|---|
| **85.7 %** | `impl_xor_popcnt_scalar8_sse_u8`: the 8-bit query against 1-bit pages, **SSE** (F15) |
| 13.7 % | `QuantizedMultivectorStorage<EncodedVectorsBin> … score_point_max_similarity` (13.3 + 0.5) |

**Memory:** `smaps_rollup` just after the rebuild: anonymous 9.42 GB,
file pages 0.10 GB. `numastat -p` after the measurements: 6.17 GB
private. The extra anonymous memory after the rebuild is temporary;
the codes are the same size as O0.

**What O5 shows.**
1. **The 8-bit query is active.** The kernel changed to
   `impl_xor_popcnt_scalar8_sse_u8`, and the ties fell from 0.90 to
   0.48: the level of the f32 scores (duplicate pages, §5.2 point 6).
2. **It gives almost no quality.** top-1 0.64 against 0.60 (2 queries
   of 50), top-10 overlap 0.756 against 0.736. The 1-bit page codes,
   not the 1-bit query, cause most of the rerank loss.
3. **It changes the service answer, but not toward R.** Against the
   production answer: top-1 0.72 and top-10 overlap 0.79, far below the
   noise floor (0.94, 0.968). Against R: 0.64 and 0.732, against 0.62
   and 0.716 for O0. The new answer is different, not better.
4. **It is 4.6 × slower in the rerank.** About 293 ms CPU per query
   against 60 ms. The service query at 8 clients falls to 0.61 × O0.
   The clock is higher (2.65 GHz, SSE only), but the IPC falls to 2.00.
   The kernel does 8 bit-planes per token pair (T1: 166 ns per call
   hot).
5. **Against O0 `rs2` it loses on every warm measure.** `rs2` gives
   top-1 1.00 and top-10 overlap 0.936 at 0.093 s p50; O5 gives 0.64
   and 0.756 at 0.302 s. O5 has one advantage: 0 MB disk cold. But O0
   `rs1` cold (0.58 s, top-1 0.94) is still a better trade on `wdtest`.
6. **Q7 answer for 8 bits: no.** O5 is not a candidate. O6 (4 bits)
   follows; a smaller gain is expected.

### 5.5 O6: binary, `query_encoding: scalar4bits` (02:04:16–03:31:13)

**Rebuild:** PATCH at 02:04:16. Status yellow after 15 s, green after
**4,876 s (1 h 21 min)**, the same as O5 (4,891 s). Check P: PASS.
`settle`: 82.5G used.

**Quantized files:** `original` 3,020,836,256 B, the same as O5.

**K3 quality against G2** (warm, 1 client; O0 `nors` / O5 in
brackets):

| top-1 | top-5 overlap | top-10 overlap | Ties in top 10 (mean) |
|---|---|---|---|
| **0.66** (0.60 / 0.64) | **0.776** (0.736 / 0.788) | **0.766** (0.736 / 0.756) | **0.52** (0.90 / 0.48) |

**K3 speed** (warm; change against O0 `nors` in brackets):

| 1 client | 8 clients | 16 clients |
|---|---|---|
| 5.14 q/s, 0.192 / 0.243 s (−67 %) | 37.6 q/s, 0.201 / 0.282 s (−45 %) | 63.9 q/s, 0.226 / 0.351 s (−37 %) |

**K2, the service shape** (prefetch P0 `rs2`, rerank `nors`):

| Measure | O6 | O5 | O0 |
|---|---|---|---|
| top-1 = R, top-10 overlap with R | 0.64, 0.746 | 0.64, 0.732 | 0.62, 0.716 |
| top-1 = T3 P0 rs2, top-10 overlap with T3 P0 rs2 | **0.72, 0.796** | 0.72, 0.790 | 0.94, 0.968 |
| 1 / 8 / 16 clients | 2.52 / 18.9 / 28.6 q/s | 1.96 / 14.9 / 24.8 | 3.87 / 24.5 / 33.3 |
| p50 at 1 client | 0.391 s | 0.504 s | 0.254 s |

The K2 warm pass had p50 3.07 s (pooled f32 pages not in the cache
after the rebuild, as in O5).

**perf, 8-client K3 load** (O0 `nors` / O5 in brackets):

| Queries in 45 s | CPUs used | Clock | IPC | CPU time per query |
|---|---|---|---|---|
| 1,550 (3,200 / 1,050) | 6.43 (4.28 / 6.84) | 2.56 GHz (2.02 / 2.65) | 2.02 (3.41 / 2.00) | about 187 ms (60 / 293) |

Hot functions with `nors`:

| Share | Function |
|---|---|
| **76.1 %** | `impl_xor_popcnt_scalar4_sse_u8`: the 4-bit query against 1-bit pages, **SSE** |
| 23.0 % | `QuantizedMultivectorStorage<EncodedVectorsBin> … score_point_max_similarity` (22.1 + 0.9) |

**Memory:** `smaps_rollup` just after the rebuild: anonymous 5.49 GB,
file pages 0.10 GB (no temporary rise this time, O5: 9.42 GB).
`numastat -p` after the measurements: 6.22 GB, 4.15 GB of it on
node 1.

**What O6 shows.**
1. **The 4-bit query is active:** kernel
   `impl_xor_popcnt_scalar4_sse_u8`, ties 0.52.
2. **Its quality is the same as O5, inside the noise.** top-1 0.66
   against 0.64 and 0.60. 4 bits of query hold all that 8 bits give
   here, and both give only 2–3 queries of 50 above O0.
3. **It is faster than O5 but still 3.1 × the CPU of O0** (187 ms
   against 60 ms per query; 4 bit-planes against 8).
4. **The service answer moves away from production as in O5** (0.72,
   0.796), and toward R by only 0.02–0.03 of top-10 overlap.

**Q7, final answer (O5 and O6).** An asymmetric query on the same
1-bit pages does not help this corpus. The gain is +0.04 to +0.06 of
top-1 against G2, inside the noise of 50 queries. It costs 3–5 × the
rerank CPU. O0 `rs2` (an f32 rescore of 20 pages) gives top-1 1.00
for 1.5 × the CPU when warm. The loss is in the 1-bit page codes. A
better rerank must use more bits per page (O1–O4, next) or the f32
pages (O0r).

### 5.6 O1: TurboQuant `bits1` (03:31:14–04:50:54)

**Rebuild:** PATCH at 03:31:14 (`{"turbo": {"bits": "bits1",
"always_ram": true}}`). Status yellow after 15 s, green after **4,471 s
(1 h 15 min)**. Check P: PASS. `settle`: 82.5G used.

**Quantized files:** `original` 3,020,818,564 B (O0 binary:
3,020,811,627 B). TurboQuant 1 bit has the same size as the binary
codes: **no RAM cost**.

**K3 quality against G2** (warm, 1 client; O0 `nors` / O6 in
brackets):

| top-1 | top-5 overlap | top-10 overlap | Ties in top 10 (mean) |
|---|---|---|---|
| **0.70** (0.60 / 0.66) | **0.740** (0.736 / 0.776) | **0.790** (0.736 / 0.766) | **0.46** (0.90 / 0.52) |

**K3 speed** (warm; change against O0 `nors` in brackets):

| 1 client | 8 clients | 16 clients |
|---|---|---|
| 8.89 q/s, 0.111 / 0.138 s (−43 %) | 58.5 q/s, 0.126 / 0.204 s (−14 %) | 80.5 q/s, 0.177 / 0.307 s (−21 %) |

**K2, the service shape** (prefetch P0 `rs2`, rerank `nors`):

| Measure | O1 | O0 |
|---|---|---|
| top-1 = R, top-10 overlap with R | **0.70, 0.756** | 0.62, 0.716 |
| top-1 = T3 P0 rs2, top-10 overlap with T3 P0 rs2 | 0.58, 0.670 | 0.94, 0.968 |
| 1 / 8 / 16 clients | 3.18 / 22.0 / 35.2 q/s | 3.87 / 24.5 / 33.3 q/s |
| p50 at 1 client | 0.309 s | 0.254 s |

The K2 warm pass had p50 3.10 s (pooled f32 pages not in the cache
after the rebuild).

**perf, 8-client K3 load** (O0 `nors` in brackets):

| Queries in 45 s | CPUs used | Clock | IPC | CPU time per query |
|---|---|---|---|---|
| 2,400 (3,200) | 5.68 (4.28) | 2.10 GHz (2.02) | 2.56 (3.41) | about 106 ms (60) |

Hot functions with `nors`:

| Share | Function |
|---|---|
| **51.7 %** | `turboquant::simd::query … QuerySimd<8, 2> … dotprod_raw_avx512_vnni` |
| 30.6 % | `TurboQuantizer::score_precomputed` |
| 9.6 % | `QuantizedMultivectorStorage<EncodedVectorsTQ> … score_point_max_similarity` |
| 6.4 % | `turboquant::simd::query … dotprod_raw_best` |

The same kernel variant as P4 in T3 (bits1 on the pooled vectors).

**Memory:** `smaps_rollup` after the rebuild: anonymous 5.47 GB, file
pages 0.10 GB. `numastat -p` after the measurements: 6.20 GB.

**What O1 shows.**
1. **TurboQuant 1 bit is a better 1-bit code than binary.** At the same
   size: top-1 against G2 0.70 against 0.60, top-10 overlap 0.790
   against 0.736. In the service shape: top-1 = R 0.70 against 0.62,
   overlap with R 0.756 against 0.716. This is the first config that
   moves the service answer toward R by more than the noise (4 queries
   at top-1, and +0.04 overlap in both K2 and K3).
   [Inference: the random rotation of TurboQuant spreads the
   information over all bits; the sign bits of raw dimensions do not.]
2. **The service answer changes a lot:** top-1 = production for only
   29 of 50 queries (0.58), top-10 overlap 0.67. It moves toward R, but
   a change of this size needs a relevance check before production, not
   only agreement with R.
3. **Cost: 1.8 × the CPU of the binary rerank** (106 ms against 60 ms
   per query). The service query at 8 clients is 0.90 × O0.
4. **Against O0 `rs2` it loses when warm** (0.70 / 0.79 against
   1.00 / 0.936, and 106 ms against 87 ms CPU). Its advantage is that it
   reads nothing from disk. On production, an `rs2` rerank on 18
   segments probably reads about 320 MB per cold query (§5.3 point 5).
5. **Against the plan's decision values:** top-1 0.70 is above 0.54
   but below the example value 0.80. The rerank p50 (0.111 s) is above
   0.05 s, as is O0 (0.065 s). It fits in RAM (no extra RAM). So O1 is a
   candidate only if the user sets 0.70 as sufficient.

### 5.7 O2: TurboQuant `bits1_5` (04:50:54–06:10:56)

**Rebuild:** PATCH at 04:50:54. Status yellow after 15 s, green after
**4,636 s (1 h 17 min)**. Check P: PASS. `settle`: 83.7G used (+1.2G).

**Quantized files:** `original` 4,279,326,465 B: **1.417 × the binary
codes** (+1.26 GB on the test collection). On production (binary
`original` about 56 GB: 1,173,656,993 tokens × 48 B, T0) this is about
80 GB, so **about +24 GB of RAM** [estimate].

**K3 quality against G2** (warm, 1 client; O0 `nors` / O1 in
brackets):

| top-1 | top-5 overlap | top-10 overlap | Ties in top 10 (mean) |
|---|---|---|---|
| **0.66** (0.60 / 0.70) | **0.796** (0.736 / 0.740) | **0.822** (0.736 / 0.790) | **0.40** (0.90 / 0.46) |

**K3 speed** (warm; change against O0 `nors` in brackets):

| 1 client | 8 clients | 16 clients |
|---|---|---|
| 8.96 q/s, 0.110 / 0.141 s (−42 %) | 53.0 q/s, 0.145 / 0.217 s (−22 %) | 80.8 q/s, 0.178 / 0.316 s (−20 %) |

**K2, the service shape** (prefetch P0 `rs2`, rerank `nors`):

| Measure | O2 | O1 | O0 |
|---|---|---|---|
| top-1 = R, top-10 overlap with R | **0.66, 0.790** | 0.70, 0.756 | 0.62, 0.716 |
| top-1 = T3 P0 rs2, top-10 overlap with T3 P0 rs2 | 0.52, 0.672 | 0.58, 0.670 | 0.94, 0.968 |
| 1 / 8 / 16 clients | 3.19 / 21.4 / 32.3 q/s | 3.18 / 22.0 / 35.2 | 3.87 / 24.5 / 33.3 |
| p50 at 1 client | 0.308 s | 0.309 s | 0.254 s |

**perf, 8-client K3 load** (O1 in brackets):

| Queries in 45 s | CPUs used | Clock | IPC | CPU time per query |
|---|---|---|---|---|
| 2,350 (2,400) | 5.61 (5.68) | 2.11 GHz (2.10) | 2.54 (2.56) | about 108 ms (106) |

Hot functions with `nors`: `dotprod_raw_avx512_vnni` (`QuerySimd<8,
2>`) 51.0 %, `score_precomputed` 30.8 %, TurboQuant MaxSim loop 9.8 %,
`dotprod_raw_best` 6.7 %: the same as O1.

**Memory:** `smaps_rollup` after the rebuild: anonymous 6.69 GB (O1:
5.47 GB; +1.22 GB, the size of the larger codes). `numastat -p` after
the measurements: 7.37 GB.

**What O2 shows.**
1. **The top 10 improves again; top-1 does not.** top-10 overlap with
   G2 0.822 (O1 0.790, O0 0.736); with R in the service shape 0.790
   (O1 0.756). top-1 0.66 against 0.70 for O1: 2 queries of 50, noise.
2. **The CPU cost is the same as O1** (108 ms against 106 ms per
   query): bits1 and bits1_5 use the same kernel variant (as in T3).
   The extra half bit is free in CPU, but not in RAM.
3. **RAM cost: about +24 GB on production** [estimate]. With the ingest
   JVM (`-Xmx48g`) this is a RAM decision for the user.
4. **Against O0 `rs2`** (warm 1.00 / 0.936) O2 still loses. Against
   the plan's example value (top-1 0.80) it fails.

### 5.8 O3: TurboQuant `bits2` (06:10:56–07:34:27)

**Rebuild:** PATCH at 06:10:56. Status yellow after 15 s, green after
**4,786 s (1 h 20 min)**. Check P: PASS. `settle`: 91.8G used.

**Quantized files:** `original` 5,537,827,513 B: **1.833 × the binary
codes** (+2.52 GB on the test collection). On production about 103 GB
in place of 56 GB, so **about +47 GB of RAM** [estimate, as in §5.7].

**K3 quality against G2** (warm, 1 client; O0 `nors` / O2 in
brackets):

| top-1 | top-5 overlap | top-10 overlap | Ties in top 10 (mean) |
|---|---|---|---|
| **0.76** (0.60 / 0.66) | **0.896** (0.736 / 0.796) | **0.898** (0.736 / 0.822) | **0.42** (0.90 / 0.40) |

**K3 speed** (warm; change against O0 `nors` in brackets):

| 1 client | 8 clients | 16 clients |
|---|---|---|
| 8.46 q/s, 0.117 / 0.150 s (−46 %) | 51.6 q/s, 0.151 / 0.207 s (−24 %) | 78.1 q/s, 0.178 / 0.340 s (−23 %) |

**K2, the service shape** (prefetch P0 `rs2`, rerank `nors`):

| Measure | O3 | O2 | O0 |
|---|---|---|---|
| top-1 = R, top-10 overlap with R | **0.76, 0.852** | 0.66, 0.790 | 0.62, 0.716 |
| top-1 = T3 P0 rs2, top-10 overlap with T3 P0 rs2 | 0.56, 0.726 | 0.52, 0.672 | 0.94, 0.968 |
| 1 / 8 / 16 clients | 3.10 / 20.8 / 35.5 q/s | 3.19 / 21.4 / 32.3 | 3.87 / 24.5 / 33.3 |
| p50 at 1 client | 0.316 s | 0.308 s | 0.254 s |

**perf, 8-client K3 load** (O2 in brackets):

| Queries in 45 s | CPUs used | Clock | IPC | CPU time per query |
|---|---|---|---|---|
| 2,300 (2,350) | 5.81 (5.61) | 2.12 GHz (2.11) | 2.59 (2.54) | about 114 ms (108) |

Hot functions with `nors`: `dotprod_raw_avx512_vnni` (`QuerySimd<4,
2>`, the bits2 variant as in T3 P2) 54.0 %, `score_precomputed`
28.0 %, TurboQuant MaxSim loop 9.1 %, `dotprod_raw_best` 7.3 %.

**Memory:** `smaps_rollup` just after the rebuild: anonymous 12.55 GB
(a temporary rise, as in O5). `numastat -p` after the measurements:
8.56 GB (O2: 7.37 GB; +1.2 GB, about half the extra code size; the
rest probably not yet touched).

**What O3 shows.**
1. **2 bits per dimension is the first large step.** top-1 against G2
   0.76, top-10 overlap 0.898 (O0: 0.60, 0.736). In the service shape:
   top-1 = R 0.76, top-10 overlap with R 0.852 (O0: 0.62, 0.716).
2. **The CPU cost stays at about 1.9 × O0** (114 ms against 60 ms per
   query). The service query at 8 clients is 0.85 × O0. Bits do not
   cost CPU; the per-call work does (as in T3).
3. **RAM cost: about +47 GB on production** [estimate]. This is the
   main cost of O3.
4. **Against O0 `rs2`** (warm 1.00 / 0.936 on 1 segment) O3 still
   loses, but O3 reads nothing from disk.
5. **Against the plan's decision values:** top-1 0.76, just below the
   example value 0.80; the rerank p50 0.117 s (O0: 0.065 s); RAM +47 GB
   must fit with the ingest JVM. O4 (4 bits) follows.

### 5.9 O4: TurboQuant `bits4` (07:34:27–09:03:47)

**Rebuild:** PATCH at 07:34:27. Status yellow after 15 s, green after
**5,056 s (1 h 24 min)**, the longest `original` rebuild. Check P:
PASS. `settle`: 89.6G used.

**Quantized files:** `original` 10,571,845,360 B: **3.500 × the binary
codes** (+7.55 GB on the test collection). On production about 196 GB
in place of 56 GB, so **about +140 GB of RAM** [estimate, as in §5.7].

**K3 quality against G2** (warm, 1 client; O0 `nors` / O3 / O0 `rs2`
in brackets):

| top-1 | top-5 overlap | top-10 overlap | Ties in top 10 (mean) |
|---|---|---|---|
| **0.96** (0.60 / 0.76 / 1.00) | **0.976** (0.736 / 0.896 / 0.984) | **0.960** (0.736 / 0.898 / 0.936) | **0.48** (0.90 / 0.42 / 0.46) |

**K3 speed** (warm; change against O0 `nors` in brackets):

| 1 client | 8 clients | 16 clients |
|---|---|---|
| 9.10 q/s, 0.107 / 0.135 s (−41 %) | 55.7 q/s, 0.136 / 0.201 s (−18 %) | 85.8 q/s, 0.167 / 0.281 s (−15 %) |

**K2, the service shape** (prefetch P0 `rs2`, rerank `nors`):

| Measure | O4 | O3 | O0 |
|---|---|---|---|
| top-1 = R, top-10 overlap with R | **0.94, 0.914** | 0.76, 0.852 | 0.62, 0.716 |
| top-1 = T3 P0 rs2, top-10 overlap with T3 P0 rs2 | 0.54, 0.726 | 0.56, 0.726 | 0.94, 0.968 |
| 1 / 8 / 16 clients | 3.21 / 22.2 / 33.5 q/s | 3.10 / 20.8 / 35.5 | 3.87 / 24.5 / 33.3 |
| p50 at 1 client | 0.306 s | 0.316 s | 0.254 s |

**perf, 8-client K3 load** (O3 in brackets):

| Queries in 45 s | CPUs used | Clock | IPC | CPU time per query |
|---|---|---|---|---|
| 2,450 (2,300) | 5.53 (5.81) | 2.09 GHz (2.12) | 2.61 (2.59) | about 102 ms (114) |

Hot functions with `nors`: `dotprod_raw_avx512_vnni` 48.6 % (a third
kernel variant, `QuerySimd<2, …>`), `score_precomputed` 32.9 %,
TurboQuant MaxSim loop 9.8 %, `dotprod_raw_best` 6.9 %.

**Memory:** `smaps_rollup` after the rebuild: anonymous 13.83 GB.
`numastat -p` after the measurements: 13.39 GB (O0 without file pages:
about 5.2 GB; the difference, 8.2 GB, is about the extra code size
7.55 GB).

**What O4 shows.**
1. **4 bits per dimension almost reaches f32.** top-1 against G2 0.96,
   top-10 overlap 0.960. In the service shape: top-1 = R 0.94 (O0:
   0.62), top-10 overlap with R 0.914 (O0: 0.716). This is the best
   rerank without disk reads in T4.
2. **It is about equal to O0 `rs2` on 1 segment** (top-1 1.00, top-10
   overlap 0.936), and better on the top 10. The difference: O4 reads
   nothing from disk; on production `rs2` probably reads about 320 MB
   per cold query (§5.3 point 5).
3. **The CPU cost is the same as O1–O3** (about 102 ms per query, 1.7 ×
   O0). The service query at 8 clients is 0.91 × O0. As in T3, the
   bits do not set the CPU time.
4. **RAM cost: about +140 GB on production** [estimate]. The host has
   282 GB; production Qdrant, the ingest JVM and the ARC already use
   most of it. This is probably not possible on the C240 as it is.
5. **Against the plan's decision values:** top-1 0.94 passes (above
   0.80); the rerank p50 0.107 s fails 0.05 s (O0 fails too); RAM
   probably fails.

### 5.10 Back to O0 (09:03:47–10:22:44)

**Rebuild:** PATCH `{"binary": {"always_ram": true}}` at 09:03:47 (the
exact baseline text). Status yellow after 15 s, green after **4,726 s
(1 h 19 min)**. Check P: PASS (the indexed segment shows
`{"binary": {"always_ram": true}}`). `settle`: 82.5G used, 318G free.

**Baseline check:** PASS at 10:22:44. The config of `tq50k` equals the
config after T2 part 1.

**End state:**

| Item | Value | Start of T4 |
|---|---|---|
| `tq50k` | green, 2 segments (1 indexed, 1 empty plain), 150,261 indexed vectors | the same |
| `wdtest/qdrant-tq` | 82.5 GB used | 82.5 GB |
| `qdrant-tq` `smaps_rollup` | anonymous 12.34 GB, file pages 0.10 GB, swap 0 | anonymous 5.16 GB, file pages 0.05 GB |
| Host | 147 GB available, swap used 2 GB, `pswpout` 970,431 | — |

The anonymous memory of `qdrant-tq` stays at 12.3 GB after the rebuild.
O3 showed the same (12.55 GB after its rebuild, §5.8). The process
probably keeps freed heap from the rebuild [inference; not measured]. A
restart of `qdrant-tq` before T5 gives a clean memory start.

**Rebuild times of `original`** (1 segment, 50,087 pages, pool `wdtest`):

| Config | Rebuild |
|---|---|
| O5 scalar8bits | 4,891 s |
| O6 scalar4bits | 4,876 s |
| O1 bits1 | 4,471 s |
| O2 bits1_5 | 4,636 s |
| O3 bits2 | 4,786 s |
| O4 bits4 | 5,056 s |
| back to binary | 4,726 s |

All rebuilds take 1 h 15 min to 1 h 24 min. The rebuild copies all
vectors and builds the pooled HNSW again (T3 §5.7), so the time does
not depend much on the `original` config. On production (18 segments,
934,834 pages, `tank`) a change of the `original` quantization would be
a full rebuild of all 18 segments, about 19 × the work of one
`tq50k` rebuild [inference from the page counts; not measured].

### 5.11 T4 summary

**All configs** (warm, pool `wdtest`, 1 segment, 50 queries; K3 = the
rerank of C alone; K2 = the service shape with prefetch P0 `rs2`):

| Config | K3 top-1 vs G2 | K3 top-10 vs G2 | K2 top-1 = R | K2 top-10 vs R | K3 p50, 1 client | CPU per query | K2 at 8 clients | `original` RAM on production |
|---|---|---|---|---|---|---|---|---|
| **O0** binary (production) | 0.60 | 0.736 | 0.62 | 0.716 | 0.065 s | 60 ms | 24.5 q/s | 56 GB |
| O0 `rs1` (10 pages f32) | 0.94 | 0.740 | — | — | 0.081 s | — | — | 56 GB + disk |
| **O0 `rs2`** (20 pages f32) | **1.00** | **0.936** | — | — | 0.093 s | 87 ms | — | 56 GB + disk |
| O0 `rs5` (50 pages f32) | 0.98 | 0.992 | — | — | 0.131 s | — | — | 56 GB + disk |
| O5 binary, query 8 bit | 0.64 | 0.756 | 0.64 | 0.732 | 0.302 s | 293 ms | 14.9 q/s | 56 GB |
| O6 binary, query 4 bit | 0.66 | 0.766 | 0.64 | 0.746 | 0.192 s | 187 ms | 18.9 q/s | 56 GB |
| O1 TurboQuant bits1 | 0.70 | 0.790 | 0.70 | 0.756 | 0.111 s | 106 ms | 22.0 q/s | 56 GB |
| O2 TurboQuant bits1_5 | 0.66 | 0.822 | 0.66 | 0.790 | 0.110 s | 108 ms | 21.4 q/s | about 80 GB |
| O3 TurboQuant bits2 | 0.76 | 0.898 | 0.76 | 0.852 | 0.117 s | 114 ms | 20.8 q/s | about 103 GB |
| **O4 TurboQuant bits4** | **0.96** | **0.960** | **0.94** | **0.914** | 0.107 s | 102 ms | 22.2 q/s | **about 196 GB** |

The O0 cold runs (§5.3): `nors` 0 MB disk; `rs2` 126 MB disk per query
and 1.07 s p50 on `wdtest`. The production RAM column is the size of
the `original` codes only [estimate from the size ratio on the test
collection × 56 GB].

**Answers.**

- **Q3 (TurboQuant on `original`):** yes for quality, no for cost on
  this host. The quality rises with the bits: bits1 0.70, bits2 0.76,
  bits4 0.96 top-1 against G2 (O0: 0.60). The CPU time stays at about
  1.7–1.9 × O0 for all bit counts. The RAM rises from +0 GB (bits1) to
  about +140 GB (bits4) on production. Only bits4 passes the plan's
  quality value (0.80).
- **Q7 (a finer query on the 1-bit pages):** **no.** O5 and O6 raise
  top-1 by only 0.04–0.06 (inside the noise floor, §5.3 point 7) and
  cost 3–5 × the CPU of O0. The finer query cannot repair the 1-bit
  page codes.
- **O0r (an f32 rescore of the rerank):** the cheapest repair on 1
  segment. `rs2` gives top-1 1.00 with no RAM cost and 27 ms of extra
  CPU when warm. Cold, it reads disk. On production the rescore runs per
  segment, so `rs2` would rescore almost all of the about 200
  candidates (about 320 MB per cold query) [inference, §5.3 point 5].
  This cost is not measured yet.
- **T2 7a (F13):** confirmed. A `query_encoding` change alone starts a
  full rebuild (4,891 s for O5).

**Candidates for the rerank** (the user decides):

| Candidate | Quality (K2 top-1 = R) | Extra RAM on production | Extra disk per cold query | Open question |
|---|---|---|---|---|
| O0 `rs2` | about 1.00 on K3 [K2 not measured] | 0 | about 126 MB on 1 segment; about 320 MB on 18 segments [inference] | the per-segment cost on production |
| O4 bits4 | 0.94 | about +140 GB | 0 | RAM: probably does not fit on the C240 |
| O3 bits2 | 0.76 | about +47 GB | 0 | quality below 0.80 |
| O1 bits1 | 0.70 | 0 | 0 | quality below 0.80 |

**Decision values the user must set:**

1. The rerank speed value. The plan says "p50 at or below 0.05 s
   warm", but O0 itself has 0.065 s on this host (§5.3 point 8). A
   value relative to O0 (for example "at most 2 × O0") is easier to use.
2. The quality value. The plan proposes top-1 0.80. Only O4 and O0 `rs2`
   pass it.
3. The cold disk budget per query for a rerank rescore.

**Limits of T4.**

- **1 segment.** Production has 18. The rescore runs per segment, so the
  O0r numbers do not carry over (§5.3 point 5). The TurboQuant and O5/O6
  numbers carry over better, because they read no f32.
- **50 queries.** One query is 0.02 of a top-1 value. The noise floor of
  the service answer after a rebuild is top-1 0.94 and top-10 overlap
  0.968 (§5.3 point 7). Differences smaller than about 0.06 in top-1 are
  not significant.
- **Agreement, not relevance.** G2 and R are the f32 MaxSim ranking, not
  human relevance. A config can agree less with f32 and still give
  equally relevant pages. A relevance check is needed before a choice
  between O1, O3 and O4.
- **Pool `wdtest` without L2ARC.** The cold disk numbers are for two WD
  disks, not for `tank` with its L2ARC.
- **The production RAM values are estimates** from the size ratio on the
  test collection.

### 5.12 Document-level agreement (added 2026-12-04, after T4)

**Why.** The user asked: the goal of a search is the document, not the
page. If a config puts a different page first, but that page is in the
same document as the f32 first page, the user still gets the right
document. The page-level measures count that as a miss.

**How.** No new queries. [`scripts/t4_doclevel.py`](scripts/t4_doclevel.py)
maps each page id in the T4 records to its `doc_id`
([`logs/t4_page_docs-2026-12-04.json`](logs/t4_page_docs-2026-12-04.json),
5,181 pages in 508 documents, read from `tq50k` with a read-only
`POST /points`). For each ranked list of 10 pages it makes the ordered
list of distinct documents (the first page of a document sets its
place). The truth is G2 for K3 and R for K2. The f32 top 10 pages hold
5.3 distinct documents (mean).

Measures:
- **doc top-1:** the first document equals the f32 first document.
- **in f32 top-3 docs:** the first document is one of the first 3 f32
  documents.
- **top-3 / top-10 docs:** the share of the f32 documents (first 3 / all
  from the top 10 pages) that the config also returns.

**K3, the rerank of C alone, against G2** (duplicates merged in
brackets, see below):

| Config | page top-1 | doc top-1 | in f32 top-3 docs | top-3 docs | top-10 docs |
|---|---|---|---|---|---|
| O0 binary (production) | 0.60 | 0.72 (0.74) | 0.96 | 0.773 | 0.845 |
| O0 `rs2` | 1.00 | 1.00 | 1.00 | 0.967 | 0.953 |
| O5 query 8 bit | 0.64 | 0.76 (0.82) | 0.96 | 0.853 | 0.844 |
| O6 query 4 bit | 0.66 | 0.76 (0.82) | 0.96 | 0.860 | 0.856 |
| O1 bits1 | 0.70 | 0.78 (0.80) | 0.98 | 0.800 | 0.895 |
| O2 bits1_5 | 0.66 | 0.82 (0.82) | 1.00 | 0.880 | 0.890 |
| **O3 bits2** | 0.76 | **0.82 (0.88)** | **1.00** | **0.920** | **0.958** |
| O4 bits4 | 0.96 | 0.98 (1.00) | 1.00 | 0.960 | 0.975 |

**K2, the service shape, against R:**

| Config | page top-1 | doc top-1 | in f32 top-3 docs | top-3 docs | top-10 docs |
|---|---|---|---|---|---|
| O0 binary (production) | 0.62 | 0.76 (0.76) | 0.96 | 0.767 | 0.824 |
| O5 | 0.64 | 0.74 (0.80) | 0.96 | 0.847 | 0.811 |
| O6 | 0.64 | 0.74 (0.80) | 0.96 | 0.860 | 0.831 |
| O1 | 0.70 | 0.78 (0.80) | 0.98 | 0.827 | 0.862 |
| O2 | 0.66 | 0.78 (0.82) | 1.00 | 0.867 | 0.857 |
| **O3** | 0.76 | **0.82 (0.86)** | **1.00** | **0.920** | **0.918** |
| O4 | 0.94 | 0.96 (0.98) | 1.00 | 0.937 | 0.909 |

**Duplicates.** The corpus has duplicate PDFs under different
`doc_id`s. The script merges two documents when two of their pages have
exactly the same f32 score in G2, or when they have the same filename:
34 documents are in such groups. This is a weak test [it finds only
exact copies]; the merged values (brackets) are a lower bound of the
effect.

**What the document level shows.**
1. **All configs gain at the document level.** Many page misses are a
   different page of the same document. Production: page top-1 0.60,
   doc top-1 0.72.
2. **2 bits gets the right document set.** O3 returns 96 % of the f32
   documents of the top 10 (K3), and its first document is always one
   of the first 3 f32 documents (50 of 50). Its doc top-1 is 0.82
   (0.88 with duplicates merged): in the other queries, it puts the
   f32 second or third document first.
3. **The step from 2 to 4 bits is smaller at the document level.**
   top-10 docs: 0.958 → 0.975 (K3), 0.918 → 0.909 (K2, inside the
   noise). doc top-1: 0.82 → 0.98. The main remaining gain of 4 bits is
   the order of the first documents, not the set.
4. **The binary configs (O0, O5, O6) have the weakest document sets:**
   top-10 docs 0.844–0.856 (K3), 0.811–0.831 (K2). All TurboQuant
   configs are above them.
5. **Limits.** The same as §5.11 (1 segment, 50 queries, agreement with
   f32, not relevance).

**RAM per vector** (one vector = one 320-dimension token vector;
`tq50k` has 62,925,223; measured file sizes of the `original` codes,
§5.2–5.9):

| Config | Codes on `tq50k` | B per vector | Code bits (320 × bits ÷ 8) | Other | Per page (1,256 vectors) | Production (1,173,656,993 vectors) |
|---|---|---|---|---|---|---|
| O0 binary | 3.021 GB | 48.0 | 40 B | 8 B | 60 KB | 56.3 GB |
| O1 bits1 | 3.021 GB | 48.0 | 40 B | 8 B | 60 KB | 56.3 GB |
| O2 bits1_5 | 4.279 GB | 68.0 | 60 B | 8 B | 85 KB | 79.8 GB |
| O3 bits2 | 5.538 GB | 88.0 | 80 B | 8 B | 110 KB | 103.3 GB |
| O4 bits4 | 10.572 GB | 168.0 | 160 B | 8 B | 211 KB | 197.2 GB |
| f32 (on disk, for a rescore) | 80.5 GB | 1,280 | — | — | 1.6 MB | 1.50 TB |

Each file also has about 0.4 MB of fixed data. "Other" is 8 B per
vector for all configs. For binary it is probably the padding of 320
bits to 384 bits (3 × 128-bit words for the SSE `uint128` kernel); for
TurboQuant probably two f32 correction values per vector [both
inference from the sizes; not checked in the source]. The production
column is the B per vector × the production vector count, so it is a
calculation, not a measurement. With 5.3 documents per top 10, one document is
   about 0.19 of a top-10 docs value for one query; the mean over 50
   queries is less coarse.

## 6. Corrections to the plan

| Plan text | Correction |
|---|---|
| G2 = the G3 score matrix restricted to C | G3 does not exist (T2a did not run); G2 uses the plan's fallback (`quantization.ignore`, §3.2) |
| C = "the 200 prefetch candidates" | the union of the two P0 `rs2` prefetch lists recorded in T3; 100–200 pages |
| Measures at 1 and 8 clients | 1, 8 and 16 clients, as in T3 |
| O0r: one config | oversampling 1, 2, 5 and 20, and cold runs (§3.1) |
| Test instance on `tank/qdrant-tq` | on `wdtest/qdrant-tq` (T3 §2) |
| Offline preview of O0, O5, O6 | not possible without T2a |
| Q3 speed value: rerank p50 at or below 0.05 s warm | production (O0) has 0.065 s on this host; the user must set the value again (§5.11) |
| O0r rescores "the top 10 × oversampling" | the rescore runs per segment; on 1 segment the numbers are as planned, on 18 segments almost all candidates are rescored (§5.3 point 5) |

## 7. Open items

- MUVERA (T3m) is before T4 in the plan order. It needs T2a, which is
  not approved, so T4 runs first.
- **The per-segment rescore cost on production.** O0 `rs2` is the best
  candidate on 1 segment, but its cost on 18 segments is an inference.
  A test needs a collection with many segments (for example `tq50k`
  rebuilt with `default_segment_number` 18, or a test on a copy of
  production). Proposal only; no plan or approval yet.
- **K2 with a rescore of the rerank.** T4 measured K2 only with the
  production rerank (`nors`). The service shape with O0 `rs2` is not
  measured.
- **A relevance check** for O1, O3 and O4 against human judgment (the
  eval harness in `docs/eval/retrieval-eval.md` is not run yet).
- **The plan's decision values** for Q3 (§5.11).
- **`qdrant-tq` memory after a rebuild:** anonymous 12.3 GB, against
  5.2 GB at the start (§5.10). Restart `qdrant-tq` before T5.
- The adaptive skip of the prefetch rescore and the per-page heatmap
  ideas stay in T3 §7.
