# MaxSim kernel: what the Qdrant source does (2026-12-04)

Source: Qdrant tag `v1.19.2`, commit `016542aa5deb` (the same commit as
[`../../components/qdrant-internals.md`](../../components/qdrant-internals.md)),
shallow clone read on 2026-12-04. Paths are relative to `lib/`.

The main reference is now §7.6 of `qdrant-internals.md` ("The cost of
one pair", "The batch kernel that MaxSim does not use", "Binary
multivector"), which holds these facts together with the rest of the
quantization chapter. This document keeps the record of the check.

Purpose: T4 and T4b showed that the rerank of about 144 candidate pages
costs about 114 ms of CPU per query with TurboQuant 2-bit (60 ms with
binary), less than 1 % of the measured VNNI peak of the C240. Before
this check, the explanation ("one function call per token pair") was an
inference from the `perf` function names. This document replaces the
inference with the source.

## 1. The MaxSim loop

`segment/src/vector_storage/quantized/quantized_multivector_storage/mod.rs`,
`score_point_max_similarity` (line 328; the in-RAM and mmap path, the
function in the T4 `perf` profiles):

```rust
self.quantized_storage.for_each_batch(&offsets, |_, vector| {     // each page token
    for (query_idx, query) in query.iter().enumerate() {           // each query token
        let sim = self.quantized_storage.score(query, &vector, hw_counter);
        if max_sim[query_idx] < sim { max_sim[query_idx] = sim; }
    }
});
max_sim.into_iter().sum()
```

- The page token is the outer loop, the query token the inner loop.
  So each page token's codes are read from memory once and stay in L1
  for the about 17 query tokens.
- `score()` is called **once per (query token, page token) pair**: about
  21,000 calls per page, about 3 M per query.

## 2. One `score()` call, TurboQuant

`quantization/src/encoded_vectors_tq.rs` `score` (line 445) →
`score_bytes` (594) → `turboquant/quantization.rs` `score_precomputed`
(574):

1. `hw_counter` increment.
2. `split_vector`: codes and the per-vector extras.
3. `raw_dotprod`: `match` on the bit width → `QuerySimd::dotprod`
   (`turboquant/simd/query/mod.rs:298`) → `dotprod_raw_best` (353):
   `match` on the SIMD backend → `dotprod_raw_avx512_vnni`
   (`x64.rs:601`).
4. `postprocess`: `scale · (raw − bias)`, i64 → f32.
5. `score_from_raw_dot` (`quantization.rs`): `match` on the distance;
   for Cosine/Dot `(raw_dot + ec_correction) · scaling_factor`, **one add
   and one multiply**.

The correction itself is cheap. The 28–33 % that `perf` shows for
`score_precomputed` is the call chain around the kernel (steps 1–5 and
the inlined parts), not the arithmetic of the correction [the split of
time inside that function is not measured].

## 3. The kernel, 2-bit (`QuerySimd<4, 2>`), dim 320

`x64.rs`: `dotprod_raw_avx512_vnni` (601) → `accumulate_avx512::<1>` →
`Acc512::accumulate` (per 64-byte block) → `reduce_avx512` (774).

- The page token has 80 B of codes (4 codes of 2 bits per byte). The
  query is 2 bytes per dimension, stored as 4 × 2 = 8 "planes" of 80 B,
  each padded to 128 B.
- Per 64-byte block: 8 query-plane loads, 1 code load, and for each of
  the 4 code positions: `and` (mask), `vpshufb` (codebook lookup), 2 ×
  `VPDPBUSD`, shift.
- 80 B = 1 full block + a 16-byte tail. The tail is a masked load of a
  full 64-byte block: 48 of its 64 lanes are padding.

Per (query token, page token) pair:

| Item | Count |
|---|---|
| Blocks | 2 (1 full, 1 tail with 25 % useful lanes) |
| `VPDPBUSD` | 16, of which about 10 do useful work (62.5 %) |
| Query-plane loads (64 B each, from L1) | 16 (1 KB) |
| Code loads | 2 |
| Unpack of the page token's codes (`and` + `vpshufb` + shift) | 8 + 8 + 8 |
| Horizontal reduction of the accumulators to one i64 | 1 (`reduce_fused_512`) |
| `match` dispatches (bit width, backend, distance) | 3 |
| Function calls that do not inline (`score` through the `target_feature` kernel) | several |

The unpack of a page token's codes is repeated for every query token:
about 17 times per page token. The reduction to one number is also per
pair. Only about 10 of the about 80 instructions of the kernel body are
useful multiply-adds [instruction count from the source, not from a
disassembly].

## 4. A batch kernel exists, but MaxSim does not use it

`quantization.rs:594` `score_precomputed_batch` and
`QuerySimd::dotprod_batch` (`mod.rs:311`) → `dotprod_batch_avx512_vnni`
(`x64.rs:638`): one query against a **run of vectors stored back to
back**. It scores groups of 4 vectors (`GROUP_512`) with one query-block
load per group, and applies the extras in a second pass over a sub-run
of 64 vectors (`SCORE_SUB_RUN`). The source comment says: "Scoring a
contiguous run in one call lets the kernels amortize their per-call
setup and share the query loads across vectors."

It is used by `score_points` (`encoded_vectors_tq.rs:464`), the
single-vector search path. The multivector MaxSim path calls `score()`
per pair instead. A page's token vectors are stored contiguously (the
multivector storage keeps "a run of `count` quantized sub-vectors stored
contiguously"), so the batch kernel could score one query token against
all of a page's tokens in one call.

## 5. Binary (production)

`quantization/src/encoded_vectors_binary.rs` `xor_popcnt` (line 159):
for each pair, a runtime check `is_x86_feature_detected!("sse4.2")`,
then a call into the C function `impl_xor_popcnt_sse_uint128` (an FFI
call, so it cannot inline), over 128-bit chunks. There is no AVX-512
path for the binary popcount. The MaxSim loop is the same per-pair loop
as in §1.

## 6. What this changes in the earlier explanation

| Earlier statement (inference) | Source |
|---|---|
| One function call per token pair | **Confirmed.** |
| Each page token is loaded 17 times | **Partly wrong.** The loop order keeps the page token in L1; it is loaded from L1 per pair, not from memory. The **unpack** (`and` + `vpshufb` + shift) is repeated per pair: confirmed. |
| The query is in registers | **Wrong for the per-pair path.** The 1 KB of query planes is loaded from L1 again for every pair. |
| The correction is a scalar call per pair | **Confirmed**, but it is only one add and one multiply; the cost is the call chain around it. |
| Binary uses an SSE kernel | **Confirmed:** `impl_xor_popcnt_sse_uint128`, through FFI, with a feature check per call. |
| New | The tail block wastes 75 % of its lanes at dim 320 (80 B = 64 + 16). |
| New | A batch kernel for one query against many vectors exists and is not used by MaxSim. |

## 7. Ways to a faster MaxSim, from the source

| Change | Where | What it removes |
|---|---|---|
| A. Call `score_precomputed_batch` for each query token over the page's whole run of tokens | `score_point_max_similarity` | the per-pair call chain and dispatch; query loads shared over 4 vectors. The unpack is still per pair. Small change. |
| B. A MaxSim kernel over a tile of query tokens × page tokens | new kernel in `turboquant/simd/query/x64.rs` | also the repeated unpack (once per page token) and most query loads; the max and the correction in vector form |
| C. A wider binary kernel | `encoded_vectors_binary.rs` | the FFI call and the 128-bit width. The C240 CPU (Xeon Gold 6252, Cascade Lake) has **no** `avx512_vpopcntdq` and no `avx512_bitalg` (checked in `/proc/cpuinfo`), so a 512-bit popcount needs a `vpshufb` nibble-table method; the gain is smaller |

Each one needs a test that its scores equal the per-pair scores (the
source already has `dotprod_batch_matches_dotprod` as a model), and a
benchmark on the C240.
