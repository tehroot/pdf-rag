# TB: gated MaxSim option A, built and measured (2026-12-04/05)

Not in the plan. TA ([ta-maxsim-option-a.md](ta-maxsim-option-a.md))
showed that option A speeds up the TurboQuant rerank but slows binary
(K3 −22 %) and the service query K2 (−6 % at bits2, −20 % at binary). The
user said "Go ahead" on 2026-12-04 to the gated version proposed in TA
§6.5. Host: C240 `vector-store`, `10.40.0.167`. Claude ran all commands.

State: **done.** Build 23:48–00:10 (rc=0); test 00:10:50–03:12:27 (unit `tq-tb`, rc=0). Official binary back in `qdrant-tq`, `original` back to binary, baseline check PASS.

## 1. Purpose

The gated version uses the option A loop only when the storage scores a
page's rows with a batch kernel. Else it keeps the old per-pair loop.
Questions:

1. **Equal results?** The scores must be equal to `stock` (bit-identical,
   as in TA).
2. **Binary as `stock`?** Binary has no batch kernel, so the old loop
   runs. K3 and K2 must be at the `stock` speed (TA: `opta` −22 %).
3. **bits2 K3 as `opta`?** TurboQuant takes the new loop (TA: +29 % q/s
   at 1 client).
4. **bits2 K2 faster than `stock`?** The int8 pooled prefetch keeps the
   old loop, and the rerank takes the new loop. Expected: about 25 ms
   faster at 1 client. If yes, this also confirms the TA inference that
   the K2 loss of `opta` came from the int8 prefetch.

## 2. The change

Patch: [`scripts/qdrant-1.19.2-maxsim-option-a-gated.patch`](scripts/qdrant-1.19.2-maxsim-option-a-gated.patch)
(3 files, +40 lines, no line removed). Base: tag `v1.19.2`, commit
`016542aa5deb`.

1. `lib/quantization/src/encoded_vectors.rs`, trait `EncodedVectors`:
   a new method with a default.

   ```rust
   fn batches_score_points(&self, offsets: &[PointOffsetType]) -> bool {
       let _ = offsets;
       false
   }
   ```

2. `lib/quantization/src/encoded_vectors_tq.rs`, `EncodedVectorsTQ`: the
   same test that its `score_points` uses to choose the batch path.

   ```rust
   fn batches_score_points(&self, offsets: &[PointOffsetType]) -> bool {
       TStorage::prefers_run_scoring(offsets)
   }
   ```

   `prefers_run_scoring` is true for RAM or mmap storage when the mean
   run of `offsets` is 3 rows or more (a page: one run of about 1,256
   rows), and for a storage that prefers contiguous reads. Thus the gate
   is true exactly when `score_points` calls `score_precomputed_batch`.

3. `quantized_multivector_storage/mod.rs`, `score_point_max_similarity`:
   if `batches_score_points(&offsets)`, the option A loop of TA (one
   `score_points` per query row, then max, then sum) and `return`. Else
   the unchanged 1.19.2 loop.

Binary (`EncodedVectorsBin`), int8 (`EncodedVectorsU8`) and PQ use the
default `false`, so their code path is the 1.19.2 path. The branch is
on a generic type, so the compiler can remove the dead side for each
storage type.

`cargo check --offline -p segment` passed on the Mac (no warning).

## 3. The build

Script: [`scripts/tb_build.sh`](scripts/tb_build.sh). The tree `optg` is
a copy of the TA `opta` tree with its `target/` (2.7 GB), so only the
changed crates and the fat-LTO link run again. In the copy, the option A
patch is reversed and the gated patch applied (both checked with
`patch --dry-run` first). Same image (`rust:1.98.1-bookworm`), profile,
protoc and `--offline --locked --network none` as TA; 96 jobs (one
tree). The `opta` and `stock` trees and binaries stay.

## 4. The test

Script: [`scripts/tb_run.sh`](scripts/tb_run.sh). Same method and helper
functions as `ta_run.sh` (`docker cp` of the binary into the stopped
container, `t4_bench.py LABEL nors`, `perf stat` and `perf record` under
an 8-client K3 load). `tq50k` is binary at the start (end of TA), so the
order is:

- **Part 1, binary (no rebuild):** `stock`, `optg`, `stock`, `optg`.
- **Part 2, TurboQuant bits2** (`always_ram: true`; rebuild with the
  official binary): `stock`, `optg`, `opta`, `stock`, `optg`. `opta`
  once, to compare it with `optg` in the same session.
- **Part 3:** back to binary (rebuild with the official binary), baseline
  check, `ta_ties.py TB1 TB2` (the equality check, tie-aware).

Labels: `TB1-*` (binary), `TB2-*` (bits2), in `t4_results.jsonl` and
`t4_raw.jsonl`.

## 5. Effect on the host

| Kind | What |
|---|---|
| **Changed** | `qdrant-tq`: its binary (in turn; the official one at the end). `tq50k`: two rebuilds (bits2, then binary). |
| **New files** | `~/tq-build/optg/` (a copy of `opta`, about 3 GB), `~/tq-build/bin/qdrant-optg`. |
| **Only read** | Production Qdrant gets no request. `tank` gets no I/O. |
| **Load** | One release build (up to 96 threads); then two rebuilds of `tq50k` and the query load. |

## 6. Results

### 6.1 Build (23:48–00:10)

rc=0 in 1,310 s ("Finished `release` profile [optimized] target(s) in
21m 41s"). The copied `target/` saved little time: the fat-LTO link of
the `qdrant` binary with `codegen-units = 1` is most of the build. The
log shows the three patched files (the reverse of option A, then the
gated patch) and one `batches_score_points` match in each.

| Binary | sha256 (first 16) |
|---|---|
| `qdrant-optg` | `68fa275d450e7457` |
| `qdrant-official`, `-stock`, `-opta` | unchanged from TA (`984f46488bca713d`, `ed0aa7756bcb3b9f`, `0f92183f57b206ac`) |

### 6.2 Part 1: binary (00:10–00:20)

No rebuild: `tq50k` was binary from the end of TA. Qdrant RSS 5.5–6.3 GB.

**Equal results: yes.** `ta_ties.py TB1`: for all 6 pairs, K3 and K2,
the score lists are equal for 50 of 50 queries, also up to tie order.
Exact list equality is 27–34 of 50, the same range as between the two
`stock` runs (34 and 27 of 50).

**Binary is at the `stock` speed (question 2: yes).**

| Binary | K3 top-1 vs G2 | K3 1 client q/s | K3 1 client p50 | K3 8 clients | K3 16 clients | K2 1 client q/s | K2 1 client p50 | K2 8 clients | K2 16 clients |
|---|---|---|---|---|---|---|---|---|---|
| stock | 0.60 | 15.69 | 0.064 s | 71.99 | 90.93 | 3.70 | 0.267 s | 24.92 | 35.84 |
| optg | 0.60 | 16.17 | 0.062 s | 70.20 | 90.74 | 3.74 | 0.263 s | 24.44 | 35.53 |
| stock-r | 0.60 | 17.35 | 0.057 s | 72.55 | 90.65 | 3.75 | 0.262 s | 24.04 | 35.34 |
| optg-r | 0.60 | 14.92 | 0.067 s | 74.10 | 89.30 | 3.74 | 0.264 s | 23.55 | 35.23 |

Means, `optg` against `stock`: K3 1 client 15.55 against 16.52 q/s
(−6 %), 8 clients 72.2 against 72.3, 16 clients 90.0 against 90.8; K2
1 client 3.74 against 3.73, 8 clients 24.0 against 24.5, 16 clients 35.4
against 35.6. The two `stock` runs differ by 10 % at K3 1 client (15.69
and 17.35), so the −6 % is in the noise. The K3 1-client value is the
noisiest number of this table: it is the shortest measurement (50
queries × passes at about 16 q/s).

**CPU per query** (8-client K3 load, same method as TA §6.2):

| Binary | Load queries in 45 s | task-clock | CPU per query | Cycles per query | Instructions per query | GHz | IPC |
|---|---|---|---|---|---|---|---|
| stock | 3,150 | 84.4 s | 60.3 ms | 122 M | 396 M | 2.02 | 3.25 |
| optg | 3,200 | 87.3 s | 61.4 ms | 124 M | 399 M | 2.02 | 3.22 |
| stock-r | 3,200 | 85.1 s | 59.8 ms | 121 M | 391 M | 2.03 | 3.22 |
| optg-r | 3,200 | 85.7 s | 60.2 ms | 122 M | 390 M | 2.03 | 3.18 |

Means: `stock` 60.1 ms, `optg` 60.8 ms (+1 %, smaller than the ±2 %
step of the load count). TA `opta` was 82.5 ms (+39 %).

**perf, top symbols:** the same four symbols, in the same shares, for
all four runs: the closure in `score_point_max_similarity` (the old
per-page loop) 44.7–46.3 %, `impl_xor_popcnt_sse_uint128` 26.4–27.0 %,
`xor_popcnt` 17.2–18.0 %, the MaxSim function 6.9–7.4 %. The
`score_points` closure of TA `opta` (32.6 %) does not occur. Thus the
gate sends binary to the old loop, as designed.

### 6.3 Part 2: TurboQuant bits2 (00:20–01:58)

**Rebuild.** PATCH at 00:20:47 with the official binary; green after
4,831 s (81 min, 01:41:18). Check P PASS: both indexed segments show
`{"turbo": {"always_ram": true, "bits": "bits2"}}`. Qdrant RSS
7.5–8.0 GB.

**Equal results: yes.** `ta_ties.py TB2`: for all 10 pairs (`stock`,
`stock-r`, `optg`, `optg-r`, `opta`), K3 and K2, the score lists are
equal for 50 of 50 queries, also up to tie order. Exact list equality is
39–46 of 50 (`stock` against `stock-r`: 40). The K3 top-1 of 0.80 or
0.82 moves with the tie order (TA had 0.78 or 0.80).

**K3, the rerank alone (question 3: yes, as `opta`).**

| Binary | top-1 vs G2 | warm p50 | 1 client q/s | 1 client p50 | 8 clients q/s | 16 clients q/s |
|---|---|---|---|---|---|---|
| stock | 0.82 | 0.117 s | 8.56 | 0.116 s | 54.49 | 81.70 |
| **optg** | 0.82 | 0.086 s | **11.56** | **0.084 s** | 59.73 | 88.59 |
| opta | 0.82 | 0.087 s | 11.12 | 0.089 s | 61.63 | 89.95 |
| stock-r | 0.82 | 0.118 s | 8.75 | 0.112 s | 55.77 | 81.99 |
| **optg-r** | 0.80 | 0.087 s | **11.36** | **0.087 s** | 59.80 | 84.30 |

Means, `optg` against `stock`: 1 client 11.46 against 8.66 q/s
(**+32 %**), p50 0.086 against 0.114 s (**−25 %**); 8 clients 59.8
against 55.1 (+8 %); 16 clients 86.4 against 81.8 (+6 %). `opta` (one
run) is in the `optg` range. TA measured +29 % and −21 % at 1 client.

**CPU per query** (same method as TA §6.2):

| Binary | Load queries in 45 s | task-clock | CPU per query | Cycles per query | Instructions per query | GHz | IPC |
|---|---|---|---|---|---|---|---|
| stock | 2,350 | 115.4 s | 110.5 ms | 233 M | 624 M | 2.11 | 2.68 |
| **optg** | 2,750 | 103.8 s | **84.9 ms** | 149 M | 316 M | 1.76 | 2.12 |
| opta | 2,700 | 103.9 s | 86.6 ms | 152 M | 322 M | 1.76 | 2.12 |
| stock-r | 2,350 | 115.5 s | 110.6 ms | 234 M | 624 M | 2.11 | 2.67 |
| **optg-r** | 2,700 | 104.1 s | **86.8 ms** | 152 M | 322 M | 1.75 | 2.12 |

`optg` against `stock` (means): CPU per query 85.8 against 110.6 ms
(**−22 %**), instructions −49 %, cycles −35 %. The clock falls to
1.75–1.76 GHz with the batch kernel again (TA: the same). `optg` and
`opta` are equal within the ±2 % step of the load count.

**perf, top symbols:** `stock` and `stock-r`: `dotprod_raw_avx512_vnni`
54.5 % and 53.6 %, `score_precomputed` 27.4 % and 28.1 %, MaxSim loop
9.3 % and 9.6 %, `dotprod_raw_best` 7.1 % and 7.0 %. `optg`, `optg-r`
and `opta`: `dotprod_batch_avx512_vnni` 73.2 %, 72.7 % and 73.1 %,
`score_precomputed_batch` 13.3–13.6 %, MaxSim 7.8–7.9 %, the TurboQuant
`score_points` 3.1–3.2 %. The profile of `optg` on bits2 is the profile
of `opta`: the gate sends TurboQuant to the new loop.

**K2, the service shape (question 4: yes at 1 client).**

| Binary | top-1 vs R | warm p50 | 1 client q/s | 1 client p50 | 8 clients q/s | 16 clients q/s |
|---|---|---|---|---|---|---|
| stock | 0.82 | 2.577 s ¹ | 3.10 | 0.319 s | 22.55 | 33.71 |
| **optg** | 0.80 | 0.290 s | **3.40** | **0.288 s** | 21.43 | 35.07 |
| opta | 0.82 | 0.341 s | 2.90 | 0.340 s | 21.50 | 31.95 |
| stock-r | 0.80 | 0.325 s | 3.09 | 0.319 s | 21.59 | 32.03 |
| **optg-r** | 0.82 | 0.293 s | **3.38** | **0.291 s** | 22.40 | 33.09 |

¹ The first K2 pass after the rebuild (empty cache of the f32 pooled
vectors, as in TA).

At 1 client, `optg` against `stock`: 3.39 against 3.10 q/s (**+9.5 %**),
p50 0.289 against 0.319 s (**−30 ms**). The two runs of each binary are
within 1 %. At 8 and 16 clients, the difference (−1 % and +4 %) is
smaller than the noise (up to 5 % between the two `stock` runs).

**The cause of the K2 loss of `opta`, now measured.** `opta` and `optg`
differ only for a storage without a batch kernel; for TurboQuant both
run the same loop (K3: 0.089 and 0.086 s; the same profile). In K2 at 1
client, `opta` is 0.340 s and `optg` 0.289 s: **51 ms** more for `opta`.
In K2, the only storage without a batch kernel is the int8 pooled
prefetch. Thus the int8 prefetch with the ungated loop costs about 50 ms
per K2 query at 1 client. This confirms the inference of TA §6.2 (40 ms
there, from a different comparison).

The K2 gain (30 ms) is a little more than the K3 gain at 1 client
(28 ms p50): the rerank of K2 scores the same candidate set C as K3.

### 6.4 Part 3: back to binary (01:58–03:12)

- PATCH at 01:58:16 with the official binary (sha256
  `984f46488bca713d`); green after 4,441 s (74 min, 03:12:17). Check P
  PASS: both indexed segments show `{"binary": {"always_ram": true}}`.
- Baseline check PASS at 03:12:27 ("config equals the config after
  part 1").
- `ta_ties.py TB1 TB2`: equal score lists, also up to tie order, for all
  pairs (§6.2, §6.3).
- Unit `tq-tb` inactive (rc=0). `~/tq-build/` keeps the trees `stock`,
  `opta`, `optg` and the four binaries.

### 6.5 Summary

| Question | Answer |
|---|---|
| 1. Equal results? | **Yes.** Equal score lists for 50 of 50 queries in all 16 pairs (K3 and K2, binary and bits2). Only tied pages change places, as between two runs of `stock`. |
| 2. Binary as `stock`? | **Yes.** CPU per query 60.8 against 60.1 ms (+1 %); K2 1 client 3.74 against 3.73 q/s; the same perf profile. TA `opta`: +39 % CPU, K2 −20 %. |
| 3. bits2 K3 as `opta`? | **Yes.** 1 client +32 % q/s, p50 0.114 to 0.086 s; CPU per query 110.6 to 85.8 ms (−22 %); the perf profile of `opta`. |
| 4. bits2 K2 faster than `stock`? | **Yes, at 1 client:** 3.10 to 3.39 q/s (+9.5 %), p50 −30 ms. At 8 and 16 clients, the difference is in the noise. |

The gated option A gives the TurboQuant rerank gain with no loss for the
other quantizations. The TA K2 loss came from the int8 pooled prefetch:
`opta` against `optg` in K2 at 1 client is +51 ms, and these two binaries
differ only for a storage without a batch kernel (§6.3).

What this does not show:

- **Production scale.** `tq50k` has 2 segments and 50,087 pages. The
  rerank scores about 200 pages per query, as in production, so the K3
  gain per query should carry over. The effect on 18 segments is not
  measured.
- **Many clients.** The gain falls from +32 % (1 client) to +6 %
  (16 clients) for K3. The cause is not measured. Part of it is the
  lower clock (TC, below). **Correction (TD, 2026-12-06):** this fall is
  an artifact of the `t4_bench.py` load (batches of 50 queries, a new
  connection per request, about 2.5 s at 8 clients). With a closed-loop
  load, the gain is +30 to +43 % (K3) and +7 to +13 % (K2) at 1 to 96
  clients. See [td-scaling.md](td-scaling.md) §4.3.
- **Other TurboQuant sizes.** Only `bits2` was measured. bits1, bits1_5
  and bits4 use the same batch path (`score_precomputed_batch`); their
  gain is not measured.

Logs (`logs/`): `tb-2026-12-05.log` (the full test log),
`tb_build-2026-12-05.log`, `tb_results-2026-12-05.jsonl`,
`tb_raw-2026-12-05.jsonl.gz`, `tb_patch-2026-12-05.jsonl`. The `perf`
data files stay on the C240 in `~/tq-t2/results-2026-12-04/perf-TB*.data`.

## 7. Open items

- **TC: the clock drop** (2.11 to 1.76 GHz with the batch kernel).
  Done: the AVX-512 license 2 is the cause (optg 97 % of its cycles in
  license 2; stock 98.6 % in license 1). See
  [tc-avx512-license.md](tc-avx512-license.md).
- **The patch is local.** Branch `maxsim-option-a` of the scratch clone
  (not committed there; the gated diff is the patch file). Nothing is
  pushed. An upstream proposal to Qdrant is the user's decision.
- **Production use** needs a Qdrant build with the patch in the
  production image. Not planned.
