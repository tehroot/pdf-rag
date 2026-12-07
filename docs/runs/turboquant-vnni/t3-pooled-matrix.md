# T3: the pooled matrix (2026-12-03)

Plan section: "T3: the pooled matrix (Q1, Q2, Q6)" in
[`../../plans/turboquant-vnni-test-v1.md`](../../plans/turboquant-vnni-test-v1.md).
Host: C240 `vector-store`, `10.40.0.167`. Claude ran all commands. The
user approved T3 on 2026-12-03, with two changes to the plan:

1. **`qdrant-tq` runs on a new pool `wdtest`**, not on `tank` (user
   decision 2026-12-03). The bay 9 disk of `tank` mirror-0 failed at
   05:48 that day; the T3 rebuilds must not load the one disk that is
   left in mirror-0. See section 2.
2. **A `rescore: false` series (`nors`)** for every config (user
   decision 2026-12-03: "there will be some impact but we want to know
   the scale"). Reason: the cold-query profile of the same day
   ([../query-latency/cold-2026-12-03.md](../query-latency/cold-2026-12-03.md))
   showed that the f32 rescore reads of the prefetch are about 13 of the
   17 s of a new query.

State: **done** (unit `tq-t3`, 2026-12-03 14:45:37 to 2026-12-04
00:20:24, `## end rc=0`). The summary is §5.8. Logs and records are in
`logs/` (§5.7).

## 1. Purpose

Answer Q1, Q2 and Q6 of the plan for the pooled vectors:

- **Q1:** does TurboQuant on `pooled_rows` and `pooled_cols` keep the
  prefetch quality of the int8 copy, and at which bit size?
- **Q2:** is the TurboQuant prefetch faster than int8, at 1, 8 and 16
  clients?
- **Q6:** does the per-call overhead in Qdrant's MaxSim remove the
  kernel gain of T1 (1.36× at 4 bits)?
- **New:** how much quality is lost when the prefetch does not rescore
  from f32 (`nors`), for int8 and for each TurboQuant size? A config
  that is good without rescore removes the disk reads of a cold query.

## 2. Effect on the host

| Kind | What |
|---|---|
| **Created (before T3)** | Pool `wdtest`: a mirror of the two unused WD2000FYYZ 2 TB disks (S/N WD-WCC1P1217358 = sdg, WD-WCC1P1236126 = sdh), `ashift=12`, lz4, `atime=off`, mounted at `/wdtest`. Dataset `wdtest/qdrant-tq` (quota 400G), a `zfs send` copy of `tank/qdrant-tq@move-2026-12-03`. Before: both disks blank (wipefs, blkid, no partitions, LVM or ZFS labels), SMART clean, short self-tests passed at 14:10. sdc (WD Black) stays unused as a spare. Script: `scripts/t3_move_wd.sh`; log `results-2026-12-02/move-wd.log`. |
| **Changed** | Container `qdrant-tq`: made again with storage `/wdtest/qdrant-tq` (only the `-v` path changed; same image digest `b7b0444c…`), `memory.swap.max=0`. `tq50k` config: the pooled quantization changes 5 times (P1–P4, then back to P0). |
| **Kept, not used** | `tank/qdrant-tq` and its snapshot `@move-2026-12-03` (82.5 GB on `tank`). Delete only when the user says so. |
| **Only read** | Nothing in production. Production Qdrant gets no request from T3. |
| **Load** | 5 full rebuilds of the 82.5 GB segment on `wdtest`, and the query load of `t3_bench.py` (up to 16 clients) on `qdrant-tq`. The CPUs and the page cache are shared with production. |

Move check (2026-12-03 14:10–14:21): `zfs send | recv` 617 s for
82.5 GB; the file list (names and sizes) is the same on both pools; the
container was ready at 14:21:27; exact count 50,087; status `green`
with no trigger needed; baseline check PASS. The script stopped once
after the copy: `zfs set mountpoint` mounts the dataset, so the next
`zfs mount` failed with "already mounted". That line is removed; the
remaining steps ran unchanged (`scripts/t3_move_wd_rest.sh`).

**Effect of the move on the numbers.** `wdtest` has no L2ARC, and its
disks are older and different from the `tank` disks. Reads that miss the
page cache (the f32 rescore, the reference) are slower or faster than on
`tank`. The comparison between the configs is valid because all of them
run on `wdtest`. Absolute latencies with disk reads are not production
values.

## 3. Concepts

### 3.1 The configs

The config goes on `pooled_rows` and `pooled_cols` in one PATCH, so one
rebuild follows. `original` stays binary in all configs.

| ID | Pooled quantization | PATCH (per vector) |
|---|---|---|
| P0 | int8 scalar, `always_ram` (production) | none: the collection-level config |
| P1 | TurboQuant 4 bits | `{"turbo": {"bits": "bits4", "always_ram": true}}` |
| P2 | TurboQuant 2 bits | `{"turbo": {"bits": "bits2", "always_ram": true}}` |
| P3 | TurboQuant 1.5 bits | `{"turbo": {"bits": "bits1_5", "always_ram": true}}` |
| P4 | TurboQuant 1 bit | `{"turbo": {"bits": "bits1", "always_ram": true}}` |
| back | P0 again | `"Disabled"` (falls back to the collection-level int8) |

The plan says `pinned`; the production text is `always_ram: true` (T2
section 3.2).

### 3.2 The variants of the prefetch

| Variant | Prefetch `params` | f32 read |
|---|---|---|
| `rs1` | `hnsw_ef` 128, `rescore: true`, oversampling 1.0 | 100 candidates × 41 KB per prefetch |
| `rs2` | `hnsw_ef` 128, `rescore: true`, oversampling 2.0 (**production**) | 200 candidates × 41 KB per prefetch |
| `nors` | `hnsw_ef` 128, `rescore: false` | none |

With `rescore: true`, Qdrant scores the walk with the quantized copy,
takes `limit × oversampling` candidates, and scores them again from the
f32 vectors on disk. With `rescore: false`, the quantized score is the
final score.

### 3.3 The queries and the measures

- **K1:** one prefetch, `limit` 100 (on `pooled_rows`; once on
  `pooled_cols` for quality).
- **K2:** the service shape: two prefetches of 100, rerank on
  `original` with the binary copy, `limit` 10, rerank `rescore: false`.
  No payload.
- **G1** (from T2): the exact f32 top 100 of each pooled vector. K1
  quality: recall@100, recall@50, top-1 (the definitions of
  `recall_check.py`).
- **R, the reference** (new in T3): K2 with exact prefetches and the
  quantization ignored in all three stages, so the rerank uses the f32
  `original` vectors. It is the best answer that the service shape can
  give. It is not G3 (full MaxSim over all pages, T2a) and not human
  relevance.
- K2 quality: **top-1 agreement** (the same first page) and the **mean
  overlap of the top 10**, against R and against P0-`rs2` (today's
  production answer).
- Speed: a warm pass first, then 3 passes of the 50 queries at 1, 8 and
  16 clients: p50, p90, p99, maximum, queries per second. The warm pass
  loads the f32 pooled data of these queries into the page cache, so
  the measured passes of `rs1` and `rs2` show warm rescore cost, not
  cold disk reads.
- Per config: `perf stat` (cycles, instructions) under an 8-client K2
  load with `rs2` and with `nors`; `perf record` with `nors` for the hot
  function; `numastat` of the `qdrant-tq` process; the size of the
  quantized files.
- Noise: 50 queries. One query is 0.02 of top-1. A difference of one or
  two queries is not a result.

## 4. Steps

Scripts: `scripts/t3_run.sh` (the series), `scripts/t3_bench.py` (the
measurements), `scripts/t2_patch.py` (the PATCH and the rebuild watch;
for T3 it takes a comma list of vectors, and it stops at
`optimizer error`, the lesson from T2 step 7a).

```
sudo systemd-run --unit=tq-t3 --collect sh /home/<user>/tq-t2/t3_run.sh
```

Log: `~/tq-t2/results-2026-12-03/t3.log`. Records:
`~/tq-t2/t3_results.jsonl` (one line per run), `t3_raw.jsonl` (the
result ids of each warm pass), `t3_reference.json`, `t2_patch.jsonl`.

Smoke test before the run (one query, first contact with a cold page
cache on `wdtest`): `rs1` and `rs2` prefetch 1.0–1.2 s; `nors` 0.087 s.
The reference took 18–29 s per query and read 6 GB for 2 queries.

### Conditions at the start (14:45:37)

| Item | Value |
|---|---|
| Image | `sha256:b7b0444c4c351c970b98e90a6f89c2ee4287c65b44e52b4cb503fa5b2aa927ad` (production digest) |
| Kernel | 6.12.118+deb13-amd64 |
| Governor | `powersave` (intel_pstate), `no_turbo` 0 |
| `vm.swappiness` | 1; `qdrant-tq` `memory.swap.max` 0 |
| ARC | `c_max` 24 GiB, size 16.1 GB; L2ARC 922 GB (on `tank` only) |
| `tank` | DEGRADED (bay 9 disk removed), no data errors |
| `tq50k` | green, 2 segments, 150,261 indexed vectors |

## 5. Results

### 5.1 The reference R (14:45:37–14:50:35)

| Item | Value |
|---|---|
| Time per query | p50 6.11 s, p90 7.42 s, max 8.50 s (1 client) |
| Read from `wdtest` | 26.8 GB for 50 queries (about 540 MB per query: the f32 `original` rows of the 200 candidates, plus the f32 pooled data once) |
| Query rows | 14–20 (mean 16.5) |

### 5.2 P0: int8 (production), 14:50:35–14:56:09

No rebuild: P0 is the config after T2.

**Quantized files** (indexed segment; the appendable segment is empty):
`pooled_rows` 519,703,053 B, `pooled_cols` 519,703,054 B (int8),
`original` 3,020,811,627 B (binary).

**Quality, K1 (one prefetch) against G1:**

| Variant | Vector | recall@100 | recall@50 | top-1 |
|---|---|---|---|---|
| rs1 | rows | 0.895 | 0.925 | 0.88 |
| rs1 | cols | 0.937 | 0.966 | 0.90 |
| **rs2** | rows | **0.942** | **0.960** | **0.92** |
| **rs2** | cols | **0.972** | **0.985** | **0.92** |
| nors | rows | 0.895 | 0.923 | 0.86 |
| nors | cols | 0.937 | 0.960 | 0.90 |

**Quality, K2 (the service answer, top 10):**

| Variant | top-1 = R | top-10 overlap with R | top-1 = P0 rs2 | top-10 overlap with P0 rs2 |
|---|---|---|---|---|
| rs1 | 0.58 | 0.704 | — | — |
| **rs2** (production) | **0.58** | **0.716** | 1 (itself) | 1 (itself) |
| nors | 0.62 | 0.702 | **0.94** | **0.972** |

(The P0 rs2 answer was recorded after the rs1 pass, so rs1 has no
comparison with it. The P1–P4 rows have it.)

**Speed** (warm; 3 passes of the 50 queries; q/s and p50 / p99 in s):

| Variant | Kind | 1 client | 8 clients | 16 clients |
|---|---|---|---|---|
| rs1 | K1 | 13.85 q/s, 0.071 / 0.088 | 72.2 q/s, 0.105 / 0.186 | 101.4 q/s, 0.136 / 0.243 |
| rs1 | K2 | 4.82 q/s, 0.206 / 0.244 | 29.4 q/s, 0.259 / 0.380 | 40.0 q/s, 0.346 / 0.675 |
| **rs2** | K1 | 9.09 q/s, 0.109 / 0.130 | 60.8 q/s, 0.123 / 0.171 | 83.9 q/s, 0.166 / 0.314 |
| **rs2** | K2 | **3.78 q/s, 0.261 / 0.308** | **26.7 q/s, 0.280 / 0.420** | **39.9 q/s, 0.363 / 0.545** |
| nors | K1 | 12.38 q/s, 0.080 / 0.097 | 70.6 q/s, 0.106 / 0.176 | 97.4 q/s, 0.149 / 0.249 |
| nors | K2 | 4.88 q/s, 0.201 / 0.248 | 29.9 q/s, 0.249 / 0.439 | 40.8 q/s, 0.351 / 0.698 |

Disk reads in all measured passes: 0 MB. The warm pass had loaded the
f32 pooled rows of these 50 queries into the page cache, so the rescore
cost here is the CPU cost only. The cold cost is in the cold-query
profile (13 s on `tank`).

**perf, 8-client K2 load:**

| Variant | Queries in 45 s | CPUs used | Clock | IPC |
|---|---|---|---|---|
| rs2 | 1,100 (24.4 q/s) | 5.66 | 2.39 GHz | 2.64 |
| nors | 1,250 (27.8 q/s) | 4.99 | 2.28 GHz | 2.72 |

Hot functions with `nors` (`perf record`, 10 s):

| Share | Function | Stage |
|---|---|---|
| 38.2 % | `impl_score_dot_avx` | int8 dot product, **AVX2** (prefetch) |
| 19.5 % | `EncodedVectorsU8 … score_bytes` | int8 scoring wrapper (prefetch) |
| 10.9 % | `QuantizedMultivectorStorage<EncodedVectorsU8> … score_point_max_similarity` | int8 MaxSim loop (prefetch) |
| 11.8 % | `QuantizedMultivectorStorage<EncodedVectorsBin> … score_point_max_similarity` | binary MaxSim loop (rerank) |
| 8.8 % | `impl_xor_popcnt_sse_uint128` | binary XOR + popcount, **SSE** (rerank) |
| 5.3 % | `encoded_vectors_binary … xor_popcnt` | binary wrapper (rerank) |
| 0.24 % | `HnswGraph … search` | the graph walk itself |

**Memory** (`numastat -p`): `qdrant-tq` 16.96 GB private, 16.67 GB of
it on node 0 and 0.29 GB on node 1.

**What P0 shows.**
1. **The final answer loses most of its quality in the rerank, not in
   the prefetch.** The service top-1 agrees with R for only 0.58 of the
   queries with any variant. This agrees with the production figure of
   0.54 (the binary rerank against an f32 rerank, 2026-10-15). R and
   the service shape use the same kind of prefetch, so the difference
   is mostly the 1-bit `original` copy. T4 (`original` configs) is the
   phase that addresses this.
2. **`nors` with int8 changes the production answer a little.** The
   top-1 is the same as production for 0.94 of the queries (3 of 50
   differ), and the top 10 overlap is 0.972. Against R, `nors` is not
   worse than `rs2` (0.62 against 0.58; 2 queries, inside the noise).
   The prefetch itself loses more: `pooled_rows` recall@50 0.923
   against 0.960, top-1 0.86 against 0.92. The rerank on `original`
   then recovers most of it.
3. **Warm, the rescore costs little CPU:** K2 at 1 client 0.261 s
   (`rs2`) against 0.201 s (`nors`); at 16 clients the rate is the same
   (about 40 q/s). The rescore matters only when its f32 rows are not
   in RAM.
4. **The prefetch scoring is AVX2, not VNNI**, as the source said
   (`impl_score_dot_avx`). The binary rerank uses SSE popcount. The HNSW
   walk itself is 0.24 %; the time is in the distance functions.
5. **Recall against G1 is lower than on production** (production
   `pooled_rows`, `rs2`: recall@50 0.990, top-1 1.00). The test
   collection is one segment that returns 100 points. Production has
   18 segments, and each returns up to 100, so its merged list is
   deeper. Compare the configs with each other, not with production.

### 5.3 P1: TurboQuant bits4, 14:56:09–17:17:59

**Rebuild:** PATCH at 14:56:09 on `pooled_rows` and `pooled_cols`
together. Status yellow after 15 s, green after **6,481 s (1 h 48 min)**.
Check P: PASS (the indexed segment has `{"turbo": {"always_ram": true,
"bits": "bits4"}}` on both vectors). Then the stall of section 6.1
(16:44–17:11). Measurement 17:11:53–17:17:59.

**Quantized files** (indexed segment):

| Vector | P0 (int8) | P1 (bits4) | P1 / P0 |
|---|---|---|---|
| `pooled_rows` | 519,703,053 B | 269,675,516 B | 0.519 |
| `pooled_cols` | 519,703,054 B | 269,675,476 B | 0.519 |
| `original` (binary, no change) | 3,020,811,627 B | 3,020,811,627 B | 1 |

4 bits is half of 8 bits. The 1.9 % above one half is the TurboQuant
data per vector (the scale data) and the padding.

**Quality, K1 (one prefetch) against G1** (P0 in brackets):

| Variant | Vector | recall@100 | recall@50 | top-1 |
|---|---|---|---|---|
| rs1 | rows | 0.885 (0.895) | 0.926 (0.925) | 0.92 (0.88) |
| rs1 | cols | 0.917 (0.937) | 0.959 (0.966) | 0.94 (0.90) |
| **rs2** | rows | **0.939** (0.942) | **0.954** (0.960) | **0.92** (0.92) |
| **rs2** | cols | **0.962** (0.972) | **0.976** (0.985) | **0.86** (0.92) |
| nors | rows | 0.885 (0.895) | 0.908 (0.923) | 0.86 (0.86) |
| nors | cols | 0.917 (0.937) | 0.932 (0.960) | 0.86 (0.90) |

**Quality, K2 (the service answer, top 10):**

| Variant | top-1 = R | top-10 overlap with R | top-1 = P0 rs2 | top-10 overlap with P0 rs2 |
|---|---|---|---|---|
| rs1 | 0.62 | 0.704 | 0.96 | 0.950 |
| **rs2** | **0.58** | **0.718** | **0.94** | **0.974** |
| nors | 0.60 | 0.704 | 0.94 | 0.948 |

**Speed** (warm; 3 passes of the 50 queries; q/s and p50 / p99 in s;
the change against P0 in brackets):

| Variant | Kind | 1 client | 8 clients | 16 clients |
|---|---|---|---|---|
| rs1 | K1 | 11.38 q/s, 0.088 / 0.109 (−18 %) | 61.9 q/s, 0.120 / 0.193 (−14 %) | 93.5 q/s, 0.153 / 0.259 (−8 %) |
| rs1 | K2 | 4.29 q/s, 0.230 / 0.273 (−11 %) | 25.3 q/s, 0.298 / 0.447 (−14 %) | 37.2 q/s, 0.373 / 0.722 (−7 %) |
| **rs2** | K1 | 7.72 q/s, 0.128 / 0.156 (−15 %) | 55.7 q/s, 0.139 / 0.191 (−8 %) | 78.9 q/s, 0.184 / 0.304 (−6 %) |
| **rs2** | K2 | **3.35 q/s, 0.294 / 0.346 (−11 %)** | **24.0 q/s, 0.318 / 0.431 (−10 %)** | **34.0 q/s, 0.426 / 0.699 (−15 %)** |
| nors | K1 | 10.85 q/s, 0.092 / 0.111 (−12 %) | 65.7 q/s, 0.118 / 0.173 (−7 %) | 90.4 q/s, 0.152 / 0.272 (−7 %) |
| nors | K2 | 4.40 q/s, 0.226 / 0.287 (−10 %) | 25.2 q/s, 0.301 / 0.470 (−16 %) | 37.2 q/s, 0.381 / 0.707 (−9 %) |

Disk reads in all measured passes: 0 MB.

**perf, 8-client K2 load** (P0 in brackets):

| Variant | Queries in 45 s | CPUs used | Clock | IPC |
|---|---|---|---|---|
| rs2 | 1,000 (1,100) | 6.02 (5.66) | 2.19 GHz (2.39) | 2.55 (2.64) |
| nors | 1,150 (1,250) | 5.16 (4.99) | 2.13 GHz (2.28) | 2.66 (2.72) |

Hot functions with `nors` (`perf record`, 10 s):

| Share | Function | Stage |
|---|---|---|
| **34.6 %** | **`turboquant::simd::query … dotprod_raw_avx512_vnni`** | TurboQuant dot product, **AVX-512 VNNI** (prefetch) |
| 21.0 % | `TurboQuantizer::score_precomputed` | TurboQuant scoring wrapper (prefetch) |
| 9.1 % | `QuantizedMultivectorStorage<EncodedVectorsTQ> … score_point_max_similarity` | TurboQuant MaxSim loop (prefetch) |
| 4.8 % | `turboquant::simd::query … dotprod_raw_best` | the kernel selection function (prefetch) |
| 13.8 % | `QuantizedMultivectorStorage<EncodedVectorsBin> … score_point_max_similarity` (two entries, 11.9 + 1.9) | binary MaxSim loop (rerank) |
| 8.5 % | `impl_xor_popcnt_sse_uint128` | binary XOR + popcount, SSE (rerank) |
| 4.9 % | `encoded_vectors_binary … xor_popcnt` | binary wrapper (rerank) |

Prefetch total: 69.5 % (P0: 68.6 %). Rerank total: 27.2 % (P0: 25.9 %).

**Memory** (`numastat -p`): `qdrant-tq` 5.12 GB private, 5.01 GB of it
on node 0 and 0.11 GB on node 1 (P0: 16.96 GB). The quantized pooled
files are only 0.5 GB smaller than in P0. So the quantization does not
explain most of the 11.8 GB difference. A probable cause: at P0 the
process had file pages of the old segment mapped, and the rebuild
removed that segment. This is not confirmed (section 7).

**What P1 shows.**
1. **F5 is confirmed: TurboQuant scores with AVX-512 VNNI**
   (`dotprod_raw_avx512_vnni`, 34.6 %). P0 scored with AVX2.
2. **VNNI does not make the query faster. It makes it 7–18 % slower.**
   Two causes are visible in perf:
   - The clock drops by 0.15–0.20 GHz (−6 to −8 %) under the AVX-512
     load. T1 measured −13 % on the kernel alone.
   - The work around the kernel did not get smaller.
     `score_precomputed` (21.0 %) and `dotprod_raw_best` (4.8 %) take
     about the same share as the int8 wrapper did (19.5 %). The prefetch
     share stays at about 69 %.

   The T1 kernel gain at 4 bits (1.36×) does not reach the full query.
3. **bits4 quality is the same as int8, inside the noise.** With rs2
   (production): `pooled_rows` recall@50 0.954 against 0.960, top-1 the
   same. The service answer has top-1 = P0 rs2 for 47 of 50 queries
   (0.94) and a top-10 overlap of 0.974. Against R it is the same as P0
   (0.58). `pooled_cols` with rs2 lost 3 top-1 hits (0.86 against
   0.92), but the rerank removes that effect.
4. **`nors` with bits4 is the same as `nors` with int8:** service top-1
   = P0 rs2 0.94, overlap 0.948 (int8: 0.94, 0.972). The prefetch loses
   a little more without the rescore: `pooled_cols` recall@50 0.932
   against 0.960 for int8.
5. **rs1 and nors have the same recall@100** (0.885 rows, 0.917 cols),
   and this is also true for P0. With oversampling 1.0 the rescore only
   puts the same 100 candidates in a new order. Only oversampling above
   1.0 brings new candidates.
6. **The quantized pooled data is half the size of int8** (2 × 270 MB
   against 2 × 520 MB). On production (19 GB of int8 pooled data), bits4
   would free about 9.5 GB of RAM.
7. **The rebuild of both vectors took 1 h 48 min.** T2 took about 50 min
   for one vector, so one rebuild of two vectors is not faster than two
   rebuilds.

### 5.4 P2: TurboQuant bits2, 17:17:59–19:21:49

**Rebuild:** PATCH at 17:17:59. Status yellow after 15 s, green after
**7,051 s (1 h 58 min)**; 9 % longer than P1. Check P: PASS (`{"turbo":
{"always_ram": true, "bits": "bits2"}}` on both vectors). `settle`
passed at once (81.8G used). Measurement 19:15:30–19:21:49.

**Quantized files** (indexed segment):

| Vector | P0 (int8) | P2 (bits2) | P2 / P0 |
|---|---|---|---|
| `pooled_rows` | 519,703,053 B | 141,452,766 B | 0.272 |
| `pooled_cols` | 519,703,054 B | 141,452,744 B | 0.272 |
| `original` (binary, no change) | 3,020,811,627 B | 3,020,811,627 B | 1 |

**Quality, K1 (one prefetch) against G1** (P0 in brackets):

| Variant | Vector | recall@100 | recall@50 | top-1 |
|---|---|---|---|---|
| rs1 | rows | 0.807 (0.895) | 0.922 (0.925) | 0.94 (0.88) |
| rs1 | cols | 0.831 (0.937) | 0.952 (0.966) | 0.94 (0.90) |
| **rs2** | rows | **0.934** (0.942) | **0.956** (0.960) | **0.96** (0.92) |
| **rs2** | cols | **0.967** (0.972) | **0.984** (0.985) | **0.96** (0.92) |
| nors | rows | 0.807 (0.895) | **0.830** (0.923) | **0.70** (0.86) |
| nors | cols | 0.831 (0.937) | **0.827** (0.960) | **0.60** (0.90) |

**Quality, K2 (the service answer, top 10):**

| Variant | top-1 = R | top-10 overlap with R | top-1 = P0 rs2 | top-10 overlap with P0 rs2 |
|---|---|---|---|---|
| rs1 | 0.58 | 0.692 | 0.88 | 0.918 |
| **rs2** | **0.58** | **0.702** | **0.92** | **0.956** |
| nors | 0.60 | 0.690 | 0.86 | 0.914 |

**Speed** (warm; 3 passes of the 50 queries; q/s and p50 / p99 in s;
the change against P0 in brackets):

| Variant | Kind | 1 client | 8 clients | 16 clients |
|---|---|---|---|---|
| rs1 | K1 | 10.81 q/s, 0.092 / 0.115 (−22 %) | 66.2 q/s, 0.115 / 0.172 (−8 %) | 82.0 q/s, 0.174 / 0.300 (−19 %) |
| rs1 | K2 | 4.09 q/s, 0.240 / 0.289 (−15 %) | 25.7 q/s, 0.296 / 0.413 (−13 %) | 37.2 q/s, 0.364 / 0.699 (−7 %) |
| **rs2** | K1 | 7.41 q/s, 0.133 / 0.160 (−18 %) | 52.0 q/s, 0.147 / 0.198 (−15 %) | 90.4 q/s, 0.157 / 0.222 (+8 %) |
| **rs2** | K2 | **3.18 q/s, 0.310 / 0.373 (−16 %)** | **21.7 q/s, 0.353 / 0.479 (−19 %)** | **34.3 q/s, 0.425 / 0.733 (−14 %)** |
| nors | K1 | 10.67 q/s, 0.094 / 0.113 (−14 %) | 67.5 q/s, 0.110 / 0.166 (−4 %) | 89.0 q/s, 0.156 / 0.284 (−9 %) |
| nors | K2 | 4.14 q/s, 0.238 / 0.283 (−15 %) | 27.0 q/s, 0.279 / 0.453 (−10 %) | 38.2 q/s, 0.373 / 0.722 (−6 %) |

Disk reads in all measured passes: 0 MB.

**perf, 8-client K2 load** (P0 / P1 in brackets):

| Variant | Queries in 45 s | CPUs used | Clock | IPC |
|---|---|---|---|---|
| rs2 | 950 (1,100 / 1,000) | 6.01 (5.66 / 6.02) | 2.20 GHz (2.39 / 2.19) | 2.56 (2.64 / 2.55) |
| nors | 1,150 (1,250 / 1,150) | 5.55 (4.99 / 5.16) | 2.13 GHz (2.28 / 2.13) | 2.65 (2.72 / 2.66) |

Hot functions with `nors` (`perf record`, 10 s):

| Share | Function | Stage |
|---|---|---|
| **39.1 %** | `turboquant::simd::query … dotprod_raw_avx512_vnni` | TurboQuant dot product, AVX-512 VNNI (prefetch) |
| 19.1 % | `TurboQuantizer::score_precomputed` | TurboQuant scoring wrapper (prefetch) |
| 9.0 % | `QuantizedMultivectorStorage<EncodedVectorsTQ> … score_point_max_similarity` | TurboQuant MaxSim loop (prefetch) |
| 4.7 % | `turboquant::simd::query … dotprod_raw_best` | the kernel selection function (prefetch) |
| 12.5 % | `QuantizedMultivectorStorage<EncodedVectorsBin> … score_point_max_similarity` (10.9 + 1.7) | binary MaxSim loop (rerank) |
| 7.9 % | `impl_xor_popcnt_sse_uint128` | binary XOR + popcount, SSE (rerank) |
| 4.4 % | `encoded_vectors_binary … xor_popcnt` | binary wrapper (rerank) |

Prefetch total: 71.9 % (P1: 69.5 %, P0: 68.6 %). The kernel symbol has
other generic parameters than in P1 (`QuerySimd<4, 2>` against
`QuerySimd<2, …>`): a different kernel variant for the bit size.

**Memory** (`numastat -p`): `qdrant-tq` 5.29 GB private, 5.12 GB on
node 0 and 0.17 GB on node 1 (P1: 5.12 GB).

**What P2 shows.**
1. **With `rs2`, bits2 keeps the int8 quality.** `pooled_rows`
   recall@50 0.956 against 0.960 (−0.004, inside the plan's 0.005
   limit), top-1 0.96 against 0.92 (2 queries better, noise). The
   service answer has top-1 = P0 rs2 for 46 of 50 queries (0.92) and a
   top-10 overlap of 0.956. Against R it is the same as P0 (0.58).
2. **Without rescore, bits2 loses a lot in the prefetch.** `nors`
   top-1 falls to 0.70 (rows) and 0.60 (cols), against 0.86 and 0.90
   for int8. Recall@50 falls to 0.83. The service answer changes for 7
   of 50 queries (top-1 = P0 rs2 0.86, overlap 0.914). Against R it
   stays at 0.60, because the binary rerank limits that figure.
3. **The 2-bit order is poor, but the right pages are mostly in the
   oversampled set.** `rs1` (rescore of the same 100) gets recall@50
   back to 0.922, but recall@100 stays at 0.807: 2-bit scoring misses
   19 % of the true top 100. `rs2` scores 200 and gets 0.934.
4. **Fewer bits do not make the query faster.** K2 is 6–19 % slower
   than P0, and not faster than P1. The VNNI kernel share rose (39.1 %
   against 34.6 %). The cost per call, not the bytes per vector, sets
   the time (Q6).
5. **Size: 0.272 of int8.** On production, about 5.2 GB in place of
   19 GB, so about 14 GB of RAM freed.
6. **Against the plan's decision criteria:** quality passes with `rs2`;
   speed fails (0.81 × P0 at 8 clients, the criterion is 1.2 ×). bits2
   with `rs2` is thus a RAM candidate, not a speed candidate. It keeps
   the f32 rescore, so its cold disk reads are the same as P0.

### 5.5 P3: TurboQuant bits1_5, 19:21:49–21:20:03

**Rebuild:** PATCH at 19:21:49. Status yellow after 15 s, green after
**6,691 s (1 h 52 min)**; between P1 (6,481 s) and P2 (7,051 s). Check
P: PASS (`{"turbo": {"always_ram": true, "bits": "bits1_5"}}` on both
vectors). `settle` passed at once (81.7G used). Measurement
21:13:31–21:20:03.

**Quantized files** (indexed segment):

| Vector | P0 (int8) | P3 (bits1_5) | P3 / P0 |
|---|---|---|---|
| `pooled_rows` | 519,703,053 B | 109,400,497 B | 0.211 |
| `pooled_cols` | 519,703,054 B | 109,400,436 B | 0.211 |
| `original` (binary, no change) | 3,020,811,627 B | 3,020,811,627 B | 1 |

The ratio is 0.211 against the bit ratio 1.5 / 8 = 0.188. P1 (0.519
against 0.5) and P2 (0.272 against 0.25) have the same fixed part of
about 0.02 of int8 [inference: per-vector data, for example a norm].

**Quality, K1 (one prefetch) against G1** (P0 in brackets):

| Variant | Vector | recall@100 | recall@50 | top-1 |
|---|---|---|---|---|
| rs1 | rows | 0.723 (0.895) | 0.889 (0.925) | 0.86 (0.88) |
| rs1 | cols | 0.732 (0.937) | 0.905 (0.966) | 0.88 (0.90) |
| **rs2** | rows | **0.907** (0.942) | **0.952** (0.960) | **0.90** (0.92) |
| **rs2** | cols | **0.914** (0.972) | **0.973** (0.985) | **0.98** (0.92) |
| nors | rows | 0.723 (0.895) | **0.736** (0.923) | **0.50** (0.86) |
| nors | cols | 0.732 (0.937) | **0.732** (0.960) | **0.54** (0.90) |

**Quality, K2 (the service answer, top 10):**

| Variant | top-1 = R | top-10 overlap with R | top-1 = P0 rs2 | top-10 overlap with P0 rs2 |
|---|---|---|---|---|
| rs1 | 0.58 | 0.686 | 0.92 | 0.886 |
| **rs2** | **0.56** | **0.702** | **0.92** | **0.936** |
| nors | 0.60 | 0.682 | 0.94 | 0.886 |

**Speed** (warm; 3 passes of the 50 queries; q/s and p50 / p99 in s;
the change against P0 in brackets):

| Variant | Kind | 1 client | 8 clients | 16 clients |
|---|---|---|---|---|
| rs1 | K1 | 9.91 q/s, 0.100 / 0.122 (−28 %) | 62.6 q/s, 0.120 / 0.177 (−13 %) | 87.4 q/s, 0.157 / 0.305 (−14 %) |
| rs1 | K2 | 3.91 q/s, 0.251 / 0.300 (−19 %) | 26.0 q/s, 0.285 / 0.410 (−12 %) | 35.2 q/s, 0.393 / 0.794 (−12 %) |
| **rs2** | K1 | 7.16 q/s, 0.139 / 0.169 (−21 %) | 49.3 q/s, 0.152 / 0.221 (−19 %) | 75.3 q/s, 0.190 / 0.288 (−10 %) |
| **rs2** | K2 | **3.01 q/s, 0.326 / 0.390 (−20 %)** | **20.4 q/s, 0.375 / 0.494 (−24 %)** | **31.1 q/s, 0.455 / 0.794 (−22 %)** |
| nors | K1 | 10.15 q/s, 0.097 / 0.118 (−18 %) | 63.7 q/s, 0.117 / 0.192 (−10 %) | 87.5 q/s, 0.163 / 0.306 (−10 %) |
| nors | K2 | 4.00 q/s, 0.245 / 0.292 (−18 %) | 24.0 q/s, 0.313 / 0.490 (−20 %) | 37.2 q/s, 0.386 / 0.787 (−9 %) |

Disk reads in all measured passes: 0 MB.

**perf, 8-client K2 load** (P0 / P2 in brackets):

| Variant | Queries in 45 s | CPUs used | Clock | IPC |
|---|---|---|---|---|
| rs2 | 900 (1,100 / 950) | 5.88 (5.66 / 6.01) | 2.21 GHz (2.39 / 2.20) | 2.44 (2.64 / 2.56) |
| nors | 1,100 (1,250 / 1,150) | 5.63 (4.99 / 5.55) | 2.15 GHz (2.28 / 2.13) | 2.51 (2.72 / 2.65) |

Hot functions with `nors` (`perf record`, 10 s):

| Share | Function | Stage |
|---|---|---|
| **39.3 %** | `turboquant::simd::query … QuerySimd<8, 2> … dotprod_raw_avx512_vnni` | TurboQuant dot product, AVX-512 VNNI (prefetch) |
| 20.1 % | `TurboQuantizer::score_precomputed` | TurboQuant scoring wrapper (prefetch) |
| 9.2 % | `QuantizedMultivectorStorage<EncodedVectorsTQ> … score_point_max_similarity` | TurboQuant MaxSim loop (prefetch) |
| 4.1 % | `turboquant::simd::query … dotprod_raw_best` | the kernel selection function (prefetch) |
| 12.5 % | `QuantizedMultivectorStorage<EncodedVectorsBin> … score_point_max_similarity` (10.8 + 1.7) | binary MaxSim loop (rerank) |
| 7.4 % | `impl_xor_popcnt_sse_uint128` | binary XOR + popcount, SSE (rerank) |
| 4.3 % | `encoded_vectors_binary … xor_popcnt` | binary wrapper (rerank) |

Prefetch total: 72.7 % (P2: 71.9 %, P1: 69.5 %, P0: 68.6 %). The
kernel symbol is `QuerySimd<8, 2>` (P2: `QuerySimd<4, 2>`). The bits1_5
codes thus go through another kernel variant than bits2. The source
was not read for the meaning of the two parameters.

**Memory** (`numastat -p`): `qdrant-tq` 5.11 GB private, 4.52 GB on
node 0 and 0.60 GB on node 1 (P2: 5.29 GB, P1: 5.12 GB).

**What P3 shows.**
1. **With `rs2`, bits1_5 is just outside the quality limit.**
   `pooled_rows` recall@50 0.952 against 0.960 (−0.008), `pooled_cols`
   0.973 against 0.985 (−0.012). The plan's limit is −0.005, so P3
   fails it on both vectors. recall@100 falls more: 0.907 and 0.914,
   against 0.942 and 0.972. Oversampling 2 is no longer sufficient at
   1.5 bits: the true top 100 is not all in the 200 candidates.
2. **The service answer is almost not changed.** K2 `rs2` has top-1 =
   P0 rs2 for 46 of 50 queries (0.92, the same as P2) and a top-10
   overlap of 0.936 (P2: 0.956, P1: 0.974). The binary rerank sorts the
   union of the two lists, so a page lost from one list can come from
   the other list.
3. **Without rescore, bits1_5 is not usable for the prefetch alone.**
   `nors` top-1 falls to 0.50 and 0.54, recall@50 to 0.74 and 0.73. In
   the service shape the effect is smaller (top-10 overlap 0.886), but
   that is 1 page in 9 changed on average.
4. **`rs1` and `nors` have the same recall@100 (0.723), as expected**
   (§3.2). `rs1` gets recall@50 back to 0.889 and top-1 to 0.86: the
   order is poor, the set is the limit.
5. **It is the slowest config of T3 up to now.** K2 `rs2` is 20–24 %
   slower than P0. The IPC fell (2.44 against 2.56 for P2). The kernel
   share is the same as P2 (39.3 % against 39.1 %), so the work per
   call, not the size, sets the time again (Q6).
6. **Size: 0.211 of int8.** On production, about 4.0 GB in place of
   19 GB, so about 15 GB freed: only 1 GB more than bits2.
7. **Against the plan's decision criteria:** quality fails with `rs2`
   (−0.008 and −0.012); speed fails (0.76 × P0 at 8 clients). bits2
   (P2) is better on every measure and costs only 1 GB more RAM, so P3
   is not a candidate.

### 5.6 P4: TurboQuant bits1, 21:20:03–23:09:58

**Rebuild:** PATCH at 21:20:03. Status yellow after 15 s, green after
**6,196 s (1 h 43 min)**, the shortest TurboQuant rebuild (P1 6,481 s,
P2 7,051 s, P3 6,691 s). Check P: PASS (`{"turbo": {"always_ram":
true, "bits": "bits1"}}` on both vectors). `settle` passed at once
(81.6G used). Measurement 23:03:30–23:09:58.

**Quantized files** (indexed segment):

| Vector | P0 (int8) | P4 (bits1) | P4 / P0 |
|---|---|---|---|
| `pooled_rows` | 519,703,053 B | 77,341,431 B | 0.149 |
| `pooled_cols` | 519,703,054 B | 77,341,386 B | 0.149 |
| `original` (binary, no change) | 3,020,811,627 B | 3,020,811,627 B | 1 |

The bit ratio is 1 / 8 = 0.125; the fixed part is 0.024 of int8, as in
P1–P3.

**Quality, K1 (one prefetch) against G1** (P0 in brackets):

| Variant | Vector | recall@100 | recall@50 | top-1 |
|---|---|---|---|---|
| rs1 | rows | 0.680 (0.895) | 0.858 (0.925) | 0.88 (0.88) |
| rs1 | cols | 0.671 (0.937) | 0.852 (0.966) | 0.90 (0.90) |
| **rs2** | rows | **0.869** (0.942) | **0.946** (0.960) | **0.88** (0.92) |
| **rs2** | cols | **0.869** (0.972) | **0.958** (0.985) | **0.88** (0.92) |
| nors | rows | 0.680 (0.895) | **0.681** (0.923) | **0.46** (0.86) |
| nors | cols | 0.671 (0.937) | **0.671** (0.960) | **0.54** (0.90) |

**Quality, K2 (the service answer, top 10):**

| Variant | top-1 = R | top-10 overlap with R | top-1 = P0 rs2 | top-10 overlap with P0 rs2 |
|---|---|---|---|---|
| rs1 | 0.64 | 0.686 | 0.88 | 0.902 |
| **rs2** | **0.60** | **0.710** | **0.94** | **0.942** |
| nors | 0.64 | 0.688 | 0.90 | 0.904 |

**Speed** (warm; 3 passes of the 50 queries; q/s and p50 / p99 in s;
the change against P0 in brackets):

| Variant | Kind | 1 client | 8 clients | 16 clients |
|---|---|---|---|---|
| rs1 | K1 | 9.98 q/s, 0.099 / 0.118 (−28 %) | 59.5 q/s, 0.128 / 0.197 (−18 %) | 85.1 q/s, 0.166 / 0.328 (−16 %) |
| rs1 | K2 | 3.97 q/s, 0.250 / 0.293 (−18 %) | 23.6 q/s, 0.324 / 0.456 (−20 %) | 38.3 q/s, 0.368 / 0.586 (−4 %) |
| **rs2** | K1 | 7.13 q/s, 0.138 / 0.168 (−22 %) | 50.9 q/s, 0.151 / 0.219 (−16 %) | 74.0 q/s, 0.193 / 0.359 (−12 %) |
| **rs2** | K2 | **3.06 q/s, 0.321 / 0.378 (−19 %)** | **21.3 q/s, 0.351 / 0.501 (−20 %)** | **30.3 q/s, 0.462 / 0.773 (−24 %)** |
| nors | K1 | 10.14 q/s, 0.097 / 0.118 (−18 %) | 65.7 q/s, 0.116 / 0.172 (−7 %) | 87.8 q/s, 0.157 / 0.319 (−10 %) |
| nors | K2 | 4.03 q/s, 0.244 / 0.287 (−17 %) | 26.1 q/s, 0.289 / 0.440 (−13 %) | 35.3 q/s, 0.409 / 0.742 (−13 %) |

Disk reads in all measured passes: 0 MB.

**perf, 8-client K2 load** (P0 / P3 in brackets):

| Variant | Queries in 45 s | CPUs used | Clock | IPC |
|---|---|---|---|---|
| rs2 | 900 (1,100 / 900) | 6.06 (5.66 / 5.88) | 2.21 GHz (2.39 / 2.21) | 2.43 (2.64 / 2.44) |
| nors | 1,100 (1,250 / 1,100) | 5.61 (4.99 / 5.63) | 2.14 GHz (2.28 / 2.15) | 2.56 (2.72 / 2.51) |

Hot functions with `nors` (`perf record`, 10 s):

| Share | Function | Stage |
|---|---|---|
| **38.2 %** | `turboquant::simd::query … QuerySimd<8, 2> … dotprod_raw_avx512_vnni` | TurboQuant dot product, AVX-512 VNNI (prefetch) |
| 19.7 % | `TurboQuantizer::score_precomputed` | TurboQuant scoring wrapper (prefetch) |
| 9.3 % | `QuantizedMultivectorStorage<EncodedVectorsTQ> … score_point_max_similarity` | TurboQuant MaxSim loop (prefetch) |
| 4.3 % | `turboquant::simd::query … dotprod_raw_best` | the kernel selection function (prefetch) |
| 13.2 % | `QuantizedMultivectorStorage<EncodedVectorsBin> … score_point_max_similarity` (11.3 + 1.9) | binary MaxSim loop (rerank) |
| 7.3 % | `impl_xor_popcnt_sse_uint128` | binary XOR + popcount, SSE (rerank) |
| 4.7 % | `encoded_vectors_binary … xor_popcnt` | binary wrapper (rerank) |

Prefetch total: 71.4 % (P3: 72.7 %, P2: 71.9 %). The kernel symbol is
`QuerySimd<8, 2>`, the same as P3 (bits1_5). So bits1 and bits1_5 use
the same kernel variant, and bits2 another (`QuerySimd<4, 2>`). The two
generic parameters are thus not simply the bit size of the codes
[inference; the source was not read].

**Memory** (`numastat -p`): `qdrant-tq` 4.99 GB private, 1.40 GB on
node 0 and 3.59 GB on node 1 (P3: 4.52 GB on node 0). The rebuild put
most of the new codes on node 1. The NUMA placement thus changes from
one rebuild to the next, and T3 does not control it (§7, the NUMA
series).

**What P4 shows.**
1. **With `rs2`, bits1 fails the quality limit clearly.** recall@50
   0.946 (rows, −0.014) and 0.958 (cols, −0.027); recall@100 0.869 on
   both, against 0.942 and 0.972.
2. **Without rescore, the 1-bit order has almost no value at the head
   of the list.** `nors` recall@50 (0.681, 0.671) is equal to recall@100
   (0.680, 0.671). For int8 the head of the list is better than the
   tail (0.923 against 0.895). top-1 is 0.46 and 0.54.
3. **The service answer changes less than the prefetch.** K2 `rs2`
   top-10 overlap with P0 rs2 is 0.942 (P3: 0.936, P2: 0.956). Between
   P2 and P4 the prefetch recall@100 fell by 0.07–0.10, but the service
   top 10 changed by only about 0.01. The binary rerank of the union of
   the two lists absorbs most of the prefetch loss. The differences
   against R (0.56–0.64) are 1–4 queries of 50 and are noise.
4. **Speed: the same as P3.** K2 `rs2` 19–24 % slower than P0. From
   bits4 to bits1 the throughput does not rise: 1 bit has a 4× smaller
   code than bits4, but the same cost per call.
5. **Size: 0.149 of int8.** On production, about 2.8 GB in place of
   19 GB, so about 16 GB freed: 2 GB more than bits2.
6. **Against the plan's decision criteria:** quality fails with `rs2`;
   speed fails (0.80 × P0 at 8 clients). P4 is not a candidate for the
   pooled prefetch.

### 5.7 Back to P0, 23:09:58–00:20:24

**Rebuild:** PATCH `"Disabled"` on both vectors at 23:09:58 (the GET
then shows `null`; the collection-level int8 applies). Status yellow
after 15 s, green after **4,216 s (1 h 10 min)**: the int8 rebuild is
about 35 % shorter than the TurboQuant rebuilds (6,196–7,051 s). Check
P: PASS (`{"scalar": {"type": "int8", "quantile": 0.99, "always_ram":
true}}` on both vectors in the indexed segment). `settle`: 82.5G used.

**Baseline check: PASS.** The `tq50k` config is equal to the config
after T2 part 1. End state: `green`, 2 segments, 150,261 indexed
vectors; `pswpout` 970,149 (at the start of P3: 970,088, so no swap
under load).

**Memory at the start of T4** (00:20:49, P0 just rebuilt, no query
yet): `smaps_rollup` Rss 5.21 GB, anonymous 5.16 GB, file pages
0.05 GB, swap 0. This answers part of the §7 item: after a rebuild, P0
also holds about 5 GB, not 16.96 GB. The 16.96 GB of the first P0
measurement is thus not the int8 codes. The probable cause is file
pages of the f32 `original` mmap: the reference R ran just before P0
and read about 3 GB per query [inference; T4 records `Pss_File` after
G2, which reads f32 `original`, and that is the check].

**Records copied to `logs/`** (2026-12-04 00:21):

| File | What |
|---|---|
| `t3-2026-12-03.log` | the full log of unit `tq-t3` |
| `t3_results-2026-12-03.jsonl` | 135 lines: one per run (warm quality and measured passes) |
| `t3_raw-2026-12-03.jsonl.gz` | the result ids of each warm pass (6.3 MB uncompressed) |
| `t3_reference-2026-12-03.json` | R |
| `t3_patch-2026-12-03.jsonl` | the 5 T3 lines of `t2_patch.jsonl` (rebuild times, check P) |

The `perf-P*.data` files stay on the C240 in
`~/tq-t2/results-2026-12-03/` (about 4 MB each).

### 5.8 Summary of T3

All values are with the production prefetch (`rs2`) unless the row
says `nors`. Speed is the service shape (K2) at 8 clients.

| | P0 int8 | P1 bits4 | P2 bits2 | P3 bits1_5 | P4 bits1 |
|---|---|---|---|---|---|
| Size of the pooled codes (P0 = 1) | 1 | 0.519 | 0.272 | 0.211 | 0.149 |
| RAM freed on production (of 19 GB) [estimate] | — | 9.5 GB | 14 GB | 15 GB | 16 GB |
| recall@50, rows | 0.960 | 0.954 | 0.956 | 0.952 | 0.946 |
| recall@50, cols | 0.985 | 0.976 | 0.984 | 0.973 | 0.958 |
| recall@100, rows / cols | 0.942 / 0.972 | 0.939 / 0.962 | 0.934 / 0.967 | 0.907 / 0.914 | 0.869 / 0.869 |
| Service top-1 = P0 rs2 | 1 | 0.94 | 0.92 | 0.92 | 0.94 |
| Service top-10 overlap with P0 rs2 | 1 | 0.974 | 0.956 | 0.936 | 0.942 |
| Service top-1 = R | 0.58 | 0.58 | 0.58 | 0.56 | 0.60 |
| K2 at 8 clients | 26.7 q/s | 24.0 (0.90×) | 21.7 (0.81×) | 20.4 (0.76×) | 21.3 (0.80×) |
| `nors` prefetch top-1, rows / cols | 0.86 / 0.90 | 0.86 / 0.86 | 0.70 / 0.60 | 0.50 / 0.54 | 0.46 / 0.54 |
| `nors` service top-10 overlap with P0 rs2 | 0.972 | 0.948 | 0.914 | 0.886 | 0.904 |
| Rebuild of both vectors | 1 h 10 min | 1 h 48 min | 1 h 58 min | 1 h 52 min | 1 h 43 min |

**Q1: does TurboQuant keep the prefetch quality?**
- With `rs2`, bits4 and bits2 are at the limit: recall@50 −0.006 and
  −0.009 (P1), −0.004 and −0.001 (P2). By the strict limit (0.005)
  only P2 passes. With 50 queries, 0.005 of recall@50 is about 12
  pages of 2,500, so P1 and P2 are equal inside the noise.
- bits1_5 and bits1 fail: recall@100 falls to 0.91 and 0.87.
  Oversampling 2 does not bring back the true top 100 at these sizes.
- top-1 "equal" (criterion 2) is noise at this size: P1–P4 are 0.86 to
  0.98 against 0.92.

**Q2: is TurboQuant faster?** No. Every TurboQuant config is slower
than int8 in every row: K2 `rs2` 0.76–0.90 × P0 at 8 clients. The plan
criterion is 1.2 ×. No config passes the speed criterion.

**Q6: does the per-call overhead remove the kernel gain?** Yes, and
more. The VNNI kernel is 35–39 % of the CPU time, but the wrapper
(`score_precomputed`, about 20 %) and the MaxSim loop (about 9 %) did
not get smaller than the int8 path. The clock falls by 0.15–0.25 GHz
under AVX-512, and the IPC falls from 2.64 (P0) to 2.43 (P3, P4). The
T1 kernel gain (1.36 × at 4 bits) does not reach the query. Fewer bits
do not help: bits1 is not faster than bits4.

**The `nors` scale (the user's question).**
- int8 and bits4 lose little without the prefetch rescore: the service
  top 10 keeps 0.97 and 0.95 of the production pages.
- At 2 bits and below, the loss is clear: 0.89–0.91 of the top 10
  kept, and the prefetch top-1 falls to 0.46–0.70.
- So only int8 (or bits4) is a base for a "no f32 read in the prefetch"
  service. That removes about 13 of the 17 s of a cold query
  ([../query-latency/cold-2026-12-03.md](../query-latency/cold-2026-12-03.md)),
  with a measured cost of 0.97 top-10 overlap on this set.

**The rerank limits the service answer.** Against R, all configs and
variants give top-1 0.56–0.64 and top-10 overlap 0.68–0.72. The
prefetch changes between P0 and P4 change the service answer by only a
few pages. T4 tests the rerank.

**Candidates from T3.**
- **RAM candidate: P2 (bits2) with `rs2`.** It passes quality, frees
  about 14 GB on production, and costs 19 % throughput at 8 clients.
  bits4 frees 9.5 GB at 10 % cost, with quality equal inside the noise.
  This is a RAM decision for the user, not a speed gain.
- **Speed candidate: none.**
- **Cold-latency candidate: P0 (int8) with `nors`.** This is a change
  of a request parameter, not of the data (§7, the adaptive-rescore
  idea).

**Limits of these results.**
- 50 queries and one test collection of 50,087 pages in 1 indexed
  segment. Production has 934,834 pages in 18 segments.
- `wdtest` has no L2ARC. All measured passes were warm (0 MB disk);
  cold rescore cost is not measured here.
- The NUMA placement of the codes changed between rebuilds (P4: most on
  node 1) and was not controlled.
- **The noise floor of the service answer is measured in T4** (T4
  §5.2, point 7): the same P0 `rs2` config, after the rebuilds of T3,
  agrees with the first P0 `rs2` answer at top-1 0.94 and top-10
  overlap 0.968. So P1 (0.94, 0.974) is equal to P0 in the service
  answer, and P2 (0.92, 0.956) is only a little below the floor.

## 6. Corrections to the plan

| Plan text | Correction |
|---|---|
| `pinned` | `always_ram: true` |
| Test instance on `tank/qdrant-tq` | on `wdtest/qdrant-tq` since 2026-12-03 (section 2) |
| Rescore only with oversampling 1.0 and 2.0 | plus `rescore: false` (`nors`) |
| G2 (the candidate-set rerank truth) | not used; R (section 3.3) is the reference for K2 |

### 6.1 Stall after the P1 rebuild (16:44–17:11)

The P1 rebuild ended at 16:44:10. Then `settle` (wait until the dataset
uses less than 100G) did not end. Cause: `zfs recv` in the move (section
2) made the snapshot `wdtest/qdrant-tq@move-2026-12-03`. The snapshot
held the old 82.4 GB segment, so `used` stayed at 164G.

Fix at 17:11: `zfs destroy wdtest/qdrant-tq@move-2026-12-03`. The same
data stays on `tank/qdrant-tq@move-2026-12-03` (the old copy). After the
destroy: `used` 82.0G, `avail` 318G. The P1 measurement started at once.

Effect on the results: none. The collection was green and idle during
the 27 min. The later rebuilds do not add to a snapshot, because no
snapshot remains on `wdtest`.

## 7. Open items

- The NUMA series (P0 and the best TurboQuant config, the instance
  pinned to socket 0): not in `t3_run.sh`; needs the container made
  again with `--cpuset-cpus` and `--cpuset-mems`.
- The `qdrant-tq` memory fell from 16.96 GB (P0) to 5.12 GB (P1). Only
  0.5 GB of this is the quantized data. **Closed 2026-12-04:** P0
  after its rebuild holds 5.16 GB anonymous and 0.05 GB file pages
  (§5.7); after the T4 G2 run (f32 reads) `Pss_File` was 8.17 GB. The
  16.96 GB were f32 file pages of the `original` mmap, read by R
  ([t4-original-matrix.md](t4-original-matrix.md) §5.1).
- Idea, no work planned (user, 2026-12-03): skip the prefetch rescore
  for some queries. Qdrant has no quality gate: the request sets
  `rescore`. So the service must choose per query (for example, from the
  gap between the quantized scores at the cut).
- Idea, no work planned (user, 2026-12-03): a heatmap per page. The
  binary `original` scores (320 − 2h per token pair) are too coarse for
  this. Read the f32 `original` of the shown pages only (about 1.6 MB
  per page) and compute the f32 token scores. Open: does the sidecar
  keep the token grid size of each page?
