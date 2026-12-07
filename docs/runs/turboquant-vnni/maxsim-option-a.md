# MaxSim option A: one batch call per query row (design note, 2026-12-04)

Status: **a description only.** Nothing is built, changed or measured.
A test needs a plan and the user's approval.

Source: Qdrant `v1.19.2`, commit `016542aa5deb`. Paths are relative to
`lib/`. Background: [`qdrant-internals.md`](../../components/qdrant-internals.md)
§7.5 (TurboQuant, the codebook, the planes) and §7.6 (the MaxSim loop,
"The cost of one pair"); the source check
[`maxsim-source-check.md`](maxsim-source-check.md).

Terms in this note:
- **row**: one token vector (320 dims). A page has about 1,256 rows; a
  query has 14–20 rows.
- **pair**: one (query row, page row). A page costs about 17 × 1,256 ≈
  21,000 pairs.
- **run**: rows that are stored back to back. The rows of one page are
  one run in the flat row store (`quantized_multivector_storage/mod.rs:38-41`).
- **stride**: the bytes of one stored row: codes + extras. For 2 bits at
  320 dims: 80 B of codes + 8 B of extras = 88 B.

## 1. The idea in one sentence

Change the MaxSim loop so that, for each query row, it calls the
storage's existing **batch** scoring function once for the whole page,
in place of one `score()` call for each pair.

## 2. Today

`score_point_max_similarity` (`segment/src/vector_storage/quantized/quantized_multivector_storage/mod.rs:328-352`):

```rust
let offset = self.offsets.get_offset(point_id);
let offsets: SmallVec<[_; 8]> = (offset.start..offset.start + offset.count).collect();
let mut max_sim: SmallVec<[_; 8]> = SmallVec::new();
max_sim.resize(query.len(), ScoreType::NEG_INFINITY);

self.quantized_storage.for_each_batch(&offsets, |_, vector| {     // each page row
    for (query_idx, query) in query.iter().enumerate() {           // each query row
        let sim = self.quantized_storage.score(query, &vector, hw_counter);
        if max_sim[query_idx] < sim { max_sim[query_idx] = sim; }
    }
});
max_sim.into_iter().sum()
```

Each `score()` runs the full call chain of §7.6 ("The cost of one pair",
steps 1–8) for one pair.

## 3. The change

```rust
let offset = self.offsets.get_offset(point_id);
let rows: SmallVec<[PointOffsetType; 8]> = (offset.start..offset.start + offset.count).collect();
let mut scores: SmallVec<[ScoreType; 8]> = SmallVec::new();   // one score per page row
scores.resize(rows.len(), 0.0);

let mut sum = 0.0;
for query_row in query {                                        // each query row
    // one call scores this query row against ALL rows of the page
    self.quantized_storage.score_points(query_row, &rows, &mut scores, hw_counter);
    sum += scores.iter().copied().fold(ScoreType::NEG_INFINITY, ScoreType::max);
}
sum
```

- The **loop order turns around:** the query row is now the outer loop,
  the page rows the inner work.
- `score_points` is a method of the `EncodedVectors` trait
  (`quantization/src/encoded_vectors.rs:79`). The field
  `quantized_storage` has the bound `QuantizedStorage: EncodedVectors`
  (`quantized_multivector_storage/mod.rs:75-78`), so the method is
  available with no other change.
- The two `SmallVec`s with inline size 8 go to the heap for a page of
  about 1,256 rows. Today's code already does this for `offsets`. The
  `scores` buffer (about 5 KB) adds one more allocation per page; a
  buffer that is kept between pages removes it.

## 4. What `score_points` does for TurboQuant

`EncodedVectorsTQ::score_points` (`quantization/src/encoded_vectors_tq.rs:464-501`):

```rust
if !TStorage::prefers_run_scoring(offsets) {
    self.for_each_batch(offsets, |i, vector| {                 // fallback: per row
        scores[i] = self.score_bytes(True, query, &vector, hw_counter);
    });
    return;
}
hw_counter.cpu_counter().incr_delta(offsets.len() * self.quantized_vector_size());   // once
let stride = self.quantized_vector_size();
self.encoded_vectors.for_each_run(offsets, |first, count, bytes| {
    self.quantizer.score_precomputed_batch(query, &bytes, stride, &mut scores[first..first + count]);
});
if self.metadata.vector_parameters.invert { for score in scores { *score = -*score; } }
```

### 4.1 The gate: `prefers_run_scoring`

`quantization/src/encoded_storage.rs:103-106`:

```rust
Self::prefers_contiguous_reads()
    || (Self::is_in_ram_or_mmap() && offsets_worth_batch_scoring(offsets))
```

`offsets_worth_batch_scoring` (`encoded_storage.rs:204-230`) returns
`true` when the mean run length is at least `BATCH_SCORE_MIN_MEAN_RUN`
= 3 (line 185; "measured crossover is 2.0–3.6"). The rows of one page
are consecutive, so the check takes its O(1) path: `last − first =
len − 1` → `true`. **A page always passes the gate** (it has far more
than 3 rows).

### 4.2 The read: `for_each_run`

The run is the page. The storage gives its bytes as one slice:

| Storage | Source | Read |
|---|---|---|
| RAM (`always_ram: true`) | `segment/src/vector_storage/quantized/quantized_ram_storage.rs:175-187` | `consecutive_runs(offsets)` → `self.vectors.get_many(start, len)`: one borrowed slice per run |
| mmap (`always_ram: false`) | `quantized_storage.rs:342-…` | one read of the range `size × start .. size × (start + len)` per run |
| io_uring | `quantized_storage.rs:353-363` | all runs of the batch in flight together, one read per run |

For a chunked storage a run can end at a chunk boundary, so a page can
come as one or a few runs [inference from the chunked layout; not
checked per storage]. Each run is scored on its own; the result is the
same.

### 4.3 The batch kernel: `score_precomputed_batch`

`quantization/src/turboquant/quantization.rs:594-650`. It works in
**sub-runs of 64 rows** (`SCORE_SUB_RUN`, line 101: "64 vectors of up to
512 bytes stay in L1 between the kernel pass and the extras pass"). Per
sub-run, two passes:

**Pass 1, the kernel:** `QuerySimd::dotprod_batch` (`simd/query/mod.rs:311`)
→ `dotprod_batch_avx512_vnni` (`simd/query/x64.rs:638`). A 2-bit row has
80 B of codes, not more than `INTERLEAVE_MAX_BYTES` = 4 × 64 = 256 B
(line 800), so the kernel takes the **interleaved group** path:

```rust
for group in groups of GROUP_512 = 4 rows {
    accs = accumulate_avx512::<4>(data + v * stride, stride);   // 4 rows in one block loop
    for each of the 4 rows: out = postprocess(reduce_avx512(acc));
}
for the last (count mod 4) rows: accumulate_avx512::<1>, reduce, postprocess
```

Inside `accumulate_avx512::<4>` (`x64.rs`, after line 700), for each
64-byte block:

```rust
let query = QueryBlock512::load(&self.planes, offset);          // 8 plane loads, ONCE per group
for (v, acc) in accs.iter_mut().enumerate() {                   // 4 rows
    let codes = _mm512_loadu_si512(data.add(v * stride + offset));   // (masked in the tail block)
    acc.accumulate(codes, query);                               // and, vpshufb, 2 × VPDPBUSD, shift; × 4 code positions
}
```

- The query block is loaded **once for 4 rows**.
- `GROUP_512` = 4 because "4 × 4 accumulators plus the query block,
  codebook and mask fit the 32 ZMM registers without spilling" (line
  790).
- The reduction is **not** shared at 2 bits: "Reduce the group together
  only for a one-byte query. With two bytes each vector carries twice
  the accumulator state, so holding all four until the transpose spills
  the register file" (`x64.rs`, `dotprod_batch_avx512_groups`). The
  2-bit query has 2 bytes, so each row gets its own `reduce_avx512` and
  `postprocess`.

**Pass 2, the extras:** for each row of the sub-run,
`score_from_raw_dot(query, raw, extras)`: (T11), `(raw + qm) · s_v`.
The extras of a row are 8 B at 2 bits with TQ+ and Cosine or Dot: 4 B
scale factor + 4 B `xm` (`turboquant/encoding.rs:33-55`). (This
confirms the "8 B other" per row of T4 §5.12.)

### 4.4 Max and sum

The `scores` buffer now holds one score per page row. The max over the
buffer and the sum over the query rows are plain loops; the compiler
can vectorize the max [not checked].

## 5. Per pair: before and after

TurboQuant 2 bits, 320 dims, AVX-512 VNNI.

| Work | Today (per pair) | Option A (per pair) | Change |
|---|---|---|---|
| Call chain: `score` → `score_bytes` → `score_precomputed` → `raw_dotprod` → `dotprod` → `dotprod_raw_best` (§7.6 steps 1–4) | 1 | 1 ÷ 1,256 (once per query row and page) | **removed** |
| `match` on bit width and backend | 2 | 1 ÷ 1,256 | **removed** |
| `hw_counter` increment | 1 | 1 ÷ 1,256 | **removed** |
| `split_vector` | 1 | 0 (the extras are read by offset in pass 2) | **removed** |
| Query-plane loads (64 B) | 16 | 4 (16 per group of 4 rows) | **÷ 4** |
| Code loads | 2 | 2 | same |
| Code → value steps (`and`, `vpshufb`, shift) | 8 + 8 + 8 | 8 + 8 + 8 | same |
| `VPDPBUSD` | 16 (about 10 useful) | 16 (about 10 useful) | same |
| Tail block (48 of 64 lanes padding) | yes | yes | same |
| Horizontal reduction | 1 | 1 (not shared at 2 query bytes) | same |
| `postprocess` and (T11) | 1, after the call chain | 1, in a tight loop with no call | cheaper |
| `match` on the distance in (T11) | 1 | 1 (the same branch every row; predictable) | about the same |
| MaxSim compare | 1 scalar | 1, in a separate max loop | about the same |

**Removed:** the work that `perf` shows outside the kernel: most of
`score_precomputed` (28 %) and `dotprod_raw_best` (7 %), and a part of
the query loads inside the kernel.

**Not removed:** the code → value step of each page row, done again
for each query row (§7.6 point 1); the tail-block waste; the per-pair
reduction. Option B (§8) is for those.

## 6. Memory and cache traffic

The loop order changes, so the page rows are read once **per query
row**, not once per page:

- One page at 2 bits: 1,256 rows × 88 B ≈ 110 KB. With 17 query rows,
  about 1.9 MB of reads per page, all from L2 after the first query
  row [inference: the Xeon Gold 6252 has 1 MB of L2 per core, so a
  110 KB page stays in L2].
- Today each page row is read once into L1 and used for all query rows.
- An L2 read of 110 KB is about 1,700 cache lines; the kernel work per
  query row and page is far larger (about 1,256 rows × 16 `VPDPBUSD`
  and the other steps) [estimate: the extra L2 traffic costs a few
  percent at most].
- **Codes on disk (T4b):** the first query row reads the page from the
  page cache or the disk; the next 16 query rows find it in L2 or the
  page cache. No extra disk reads [inference].

## 7. Correctness

The arithmetic for each pair does not change: the same planes, the same
codebook lookup, the same `VPDPBUSD`, the same `reduce_avx512` (not
shared at 2 query bytes), the same `postprocess`, the same (T11). The
order of the sum over the query rows does not change. The max does not
depend on the order (no NaN is expected).

The source tests the batch path against the single path:
`score_precomputed_batch_matches_single` (`quantization.rs:1600`) and
`dotprod_batch_matches_dotprod` (`simd/query/mod.rs:598`). A test for
option A compares `score_point_max_similarity` before and after on
random multivectors and expects equal scores [expected bit-identical at
2 and 4 bits; at 1 bit with a one-byte query the shared reduction of the
batch path can change the order of the integer adds, which still gives
the same integer].

## 8. Scope and limits

1. **TurboQuant only.** In v1.19.2, only `EncodedVectorsTQ` overrides
   `score_points`. Binary (`encoded_vectors_binary.rs`), scalar int8
   (`encoded_vectors_u8.rs`) and PQ use the default of the trait
   (`encoded_vectors.rs:79-90`): a per-row loop over `score()`. With
   option A, these keep their per-pair cost; only the loop order
   changes. **Production binary gets no gain** without a binary batch
   kernel (change C).
2. **The io_uring path** `score_vector_max_similarity` (`mod.rs:297-324`)
   gets the rows as separate `Cow` slices, not as one run. Option A
   covers only `score_point_max_similarity` (RAM and mmap, the path in
   the T4 profiles).
3. **A Qdrant build from source** is necessary (Rust, `lib/segment`).
   It would run only on `qdrant-tq`; production gets no change.
4. **The gain is not known.** The work removed is about the 35 % of
   CPU outside the kernel plus a part of the query loads [from the T4
   profile shares]; a rough range is 1.3–2 × [speculation]. A benchmark
   decides.

## 9. The three proposed changes and the levers

### 9.1 Levers found in the source

| # | Lever | Source | Per pair today |
|---|---|---|---|
| L1 | Loop order: page row outer, query row inner | `quantized_multivector_storage/mod.rs:337-351` | — |
| L2 | Call chain of `score()` (steps 1–4, 6–8) | `encoded_vectors_tq.rs:445,594`; `quantization.rs:574`; `simd/query/mod.rs:298,353` | 1 chain |
| L3 | `match` dispatches: bit width, backend, distance | same | 3 |
| L4 | `hw_counter` increment and `split_vector` | `encoded_vectors_tq.rs:594`; `quantization.rs:574` | 1 + 1 |
| L5 | Query-plane loads (8 per block) | `x64.rs` `QueryBlock512::load` | 16 × 64 B |
| L6 | Code → value step (`and`, `vpshufb`, shift) of the page row | `x64.rs` `Acc512::accumulate` | 24 instructions |
| L7 | Tail block: 80 B = 64 + 16, the tail runs as a full masked block | `x64.rs` `accumulate_avx512` | 48 of 64 lanes wasted in 1 of 2 blocks |
| L8 | Horizontal reduction to one i64 | `x64.rs:774` `reduce_avx512` | 1 |
| L9 | Shared reduction of a group: only for a one-byte query | `x64.rs` `dotprod_batch_avx512_groups` | not used at 2 query bytes |
| L10 | Batch kernel: groups of 4 rows share the query loads; sub-runs of 64 rows | `quantization.rs:594`, `x64.rs:638`, `GROUP_512`, `SCORE_SUB_RUN` | not used by MaxSim |
| L11 | Run gate and run reads: mean run ≥ 3, one slice per run | `encoded_storage.rs:103,185,204`; `quantized_ram_storage.rs:175` | not used by MaxSim |
| L12 | `score_points` override: TurboQuant only | `encoded_vectors.rs:79`; `encoded_vectors_tq.rs:464` | — |
| L13 | Binary: CPU feature check per call, C function through FFI, SSE 128-bit | `encoded_vectors_binary.rs:159-176` | 1 check + 1 FFI call |
| L14 | No `avx512_vpopcntdq` / `avx512_bitalg` on the C240 | `/proc/cpuinfo` | — |
| L15 | Query precision: 2 query bytes at 2 and 4 bits (about 14 bits) doubles the `VPDPBUSD` count | `simd/query/mod.rs` (`QUERY_BYTES`) | 2 × — **not proposed**: a quality change, not tested |

### 9.2 The three changes

| Change | Levers it uses | What stays | Size | Helps |
|---|---|---|---|---|
| **A. One `score_points` call per query row** (this note) | L1 (turned), L2, L3, L4, L5 (÷ 4), L10, L11 | L6, L7, L8 | one function in `lib/segment` | TurboQuant only (L12) |
| **B. A MaxSim tile kernel** (a tile of query rows × page rows) | all of A, and L6 (once per page row), L5 (query in registers), L8 (one transpose-sum per tile, as `transpose_sum_4x64` does for 1-byte queries), and L7 (rows packed across the tail) | the `VPDPBUSD` count itself | a new kernel in `simd/query/x64.rs` | TurboQuant; the same idea fits binary |
| **C. A batch binary kernel** (`score_points` override for binary) | L12 (binary), L13; L14 sets the method: a `vpshufb` nibble-table popcount at 512 bits | — | a new kernel in `encoded_vectors_binary.rs` | production binary |

Order of the work, if the user approves tests: A first (small, and it
shows how much of the cost is the call chain), then B (larger, the
remaining arithmetic structure), C only if production stays on binary.
