# TG: an AVX-512 VNNI kernel for the int8 prefetch (lever 7)

Status: **plan, 2026-12-08. Waits for the user's go.** Nothing is built
or changed.

**Legend for numbers.** **[measured]** = measured on our hosts.
**[estimate]** = a calculation or a judgement. **[source]** = read in
the Qdrant v1.19.2 tree on the C240 (`~/tq-build/stock`).

## 1. Why

The prefetch walks HNSW on the int8 copy of `pooled_rows` and
`pooled_cols`. It is the largest CPU part of a query: 72 ms per segment
query, cold and warm (TP) [measured]. The perf profile of T3 (8-client
K2 load, `nors`) [measured]:

| Share | Function | What it is |
|---|---|---|
| 38.2 % | `impl_score_dot_avx` | the AVX2 int8 dot product (C) |
| 19.5 % | `EncodedVectorsU8 … score_bytes` | the wrapper around each call |
| 10.9 % | `score_point_max_similarity` (int8) | the MaxSim loop |

Thus about 69 % of the prefetch CPU is the int8 MaxSim. A new kernel
alone acts on the 38.2 %. The wrapper (19.5 %) runs once per pair of
(query token, stored row), so only a change of the call shape removes
it.

## 2. Source facts

1. **The kernel** [source: `lib/quantization/cpp/avx2.c:25`]: per 32
   bytes `maddubs` (u8 × s8 → i16 sums of 2), two `cvtepi16_epi32`, two
   `add_epi32`. At dim 320: 10 loop passes, about 70 instructions, and a
   horizontal sum per call. Compiled with `-march=haswell` (`build.rs`):
   no AVX-512 code in this file.
2. **No saturation** [source: `encoded_vectors_u8.rs:95-97`]:
   `encode_value` clamps each code to 0–127, for the stored vectors and
   the query. A pair sum in `maddubs` is at most 2 × 127 × 127 =
   32,258 < 32,767. Thus `vpdpbusd` (no saturation, i32 accumulate)
   gives the same integer sums.
3. **Bit-identical floats.** The stock kernel converts the 8 i32 lanes
   to f32 and adds them in f32. The largest dot product is 320 × 127 ×
   127 = 5,161,280 < 2²⁴, so every partial sum is an exact integer in
   f32. An i32 sum converted once gives the same f32. The
   post-processing (`multiplier × score + offsets`) stays the same Rust
   code. Thus the scores must be bit-identical, and the test checks it.
4. **The call shape** [source: `quantized_multivector_storage/mod.rs:328`]:
   for each stored row of the point (32 rows), for each query token
   (about 16), one `score()` → `score_bytes` → feature check → parse of
   the row offset → C call → post-processing. About 512 calls per point.
5. **Dispatch** [source: `encoded_vectors_u8.rs:778-809`]:
   `is_x86_feature_detected!("avx2") && ("fma")` → AVX2, else SSE, else
   scalar. No AVX-512 path exists for int8.
6. The `optg` patch of TB adds `batches_score_points` (default `false`,
   true only for TurboQuant). TG builds on the `optg` tree, so one
   binary has both kernels.

## 3. The change (test build `optg7`)

Variants in one binary, chosen at start by environment variables (test
only; a production patch fixes the choice):

| Variable | Values | Effect |
|---|---|---|
| `QDRANT_U8_KERNEL` | `avx2` (stock), `vnni256`, `vnni512` | the dot-product kernel |
| `QDRANT_U8_MAXSIM` | `pair` (stock loop), `row` | the call shape |

1. **New C file `cpp/vnni.c`**, compiled with `-O3 -mavx512f -mavx512bw
   -mavx512vl -mavx512vnni` in its own `cc::Build` (the other files keep
   `-march=haswell`):
   - `impl_score_dot_vnni256`: `vpdpbusd` on 256-bit registers (AVX512VL).
     At dim 320: 10 instructions. 256-bit AVX-512 instructions can stay
     in a lower clock licence than 512-bit ones (to measure).
   - `impl_score_dot_vnni512`: `vpdpbusd` on 512-bit registers. At dim
     320: 5 instructions. Expected in licence 2 (about 1.76 GHz, as `optg`
     in TC).
   - `impl_score_dot_multi_*`: one stored row against N query tokens in
     one call (the row is loaded once; N i32 results).
   - A tail of 16 or 32 bytes for dims that are not a multiple of 64
     (`ALIGNMENT` is 16); dim 320 has no tail.
2. **Dispatch** in `score_bytes`: if the variable selects a VNNI kernel
   and `avx512vnni`, `avx512bw`, `avx512vl` are present, the VNNI kernel;
   else the stock path. The choice is read once at start.
3. **`row` shape**: in `score_point_max_similarity`, a gate as in TB
   (new trait method, default `false`, true for `EncodedVectorsU8` when
   `row` is set). Per stored row: parse the offset once, one
   `multi` call for all query tokens, the same post-processing per pair,
   the same max and sum. The hardware counters get the same totals as
   the stock loop.
4. **Tests in the crate:** every kernel against the scalar
   `impl_score_dot` on random codes 0–127, dims 16–1,024 (with tails);
   the results must be equal. `cargo test -p quantization`.

The int8 encoding does not change, so no collection needs a rebuild.

## 4. Steps

| Step | What | Where | Changes |
|---|---|---|---|
| G0 | Patch, crate tests, build | copy of the `optg` tree → `~/tq-build/optg7` (4 GB; `target/` reused, so only the changed crates and the link run again); offline container as TB | `~/tq-build` only |
| G1 | Kernel micro-benchmark: ns per pair, dim 320, 1 core, hot; clock and licence counters | host, the crate bench | none |
| G2 | Equality in Qdrant: prefetch on `tq50k_pooled` with each variant; ids and scores against the official binary, all 50 queries | `qdrant-pf` | its binary, for the test; official back at the end |
| G3 | Warm load: K1 (prefetch only) on `tq50k_pooled` and the split Xp1 at 1, 8, 32 clients; official, `avx2`/`row`, `vnni256`/`pair`, `vnni256`/`row`, `vnni512`/`pair`, `vnni512`/`row`; perf licence counters per variant | `qdrant-pf` | as G2 |
| G4 | One cold round of the best variant against the official binary (TF2 method: unmount /pftest, restart) | `qdrant-pf` | as G2 |

At the end: the official binary in `qdrant-pf`, baseline check (TF2
quality numbers), the run doc §5 with the results.

## 5. Expected effect [estimate]

- Kernel only (`pair`): the 38.2 % part falls by 2–3 ×. The int8 walk:
  72 → 50–60 ms per segment query.
- Kernel + `row`: the wrapper part also falls. The int8 walk: 72 →
  30–45 ms per segment query.
- Risk: `vnni512` lowers the clock of the core (licence 2). Then the
  other work on that core (HNSW walk, HTTP, rerank) also runs slower.
  `vnni256` can avoid that; G3 decides.

## 6. Effect on data and services

- No collection changes; no rebuild; no production request.
- `qdrant-pf` (test instance on /pftest) runs the test binary during
  G2–G4.
- The two disk formats (`sg-format-sdi`, `sg-format-sdf`) run in the
  drives themselves; the build and the tests do not touch `sdf`, `sdi`,
  or `tank`.
- `tank` gets no I/O.
