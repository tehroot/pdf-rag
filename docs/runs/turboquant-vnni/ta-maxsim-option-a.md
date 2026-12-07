# TA: MaxSim option A, built and measured (2026-12-04)

Not in the plan. The user asked on 2026-12-04: "build the change then and
then test/run it". Design: [maxsim-option-a.md](maxsim-option-a.md).
Host: C240 `vector-store`, `10.40.0.167`. Claude ran all commands.

State: **done.** Build 19:45–20:08 (rc=0); test 20:09:18–23:10:58 (unit `tq-ta`, rc=0). Official binary back in `qdrant-tq`, `original` back to binary, baseline check PASS.

## 1. Purpose

Option A changes `score_point_max_similarity` so that it makes one
`score_points` call per query row over the rows of a page, in place of
one `score()` call per (query row, page row) pair. TurboQuant then takes
its batch kernel (`score_precomputed_batch`). Questions:

1. **Equal results?** The scores must be the same as before (expected
   bit-identical; maxsim-option-a.md §7).
2. **How much faster** is the rerank (K3) and the service query (K2) at
   TurboQuant 2 bits? What does `perf` show now?
3. **No loss for binary?** Binary has no batch `score_points` in 1.19.2;
   option A only turns the loop order there.

## 2. The change

Patch: [`scripts/qdrant-1.19.2-maxsim-option-a.patch`](scripts/qdrant-1.19.2-maxsim-option-a.patch)
(one function, `lib/segment/src/vector_storage/quantized/quantized_multivector_storage/mod.rs`,
+21 −12 lines). Base: tag `v1.19.2`, commit `016542aa5deb`. The patched
tree is on the local branch `maxsim-option-a` of the scratch clone;
nothing is pushed anywhere.

```rust
let mut scores: SmallVec<[ScoreType; 8]> = SmallVec::new();
scores.resize(offsets.len(), 0.0);
let mut sum: ScoreType = 0.0;
for inner_query in query {
    self.quantized_storage.score_points(inner_query, &offsets, &mut scores, hw_counter);
    let mut max_sim = ScoreType::NEG_INFINITY;
    for &sim in scores.iter() { if max_sim < sim { max_sim = sim; } }
    sum += max_sim;
}
sum
```

`cargo check -p segment` passed on the Mac (Rust 1.97 stable) before the
build.

## 3. The build

Script: [`scripts/ta_build.sh`](scripts/ta_build.sh).

- **Offline.** The C240 reaches crates.io and Docker Hub, but not GitHub
  (allowlist egress), and Qdrant has two GitHub dependencies
  (`qdrant/tonic`, `tikv/raft-rs`). So `cargo vendor --locked` ran on the
  Mac (1.3 GB of crates), and the tree went to the C240 as one 180 MB
  archive. The build runs with `--offline --locked` in a container with
  `--network none`.
- **Toolchain:** image `rust:1.98.1-bookworm` (the Rust version of the
  official Dockerfile, `cargo-chef:latest-rust-1.98.1-bookworm`).
- **protoc:** the first build stopped at `prost-wkt-types`: no `protoc`.
  The container has no apt access (`deb.debian.org` is not on the
  allowlist). The official protoc 21.12 linux-x86_64 release (the version
  of Debian bookworm's `protobuf-compiler`) was downloaded on the Mac and
  unpacked in each tree as `.protoc/`.
- **Profile:** `release` (`lto = "fat"`, `codegen-units = 1`), as the
  official image. **Differences from the official build:** no `mold`
  linker, no `stacktrace` feature (needs `libunwind-dev`), the same "no
  `target-cpu`" as the official build.
- **Two trees, built at the same time** (48 jobs each): `stock` (the
  patch reversed with `patch -R`) and `opta` (patched). A difference
  between them is the patch; a difference between `official` and `stock`
  is the build.

## 4. The test

Script: [`scripts/ta_run.sh`](scripts/ta_run.sh); comparison:
[`scripts/ta_compare.py`](scripts/ta_compare.py).

- The binary goes into the stopped `qdrant-tq` container with
  `docker cp`; the container keeps its volumes, ports and limits. The
  official binary is saved first and goes back at the end.
- **Part 1:** `original` → TurboQuant `bits2`, `always_ram: true` (O3 of
  T4), one rebuild. Then measure `official`, `stock`, `opta`, `stock`,
  `opta` (the repeats show the run-to-run noise).
- **Part 2:** `original` → binary (production config), one rebuild. Then
  measure `official`, `stock`, `opta`.
- A measurement = `t4_bench.py LABEL nors` (K3 warm quality with
  scores, K3 at 1/8/16 clients, K2 at 1/8/16 clients) + `perf stat` and
  `perf record` under an 8-client K3 load, as in T4.
- `ta_compare.py`: for each config and query kind, are the ids and the
  scores of every binary equal to those of the first?
- End: the official binary back, baseline check.

## 5. Effect on the host

| Kind | What |
|---|---|
| **Changed** | `qdrant-tq`: its binary (three binaries in turn; the official one at the end). `tq50k`: two rebuilds (bits2, then binary). |
| **New files** | `~/tq-build/` (source trees, `target/`, binaries; about 10–20 GB). Image `rust:1.98.1-bookworm`. |
| **Only read** | Production Qdrant gets no request. `tank` gets no I/O. |
| **Load** | Two parallel release builds (up to 96 threads); then two rebuilds of `tq50k` and the query load. |

## 6. Results

### 6.1 Build (19:42–20:08)

| Try | Result |
|---|---|
| 1 (unit `tq-ta-build`, 19:42) | both trees: rc 101 after about 71 s: `prost-wkt-types` build script: "Could not find `protoc`" |
| 2 (unit `tq-ta-build2`, 19:45) | **both rc 0**: `stock` 1,295 s, `opta` 1,385 s ("Finished `release` profile [optimized] target(s) in 23m 04s"). No compiler warning in the patched function. |

Binaries (`~/tq-build/bin/`, sha256):

| Binary | Size | sha256 (first 16) |
|---|---|---|
| `qdrant-official` (from the image, saved at the start of the test) | — | `984f46488bca713d` |
| `qdrant-stock` | 91,531,144 B | `ed0aa7756bcb3b9f` |
| `qdrant-opta` | 91,513,440 B | `0f92183f57b206ac` |

A watcher on the Mac stopped once on "Network is unreachable" to the
firewall jump host (19:53); the build was not affected. The watchers now
ignore a failed SSH connection.

### 6.2 Part 1: TurboQuant bits2 (20:09–21:45)

**Rebuild.** PATCH at 20:09:37 with the official binary; green after
4,756 s (79 min, 21:28:53). T4 O3 took about the same. Check P PASS: both
indexed segments show `{"turbo": {"always_ram": true, "bits": "bits2"}}`.
Qdrant RSS before the measurements: 7.6–7.9 GB for all five (no change
from the patch).

**Equal results (question 1): yes.** `ta_compare.py` reports
"DIFFERENT" for every pair, but its test is exact list equality. The
check [`scripts/ta_ties.py`](scripts/ta_ties.py) separates the two
causes:

| Pairs (all 10 pairs of the 5 runs) | K3 | K2 |
|---|---|---|
| Lists exactly equal | 39–45 of 50 | 38–45 of 50 |
| Score lists equal, position by position | **50 of 50** | **50 of 50** |
| Equal up to the order of tied scores | **50 of 50** | **50 of 50** |
| Largest score difference | 0 | 0 |

The differences are only tied pages that change places. They occur
between two runs of the same binary (`stock` against `stock-r`: 40 of 50
exact) as often as between `stock` and `opta` (39 of 50). Thus the patch
gives bit-identical scores. The top-1 values of the table below (0.78 or
0.80) move with the tie order, not with the binary.

**K3, the rerank alone (question 2).**

| Binary | top-1 vs G2 | warm p50 | 1 client q/s | 1 client p50 | 8 clients q/s | 16 clients q/s |
|---|---|---|---|---|---|---|
| official | 0.78 | 0.114 s | 8.68 | 0.112 s | 53.95 | 84.69 |
| stock | 0.80 | 0.121 s | 8.24 | 0.118 s | 50.80 | 79.80 |
| **opta** | 0.80 | 0.095 s | **10.89** | **0.092 s** | 59.45 | 87.94 |
| stock-r | 0.80 | 0.114 s | 8.98 | 0.109 s | 56.30 | 78.77 |
| **opta-r** | 0.78 | 0.086 s | **11.26** | **0.088 s** | 63.87 | 87.88 |

Means of the two runs, `opta` against `stock`: 1 client 11.08 against
8.61 q/s (**+29 %**), p50 0.090 against 0.114 s (**−21 %**); 8 clients
61.7 against 53.6 q/s (+15 %); 16 clients 87.9 against 79.3 q/s (+11 %).
The run-to-run noise of one binary is up to 9 % (`stock` 8 clients: 50.8
and 56.3). `official` and `stock` are in the same range: the local build
is equal to the official build.

**CPU per query** (8-client K3 load, `perf stat` 20 s; queries in the 20 s
= load queries ÷ 45 × 20; the load counts are in steps of 50 queries, so
about ±2 %):

| Binary | Load queries in 45 s | task-clock | CPU per query | Cycles per query | Instructions per query | GHz | IPC |
|---|---|---|---|---|---|---|---|
| official | 2,300 | 115.5 s | 113.0 ms | 238 M | 630 M | 2.11 | 2.64 |
| stock | 2,300 | 115.9 s | 113.4 ms | 240 M | 638 M | 2.11 | 2.66 |
| **opta** | 2,750 | 104.7 s | **85.7 ms** | **150 M** | **319 M** | **1.76** | 2.12 |
| stock-r | 2,300 | 117.0 s | 114.4 ms | 242 M | 639 M | 2.11 | 2.65 |
| **opta-r** | 2,700 | 103.5 s | **86.3 ms** | **151 M** | **321 M** | **1.75** | 2.12 |

`opta` against `stock` (means): instructions per query **−50 %**, cycles
per query **−37 %**, CPU time per query **−24 %**. The CPU time falls less
than the cycles because the clock falls from 2.11 to 1.76 GHz (−17 %)
under the `opta` load. The probable cause is the AVX-512 frequency
license of Cascade Lake: the batch kernel runs a denser stream of 512-bit
instructions. This cause is not verified here (no frequency-license
counter was read); TC verified it later.

The NUMA placement of the Qdrant memory changes at each restart
(`numastat`: node 0 / node 1 = 6.2/2.3 GB for `official`, 6.9/1.5 for
`stock`, 2.0/6.5 for `opta`, 1.6/6.8 for `stock-r`, 1.5/6.8 for
`opta-r`). `stock-r` has the placement of `opta` and is not faster, so
the placement does not explain the difference.

**perf, top symbols** (8-client K3 load, 10 s, `--no-children`):

| Symbol | official | stock | opta | stock-r | opta-r |
|---|---|---|---|---|---|
| `QuerySimd<4,2>::dotprod_raw_avx512_vnni` (the per-pair kernel) | 54.3 % | 53.0 % | — | 53.4 % | — |
| `TurboQuantizer::score_precomputed` | 27.7 % | 28.3 % | — | 27.7 % | — |
| `QuerySimd<4,2>::dotprod_raw_best` | 7.2 % | 7.2 % | — | 7.3 % | — |
| `QuerySimd<4,2>::dotprod_batch_avx512_vnni` (the batch kernel) | — | — | **72.1 %** | — | **72.1 %** |
| `TurboQuantizer::score_precomputed_batch` | — | — | 13.7 % | — | 13.6 % |
| `QuantizedMultivectorStorage<EncodedVectorsTQ…>` (MaxSim loop) | 9.1 % | 9.7 % | 8.2 % | 9.9 % | 8.0 % |
| `EncodedVectorsTQ<QuantizedRamStorage>` (`score_points`) | — | — | 2.9 % | — | 3.1 % |
| JSON parse and other | < 1 % | < 1 % | < 1 % | < 1 % | < 1 % |

With the patch, MaxSim goes into the batch kernel, as expected
(maxsim-option-a.md §5). The kernel share rises from 61 % (raw + best)
to 72 %, and the per-pair dispatch (`dotprod_raw_best`) is gone. The
per-pair postprocess part (`score_precomputed`, 28 %) becomes 14 %
(`score_precomputed_batch`).

**K2, the service shape: no gain, about 6 % slower at 1 client.**

| Binary | top-1 vs R | warm p50 | 1 client q/s | 1 client p50 | 8 clients q/s | 16 clients q/s |
|---|---|---|---|---|---|---|
| official | 0.78 | 1.674 s ¹ | 3.11 | 0.317 s | 21.89 | 32.71 |
| stock | 0.78 | 0.316 s | 3.11 | 0.314 s | 20.68 | 32.37 |
| opta | 0.78 | 0.339 s | 2.93 | 0.335 s | 20.83 | 30.52 |
| stock-r | 0.80 | 0.316 s | 3.11 | 0.314 s | 22.75 | 35.91 |
| opta-r | 0.78 | 0.333 s | 2.95 | 0.330 s | 21.31 | 33.34 |

¹ The first K2 pass after the rebuild. The prefetch rescores the f32
pooled vectors from `wdtest` (`rescore: true`), and their cache was
empty. The later passes of the same binary are at 0.317 s.

At 1 client, the result is stable: 3.11, 3.11, 3.11 q/s (no patch)
against 2.93, 2.95 (patch); p50 +18 ms (+6 %). At 8 and 16 clients, the
noise (up to 11 %) is larger than the difference.

The rerank of K2 scores the same candidate set C as K3, so it is
about 25 ms faster with the patch. Thus the K2 prefetch must be about
40 ms slower. **This is an inference; it is not measured yet.** The
prefetch is HNSW (`hnsw_ef` 128) on `pooled_rows` and `pooled_cols`,
which are int8 multivectors (32 rows per page). Each HNSW step calls
`score_point_max_similarity`, so the patch changes this path too. Int8
has no batch `score_points`: the trait default
(`lib/quantization/src/encoded_vectors.rs:79-90`) calls `score()` once per
row. Thus the int8 path gets the same number of `score()` calls. The
difference is the loop around them. Before the patch, one
`for_each_batch` per page gets each page row once, and all query rows
use it. With the patch, there is one `score_points` call and one
`for_each_batch` per query row (about 20 per page), and each page row is
got again for each query row. The heap allocations do not change: both
versions build `offsets`; the old `max_sim` (query length) becomes
`scores` (page length). With only 32 rows per page, the fixed cost per
`for_each_batch` call is not small against the work. The check: `perf`
under a K2 load, `stock` against `opta` (§7).

### 6.3 Part 2: binary (21:45–23:10)

**Rebuild.** PATCH at 21:45:14 with the official binary; green after
4,651 s (78 min, 23:02:45). Check P PASS: both indexed segments show
`{"binary": {"always_ram": true}}`. Qdrant RSS 5.1–5.7 GB.

**Equal results: yes.** `ta_ties.py`: for all 3 pairs, K3 and K2, the
score lists are equal for 50 of 50 queries, also up to tie order. Exact
list equality is only 28–34 of 50, because the binary scores have more
ties (`ties_in_top10_mean` 0.9) than bits2 (0.42). `official` against
`stock` (no patch in either) has the fewest exact matches (28 of 50).

**K3, the rerank alone: the patch makes binary slower.**

| Binary | top-1 vs G2 | warm p50 | 1 client q/s | 1 client p50 | 8 clients q/s | 16 clients q/s |
|---|---|---|---|---|---|---|
| official | 0.58 | 0.068 s | 14.66 | 0.068 s | 69.86 | 99.41 |
| stock | 0.60 | 0.068 s | 15.90 | 0.063 s | 68.90 | 101.27 |
| **opta** | 0.60 | 0.080 s | **12.35** | **0.080 s** | 63.54 | 86.47 |

`opta` against `stock`: 1 client −22 % q/s, p50 +17 ms (+27 %);
8 clients −8 %; 16 clients −15 %. Part 2 has one run of each binary, so
there is no repeat to show the noise. The part 1 noise (up to 9 %) is
smaller than the 1-client and 16-client differences.

**CPU per query** (same method as §6.2):

| Binary | Load queries in 45 s | task-clock | CPU per query | Cycles per query | Instructions per query | GHz | IPC |
|---|---|---|---|---|---|---|---|
| official | 3,250 | 88.3 s | 61.2 ms | 124 M | 417 M | 2.03 | 3.35 |
| stock | 3,200 | 84.2 s | 59.2 ms | 119 M | 391 M | 2.00 | 3.30 |
| **opta** | 2,800 | 102.6 s | **82.5 ms** | **184 M** | **506 M** | 2.23 | 2.75 |

`opta` against `stock`: CPU per query **+39 %**, cycles +55 %,
instructions +29 %. The clock rises (2.00 to 2.23 GHz) and IPC falls
(3.30 to 2.75).

**perf, top symbols** (8-client K3 load, 10 s, `--no-children`):

| Symbol | official | stock | opta |
|---|---|---|---|
| closure in `QuantizedMultivectorStorage<EncodedVectorsBin…>::score_point_max_similarity` (the old per-page loop) | 41.8 % | 44.9 % | — |
| `QuantizedMultivectorStorage<EncodedVectorsBin…>` function (MaxSim) | 6.9 % | 7.3 % | **35.9 %** |
| closure in the `EncodedVectorsBin` trait-default `score_points` (`for_each_batch` on `QuantizedRamStorage`) | — | — | **32.6 %** |
| `impl_xor_popcnt_sse_uint128` (C, FFI) | 30.5 % | 27.3 % | 17.9 % |
| `BitsStoreType::xor_popcnt` for `u8` | 17.5 % | 17.5 % | 11.6 % |

The XOR-popcount work (the two `xor_popcnt` symbols) takes 45–48 % of
the CPU time without the patch and 30 % with it. The same work at +39 %
CPU per query gives about the same CPU time for it (0.45 × 59 = 27 ms
against 0.30 × 83 = 25 ms). Thus the added CPU time is all loop
overhead: the per-query-row `score_points` call, its `for_each_batch`
closure, and the per-row write to `scores` and the max over it.

**K2, the service shape.**

| Binary | top-1 vs R | warm p50 | 1 client q/s | 1 client p50 | 8 clients q/s | 16 clients q/s |
|---|---|---|---|---|---|---|
| official | 0.62 | 0.347 s | 3.77 | 0.261 s | 25.03 | 34.41 |
| stock | 0.60 | 0.274 s | 3.67 | 0.267 s | 25.52 | 40.09 |
| **opta** | 0.60 | 0.335 s | **2.95** | **0.333 s** | 21.41 | 30.43 |

`opta` against `stock`: 1 client −20 % q/s, p50 +66 ms; 8 clients −16 %;
16 clients −24 %. The rerank part of K2 is the K3 work (+17 ms at
1 client). Thus about +50 ms comes from the prefetch. In part 1 this
part was about +40 ms. The prefetch is the same in both parts (int8
pooled), and part 2 shows directly that the patch makes a quantization
without a batch `score_points` slower. This supports the inference of
§6.2, but it is still not a direct measurement of the prefetch.

### 6.4 End (23:10)

- The official binary is back in `qdrant-tq` (sha256 `984f46488bca713d`,
  checked with `docker exec` after the end).
- `tq50k` is green with `original` = `{"binary": {"always_ram": true}}`.
  Baseline check PASS ("config equals the config after part 1").
- `ta_compare.py` printed "differences found": its exact-equality test
  fails on tie order (see above); `ta_ties.py` shows equal scores.
- Unit `tq-ta` is inactive (rc=0). Nothing else on the host changed.
  `~/tq-build/` (source trees, `target/`, binaries) stays for a later
  build.

### 6.5 Summary

| Question | Answer |
|---|---|
| 1. Equal results? | **Yes.** All score lists are equal (50 of 50, K3 and K2, bits2 and binary). Only tied pages change places, as between two runs of one binary. |
| 2. Faster at bits2? | **The rerank: yes.** K3 1 client +29 % q/s, p50 −21 % (0.114 to 0.090 s); CPU per query −24 % (114 to 86 ms); instructions −50 %. The batch kernel takes 72 % of the CPU time. **The service query: no.** K2 1 client −6 % (3.11 to 2.94 q/s). |
| 3. No loss for binary? | **No, there is a loss.** K3 1 client −22 % q/s, CPU per query +39 %; K2 1 client −20 %. The cause is loop overhead (perf): the same XOR-popcount work, more call and loop work around it. |

Option A as built is not a general improvement. It helps the TurboQuant
rerank. It slows every quantization that has no batch `score_points`:
binary in the rerank (measured) and, by inference, the int8 pooled
prefetch of K2. A gated version uses the new loop only when the storage
has a batch `score_points` (only TurboQuant in 1.19.2), and keeps the old
loop for the others. With that version, expected but not measured: K3
bits2 as `opta`, binary and the int8 prefetch as `stock`, so K2 bits2
about 25 ms faster than `stock`.

Logs (`logs/`): `ta-2026-12-04.log` (the full test log),
`ta_build-2026-12-04.log` (both builds), `ta_results-2026-12-04.jsonl`,
`ta_raw-2026-12-04.jsonl.gz` (all K3/K2 results with scores),
`ta_patch-2026-12-04.jsonl`. The `perf` data files stay on the C240 in
`~/tq-t2/results-2026-12-04/perf-TA*.data`.

## 7. Open items

- **A gated option A.** Use the new loop only for a storage with a batch
  `score_points`. Then build, and measure bits2 and binary again (two
  rebuilds of `tq50k`, about 2.6 h).
- **Prove the K2 cause.** `perf` under a K2 load, `stock` against `opta`,
  to measure the int8 prefetch directly. The gated version removes the
  need if K2 then becomes faster.
- **The clock falls with the batch kernel** (2.11 to 1.76 GHz, §6.2).
  Verified in TC: the cause is AVX-512 license 2. See
  [tc-avx512-license.md](tc-avx512-license.md).
- **`ta_compare.py` needs exact equality.** With score ties, use
  `ta_ties.py`.
