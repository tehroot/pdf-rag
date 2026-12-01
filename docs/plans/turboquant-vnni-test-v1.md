# Plan: measure TurboQuant and AVX-512 VNNI on vector-store (v1)

Status: draft for review. First draft 2026-10-19. Revision 2026-11-01
adds A1 (asymmetric binary, T4 rows O5/O6), A2 (a third ground truth:
exact full MaxSim, phase T2a) and A3 (MUVERA prefetch, phase T3m) from
[`../discussions/2026-10-27-turboquant-test-plan-additions.md`](../discussions/2026-10-27-turboquant-test-plan-additions.md).
No test has started. A2 does not run before the user discusses it.

**Legend for numbers.** **[measured]** = measured on our hosts.
**[external]** = from a third-party source, not tested here.
**[estimate]** = a calculation or a judgement, not a measurement.
**[source]** = read in a source tree at a stated commit.

## Purpose

Qdrant v1.19.2 runs on the C240 `vector-store` (2 × Xeon Gold 6252,
Cascade Lake). The CPU has AVX-512 VNNI. The current collection does not
use it. This plan measures what TurboQuant gives on this host, in
quality, speed and RAM, before any change to `dtic_archive_pages`.

The plan does not change the production collection. A change to
production needs a separate plan, made from the numbers that this plan
produces.

## Current state of `dtic_archive_pages`

| Vector | Quantized copy in RAM | Full copy | Use |
|---|---|---|---|
| `original` | binary, 1 bit per dim | f32 on disk | rerank only, no graph (`m` 0) |
| `pooled_rows` | int8 scalar, `always_ram` | f32 on disk | prefetch (HNSW) |
| `pooled_cols` | int8 scalar, `always_ram` | f32 on disk | prefetch (HNSW) |

The text collection `dtic_archive` (bge-small, 384 dims) is not in this
plan. Its quantization config is not recorded; read it in T0.

Read on 2026-11-01 from `GET /collections/dtic_archive_pages` [measured]:
status `green`, 18 segments. All three vectors: 320 dims, `Cosine`,
`max_sim`, `on_disk: true`. `original`: `hnsw_config.m` 0,
`quantization_config: {"binary": {"always_ram": true}}` (the old form,
not `memory`). The pooled vectors have no per-vector quantization, so
the int8 config is at the collection level. T0 records it.

### Host state read on 2026-11-01 (read-only, no sudo) [measured]

| Item | Value |
|---|---|
| Address | `10.40.0.167` (LAB VLAN), SSH through the jump host `root@10.30.0.1`. Every `192.168.1.x` address in older notes is stale. |
| Uptime | 13 days (boot 2026-10-19) |
| RAM | `MemTotal` 282.6 GiB (node 0 144,274 MB, node 1 145,098 MB). Free 3 GiB, page cache 154 GiB, available 154 GiB. Swap 47 GiB, 0 used. |
| Production Qdrant | v1.19.2, commit `016542aa5deb`. RSS 216 GiB (anonymous + mapped files). 21 collections. |
| Other load | `colpali-server` (CPU sidecar), RSS 18 GB |
| `tank` | 18.2 TB, 2.85 TB used, 15.3 TB free. L2ARC: 3 NVMe devices (1.82 TB + 954 GB + 954 GB), about 44 GB filled on each. |
| Root file system | 868 GB, 510 GB free |
| Python | system `python3` with NumPy 2.2.4. The BLAS alternative is `/usr/lib/x86_64-linux-gnu/blas/libblas.so.3.12.1`: the Debian reference BLAS, not OpenBLAS. No `qdrant_client`, no `grpc`. |
| Query set | `/srv/pdf-corpus/ingest/recall/query_vectors.json`: 50 queries, 14–20 tokens each (median 16, sum 820), 320 dims. The token norms are near 1.00 but not exactly 1 (0.9991–1.0027 on query 0). |
| Docker | the user account cannot reach the Docker socket; Docker commands need sudo |

## Findings from the v1.19.2 source (read 2026-10-19)

Source: tag `v1.19.2`, commit `016542aa5deb`. Paths are under `lib/`.

| # | Finding | Source |
|---|---|---|
| F1 | The int8 scalar and binary scoring do not use VNNI on this CPU. Int8 uses AVX2. The binary AVX-512 path needs VPOPCNTDQ, which Cascade Lake does not have. | upgrade plan, "VNNI" |
| F2 | TurboQuant supports multivector fields. A multivector field with f32 storage and a `turbo` config goes to `create_turbo_multi`. Scalar, PQ and binary use the same multivector storage type. | `segment/.../quantized_vectors/create.rs:565-613`, `turbo/create.rs:113` |
| F3 | MaxSim on a TurboQuant multivector calls the TurboQuant `score()` once for each pair of a query token and a stored token. There is no batch across tokens. | `segment/.../quantized_multivector_storage/mod.rs:328-352` |
| F4 | The query path (asymmetric) is `score_bytes` → `score_precomputed` → `raw_dotprod` → `dotprod_raw_best`. This selects `dotprod_raw_avx512_vnni` if the CPU has `avx512f`, `avx512bw` and `avx512vnni`. The 6252 has all three. The kernel uses `_mm512_dpbusd_epi32` (VPDPBUSD). | `quantization/src/encoded_vectors_tq.rs:594`, `turboquant/quantization.rs:643`, `turboquant/simd/mod.rs:51-58`, `turboquant/simd/query/mod.rs:353-356`, `simd/query/x64.rs:342` |
| F5 | The HNSW build uses two scorers. (a) The search for the neighbours of a new point: TurboQuant cannot encode a stored vector as a query (`encode_internal_vector` returns `None`), so the builder falls back to the asymmetric scorer with the f32 vector of the point as the query. This is the VNNI kernel on this host. (b) The neighbour selection heuristic calls `score_internal` (point against point). In TQ+ mode, which Qdrant always uses, this goes to `score_symmetric_ec`. At 2 and 4 bits it calls the `*_weighted` kernels, and both the `Avx512Vnni` and `Avx2` backends run the AVX2 kernel. At 1 and 1.5 bits it calls `score_1bit_internal`, which uses AVX-512 VPOPCNTDQ only if the CPU has `avx512f` + `avx512vpopcntdq`; Cascade Lake does not, so it uses AVX2. Thus the build is partly VNNI and partly AVX2. The ratio is not known; T1 and Q5 measure it. Corrected twice on 2026-10-19: the first draft said that the 2-bit and 4-bit build used VNNI only, the second said AVX2 only. | `quantization/src/encoded_vectors_tq.rs:546-552`, `segment/src/index/hnsw_index/point_scorer.rs:203-207`, `graph_layers_builder.rs:552`, `links_container.rs:335`, `segment/.../quantized_vectors/turbo/create.rs:38,130` (`TQMode::Plus`), `turboquant/quantization.rs:400-416,463-490`, `simd/query4bit/mod.rs:238-244`, `simd/query2bit/mod.rs:206-212`, `simd/query1bit/mod.rs:90-96` |
| F6 | The CPU feature check is at run time (`is_x86_feature_detected!`). The same binary selects VNNI on this host and AVX2 on a CPU that does not have VNNI. | `turboquant/simd/mod.rs:51-66` |
| F7 | Bit sizes: `bits1`, `bits1_5`, `bits2`, `bits4`. The default is `bits4`. 1.5 bits is 1 bit on a dimension padded to 1.5 ×. | `segment/src/types.rs:1083-1090`, `turboquant/mod.rs:24-31` |
| F8 | The default rescore is `true` at 1, 1.5 and 2 bits, and `false` at 4 bits. The service sends `rescore` on every stage (C1), so the default has no effect on the service. It has an effect on scripts that do not send it. | `quantized_vectors.rs:198-203` |
| F9 | The memory placement is `memory`: `cold`, `cached` or `pinned`. `always_ram` is deprecated from 1.19.0. | `segment/src/types.rs:1093-1105`, `:1878` |
| F10 | The "Turbo4 multi-dense is rejected" text is in the test harness (`model_testing`), not in the engine. `Turbo4` is a storage datatype, not the quantization config. This plan does not use `Turbo4`. | `collection/src/model_testing/op/mod.rs:986` |
| F11 | Qdrant's own kernel benchmark `quantization/benches/turbo_simd.rs` compares the VNNI, AVX2 and SSE kernels side by side. Its dims are 128, about 1,530 and 1,536. Our dim, 320, is not in the list. | `turbo_simd.rs:30-32` |

Not verified in the source: the JSON form of a per-vector `PATCH` with a
`turbo` config. The 2026-09-23 int8 change used the per-vector `PATCH`
with `scalar`. T2 verifies the `turbo` form on the test instance.

### Findings for A1 and A3 (read 2026-11-01, same tag and commit)

| # | Finding | Source |
|---|---|---|
| F12 | **`query_encoding` is not a search-time parameter.** It is a field of the binary quantization config (`default`, `binary`, `scalar4bits`, `scalar8bits`). The encoder writes it into the quantization metadata of each segment at build time, and the scorer reads it from that metadata for each query. The search params have only `ignore`, `rescore` and `oversampling`. | `segment/src/types.rs:1060-1064`, `:1196-1203`, `:575-590`; `quantization/src/encoded_vectors_binary.rs:113-125`, `:480-485`, `:911-917` |
| F13 | **A change of `query_encoding` rebuilds every segment.** The config-mismatch optimizer compares the segment's quantization config with the target with `!=` (all fields). A change of `query_encoding` alone thus starts a full segment rebuild. The rebuild reads the f32 `original` again and writes the same 1-bit codes. With a 4-bit or 8-bit query it also makes one more pass for vector statistics, which the 1-bit storage does not use for the query. The comparison is literal: `always_ram: true` and `memory: "pinned"` are different values and also start a rebuild. | `segment/src/types.rs:1146-1148`; `shard/src/optimizers/config_mismatch_optimizer.rs:119-151`; `encoded_vectors_binary.rs:450-459` |
| F14 | **The per-vector `PATCH` accepts `query_encoding` on a multivector field.** `VectorParamsDiff.quantization_config` replaces the whole quantization config of that vector (no merge). The code has no multivector check. The multivector binary builder passes `query_encoding` to the encoder. Not tested live: T2 step 6 tests it. | `collection/src/config.rs:611-645`; `operations/types.rs:1819-1842`; `segment/.../quantized_vectors/binary/create.rs:116`, `:138-193` |
| F15 | **The 4-bit and 8-bit query scales each query token by its own maximum.** The range is ±max\|qᵢ\| of that token. No data statistic is used. The multivector (`u8`) kernel for it is SSE4.2 only, as in `qdrant-internals.md` §7.3. | `encoded_vectors_binary.rs:737-790`, `:238-255` |
| F16 | **A named vector can be added to an existing collection.** `PUT /collections/{c}/vectors/{name}` and `DELETE` exist. Not verified: how the HNSW of a new vector is built on an indexed segment, and if this starts a rebuild of the whole segment. | `src/actix/api/vector_name_api.rs:22`, `:57`; `collection/src/collection/vector_name_schema.rs:22-55` |
| F17 | **FastEmbed's `Muvera` accepts external multivectors.** `Muvera(dim, k_sim=5, dim_proj=16, r_reps=20, random_seed=42)`; `process_document` and `process_query` take a NumPy array (n_tokens, dim). `dim_proj` must be ≤ `dim`. The default size is 20 × 32 × 16 = 10,240. A document bucket is the mean of its tokens; an empty document bucket takes the first token of the nearest non-empty bucket (Hamming distance of the bucket ids); a query bucket is the sum of its tokens, with no fill. The projection is a ±1 matrix scaled by 1/√`dim_proj`. The code loops over tokens in Python. [external] | FastEmbed `main`, `pyproject.toml` version 0.9.1, `fastembed/postprocess/muvera.py:106-150`, `:225-262`, `:286-370` |

**Effect of F12–F14 on A1.** O5 and O6 each need a `PATCH` and a full
rebuild of the test segment. The pages keep the same codes and the same
RAM. Record the rebuild time as one more Q5 sample.

## Size per stored token (320 dims, Cosine)

TurboQuant stores `padded_dim × bits / 8` bytes of codes plus 8 bytes of
extras for each token (a scaling factor and the TQ+ correction, 4 bytes
each; `turboquant/encoding.rs:33-55`, `:182-202`).

| Encoding | Bytes per token | Pooled, both vectors, 59.8 M tokens | `original`, about 1.19 billion tokens (estimate) |
|---|---|---|---|
| f32 | 1,280 | 77 GB (on disk now) | about 1.5 TB (on disk now; 1.6 TB measured) |
| int8 scalar | 320 | 19.1 GB (in RAM now) | about 380 GB |
| TQ `bits4` | 168 | 10.0 GB | about 200 GB |
| TQ `bits2` | 88 | 5.3 GB | about 105 GB |
| TQ `bits1_5` | 68 | 4.1 GB | about 81 GB |
| TQ `bits1` | 48 | 2.9 GB | about 57 GB |
| binary | 40 | 2.4 GB | about 48 GB of codes; 56–62 GB measured in RAM |

The `original` token count is derived from the measured binary size of
51 KB per page (51 KB ÷ 40 B ≈ 1,275 tokens; × 934,834 pages). It is an
estimate. The measured RAM (56–62 GB) is 1.2–1.3 × the code size, so
expect the same overhead on the TurboQuant figures. T0 measures the
token count.

**RAM limit:** the host has 288 GB. Qdrant uses about 81 GB now (about
62 GB binary `original` + 19 GB int8 pooled), the ARC up to 24 GiB, and
the ingest JVM up to 48 GB during loads. Thus `original` at `bits4`
(about 200 GB + overhead) does not fit with the other users. `bits2`
(about 105 GB + overhead) fits, with less margin when the ingest JVM
runs.

## Questions the tests must answer

- **Q1:** Does TurboQuant on `pooled_rows` and `pooled_cols` keep the
  prefetch recall of the int8 copy? At which bit size?
- **Q2:** Is the TurboQuant prefetch faster than the int8 prefetch, at 1
  client and at 8 and 16 clients?
- **Q3:** Does TurboQuant on `original` give a better rerank than the
  binary copy, at the same RAM or a known RAM cost? Today the binary
  rerank agrees with the f32 rerank on top-1 for only 0.54 of the
  queries.
- **Q4:** What part of the TurboQuant speed comes from VNNI? Compare the
  same TurboQuant config with VNNI and with AVX2.
- **Q5:** How long does a TurboQuant rebuild take for one segment? This
  gives an estimate for the 18 production segments. On this host the neighbour search
  in the build uses VNNI and the neighbour selection uses AVX2 (F5).
- **Q6:** Does the per-call overhead in MaxSim (F3) remove the kernel
  gain? Compare the kernel gain (T1) with the gain in Qdrant (T3, T5).
- **Q7 (A1):** Does an 8-bit or 4-bit query on the 1-bit `original`
  pages raise the rerank top-1 agreement above 0.54, with no disk read?
  What CPU time does the SSE kernel add?
- **Q8 (A2):** How much does each stage lose against the model's own
  answer (exact full MaxSim)? The stages are: pooling, the HNSW walk and
  int8 scoring of the prefetch, and the 1-bit rerank.
- **Q9 (A3):** Does one MUVERA single-vector walk find as many of the
  true top pages as the two pooled walks (P0), at a lower latency and a
  RAM size that fits?

## Conditions to keep fixed

Record each item at the start of each test series. If an item changes,
start the series again.

| Item | Value now | Note |
|---|---|---|
| Qdrant image | `qdrant/qdrant:v1.19.2`, record the digest | the same image for the test instance |
| RAM layout | 288 GB: 10 × 16 + 2 × 64 GB RDIMM; 48 GB per CPU is single-channel | changed after the 2026-10-11 benchmark; T0 measures it again |
| BIOS `PackageCStateLimit` | C0/C1: turbo max 2.4 GHz (AVX2), 2.0 GHz (AVX-512) | **user decision:** change it before T0 or not at all during the tests |
| CPU governor, `no_turbo` | record | |
| ZFS | ARC max 24 GiB; L2ARC 3 devices, about 3.7 TB | record `arcstats` before and after each series |
| `vm.swappiness` | 60 (record) | |
| Production Qdrant | running, no queries, no ingest | the ingest worker must have no jobs |
| Query set | the 50 embedded queries in `/srv/pdf-corpus/ingest/recall/` | record the token count of each query; the MaxSim cost is linear in it |

**NUMA:** the 2026-10-11 benchmark measured a remote read rate of
34 GB/s against 91–94 GB/s local. Memory in the single-channel region of
each CPU (48 GB) has about 1/6 of the bandwidth. The kernel does not let
us select which region a page goes to. Record `numastat -p` for the test
Qdrant in each series. One series in T3 pins the test instance to one
socket.

## Test design

**Isolation.** A second Qdrant container, `qdrant-tq`, runs from the same
image on port 6343, with its own ZFS dataset `tank/qdrant-tq`. The
production container and its data are not touched. A copy job reads
from production with `scroll` (read-only) and writes to `qdrant-tq`.

**Size.** The test collection holds about 50,000 pages, with one
segment. A production segment holds 934,834 ÷ 18 ≈ 51,935 pages. Thus a
query on the test collection does about the work of one production
segment. Production searches its 18 segments in parallel. The
projection to production is an estimate, and a production change needs
its own check.

**Three ground truths.**
- **G1, pooled truth:** the exact f32 MaxSim top-100 over the 50,000
  pages, for each pooled vector. Qdrant computes it with `exact: true`
  and `quantization.ignore: true`. The f32 pooled data is about 2 GB for
  each vector [estimate: 50,000 × 32 × 320 × 4 B], so this runs from RAM.
  It measures the HNSW and int8 error of the prefetch against exact
  *pooled* search.
- **G2, rerank truth:** the f32 MaxSim rank of a fixed candidate set.
  For each query, keep the 200 prefetch candidates from the P0
  baseline. Each config ranks the same set. It measures the rerank error
  *inside* that set.
- **G3, full truth (A2, new):** the exact f32 MaxSim of the full query
  tokens against all f32 `original` tokens of all 50,000 pages, with no
  pooling and no quantization. Phase T2a computes it outside Qdrant, in
  one pass for all 50 queries. It is the model's own answer. It measures
  the loss of each stage, pooling included, which G1 and G2 cannot see.
  It is not human relevance: that still needs the gold query set.

**Correction to the G2 method (2026-11-01).** The first draft computed
G2 with `rescore: true`, as `rescore_check.py agree` does. That is not
an f32 rank of the 200 candidates. The rerank scores the candidates
with the binary copy, and with `rescore: true` each segment rescores
only its own binary top (`limit` × oversampling) from f32
(`query-path.md` §4.4; read in the 1.13.4 source, not again in 1.19.2).
Production has 18 segments, so up to 180 pages get the f32 rescore. The
test collection has 1 segment, so only the binary top 10 does. Thus the
production baseline (top-1 0.54) and a test-collection run of the same
script measure different things. The revised G2 is the G3 score matrix
restricted to the candidate set: no Qdrant call and no disk read. If
T2a does not run, compute G2 with `params.quantization.ignore: true`
and `limit` equal to the candidate count.

## Phases

### T0: host baseline (read-only)

1. Make sure that the host answers. Done read-only on 2026-11-01: it
   answers at `10.40.0.167` through the jump host (see "Host state
   read on 2026-11-01").
2. Run the 2026-10-11 benchmarks again from `~/bench-2026-10-11/`:
   `read_bw` (48 threads, both sockets; 24 threads, one socket; remote),
   STREAM, `peak` (AVX2, AVX-512 FMA) and `vnni_t`. The RAM layout
   changed, so the 181 GB/s figure is not valid now.
3. Record the clock per thread type with `turbostat` during `vnni_t`.
4. Read the config of `dtic_archive` and `dtic_archive_pages`. Measure
   the total `original` token count and the free space on `tank`.
5. Find out if the Qdrant binary in the image has symbols, for `perf`.
6. **Python tools for T2a and T3m.** The system NumPy uses the
   reference BLAS (see the host table). An `sgemm` on the reference
   BLAS runs on one core with no AVX-512 kernel, so the A2 scan takes
   hours instead of minutes [estimate]. Make a venv
   `/srv/pdf-corpus/ingest/tq/.venv` with the NumPy wheel (it bundles
   OpenBLAS), `qdrant-client` and `grpcio`. Confirm with
   `numpy.show_config()` that OpenBLAS selects the `SkylakeX` core. Time
   one 200,000 × 320 × 820 `sgemm`.
7. **LAB egress.** The venv needs `pypi.org` and
   `files.pythonhosted.org`, and T1 needs `crates.io`,
   `static.crates.io` and `github.com`. Check each against the
   `LAB_EGRESS_HOSTS` allowlist. If one is missing, ask the user: add it
   to the allowlist, or copy the wheels and crates from the laptop
   through the jump host.
8. Read the collection-level quantization config of
   `dtic_archive_pages` (the int8 `quantile` and placement of the pooled
   vectors). T2 copies it.

Output: a T0 table in this document, next to the 2026-10-11 numbers.

### T1: kernel benchmark (no Qdrant data)

1. Build Qdrant's `turbo_simd` benchmark at tag v1.19.2 in a Rust
   container on the host. Add 320 to `DIMS_4BIT`, `DIMS_2BIT` and
   `DIMS_1BIT` (F11). This change stays in the scratch build only.
2. Run the asymmetric (query) groups for 1, 2 and 4 bits, for the VNNI,
   AVX2 and SSE kernels. Also run the weighted symmetric kernels: these
   are the build kernels in Qdrant (F5). The unweighted symmetric 2-bit
   and 4-bit groups in the benchmark use VNNI, but Qdrant does not call
   them, so they do not predict the build time.
3. Run it on one core, then on 24 and 48 cores at the same time, one
   process for each core. The single-core turbo and the all-core clock
   are different (see the C-state item).

Output: ns per 320-dim dot product for each kernel and bit size, and
the VNNI ÷ AVX2 ratio. Compare it with the `vnni_t` peak of
4.81 T MAC/s. This is the largest gain that Qdrant can get.

### T2: build the test collection

1. Make the dataset `tank/qdrant-tq` and start `qdrant-tq`. Use the same
   collection params as production: the same three named vectors, MAX_SIM,
   `original` with `m` 0, and `hnsw_ef` and `m` of production for the
   pooled vectors. Set `default_segment_number` 1.
2. Select whole documents at random until the sum is about 50,000 pages.
   Record the `doc_id` list, so that the copy can be made again.
3. Copy the points with a `systemd-run` unit, not from a laptop shell.
   Upsert 8 pages for each request (the multivector batch gotcha).
   Expected size: about 80 GB of f32 `original` + 4 GB of f32 pooled.
4. Apply the baseline config: int8 pooled `pinned`, binary `original`
   `pinned`. Wait for status `green` and one segment.
5. Compute the pooled truth G1. G2 and G3 come from T2a.
6. Do a `PATCH` to TurboQuant `bits4` on `pooled_rows` and back to int8.
   This verifies the JSON form and measures one rebuild (Q5).
7. Do a `PATCH` on `original` to `{"binary": {"memory": "pinned",
   "query_encoding": "scalar8bits"}}`, and back to the baseline form.
   Use exactly the baseline form on the way back (F13). This verifies
   F14 live and measures one more rebuild. Record that
   `GET /collections/<c>` shows the new `query_encoding`.

### T2a: export and full-MaxSim truth G3 (A2, Q8)

**Gate.** The user discusses this design before it runs. T3 does not
need T2a. T4 (G2), T3m and the loss figures do.

**Size** [estimate]. The tokens per page are about 1,275 (51 KB of
binary codes per page ÷ 40 B). 50,000 pages thus hold about 63.75 M
tokens, and the f32 `original` is about 82 GB. The query set has 820
tokens (measured). One pass of all 50 queries is 63.75 M × 820 × 320 ≈
16.7 T multiply-adds. The discussion record says about 20 T; it assumed
20 tokens for each query.

#### Step 1: export

1. Make a new dataset `tank/tq-export` (`recordsize=1M`,
   `compression=lz4`, `atime=off`). It is separate from
   `tank/qdrant-tq`, so that a destroy of the test instance keeps the
   export.
2. Read from `qdrant-tq`, not from production, after T2 is `green`.
   Use the gRPC `scroll` from the T0 venv, 8 pages for each call
   (about 13 MB). Do one dry-run call first to check the gRPC message
   cap. Ask for `original`, `pooled_rows`, `pooled_cols` and the payload
   `doc_id`.
3. Write the files below. Write each one as `*.partial`, and rename it
   at the end. Record the scroll offset in a checkpoint after each
   1,000 pages, so that a restart continues.
4. Run it as `sudo systemd-run --unit=tq-a2-export -p MemoryMax=16G`.
   Record the rate. It reads about 82 GB from `tank`.

| File | Content |
|---|---|
| `export/original.npy` | all page tokens, f32, (N_tok, 320), page after page (CSR layout, no padding) |
| `export/offsets.npy` | int64, (N_pages + 1): page `p` is rows `offsets[p]` to `offsets[p+1]` |
| `export/point_ids.npy` | the UUID of each page, 16 bytes |
| `export/doc_ids.npy` | the `doc_id` of each page |
| `export/pooled_rows.npy`, `export/pooled_cols.npy` | f32, (N_pages, 32, 320), about 2 GB each; for an offline check of G1 and for pooling variants later |
| `export/page_sha256.npy` | SHA-256 of the token bytes of each page; equal hashes = duplicate pages |
| `export/manifest.json` | source collection, Qdrant version and commit, counts, the SHA-256 of each file, the `doc_id` list of T2, start and end time |

Fallback: if the gRPC client cannot be installed, use the REST
`scroll`. The JSON is several times larger and slower to parse
[estimate], but the values parse to the same f32 numbers.

**Why no padding.** A padded row is a zero vector with a score of 0. If
all real tokens of a page score below 0 for one query token, the pad
row wins the maximum and the truth is wrong. The offset table has no
such error.

#### Step 2: the scan

The score of page `p` for query `q`, with every token normalized to
length 1 (the collection uses `Cosine`, and Qdrant normalizes the query
tokens; the stored page tokens are already normalized, check V2):

```
S(q, p) = Σᵢ maxⱼ ⟨q̂ᵢ, p̂ⱼ⟩      i over the tokens of q, j over the tokens of p
```

For each query token i, take the best score over all tokens j of the
page; then add these maxima over i. A worked example is in
[`qdrant-internals.md`](../components/qdrant-internals.md), below
formula (M1). In the scan, the matrix product gives every ⟨q̂ᵢ, p̂ⱼ⟩,
`maximum.reduceat` gives the max over j for each page, and
`add.reduceat` gives the sum over i for each query.

1. Load the 820 query tokens into one matrix Q (820 × 320, 1 MB) and
   normalize each row. Record which rows belong to each query.
2. Read the pages in blocks of about 256 pages (about 326,000 tokens,
   417 MB) [estimate]. For each block:
   - `G = T · Qᵀ` with OpenBLAS `sgemm`: (tokens × 820), about 1.07 GB.
   - `M = maximum.reduceat(G, page offsets)`: the best page token for
     each query token, (256 × 820).
   - `S = add.reduceat(M, query offsets, axis=1)`: (256 × 50).
3. After each block, call `posix_fadvise(DONTNEED)` on the bytes read.
   The 82 GB file then does not push the production Qdrant out of the
   page cache. `MemoryMax=16G` on the unit charges the page cache to the
   unit too.
4. Run it as `sudo systemd-run --unit=tq-a2-scan -p MemoryMax=16G
   -p Nice=10`. Do not run it during a T3 or T4 timing series.

Expected time [estimate]: compute about 11 s at half the measured
3.03 T FMA/s; `reduceat` on one thread over about 209 GB of `G` in
total, about 20 s; the read of 82 GB from `tank` at the scrub rate
(366 MB/s, measured 2026-10-11) about 4 min. The read sets the time.

**Kernel choice.**
- **K1 (proposed):** NumPy with OpenBLAS, as above. It is short and easy
  to check.
- **K2 (optional, later):** a C kernel with AVX-512 FMA that keeps the
  running maximum in registers and never writes `G`. It removes the
  209 GB of `G` traffic. K1 is limited by the disk read, so K2 is not
  needed for speed. It is a candidate for the user to write and check
  against the K1 scores.

#### Step 3: checks

| ID | Check | Pass |
|---|---|---|
| V1 | Page count = the Qdrant count of `qdrant-tq`; no page has 0 tokens; the sum of tokens = N_tok | equal |
| V2 | Norm of each page token | 1 ± 1e-3, or exactly 0. Count the zero rows (the 2026-10-23 lab found 710 zero rows in 200 pages, measured) |
| V3 | 500 random (q, p) pairs again in float64 | max \|ΔS\| ≤ 1e-4 |
| V4 | Qdrant: 5 queries × 20 pages (truth top 10 + 10 random), `using: original`, `filter: has_id`, `params.quantization.ignore: true` | \|S − Qdrant score\| ≤ 1e-3 for each pair. This also checks how Qdrant treats zero rows. |
| V5 | A second scan of 1,000 pages | same scores within 1e-6 |

#### Step 4: truth files

Put them in `tank/tq-export/truth/g3-v1/`. Copy the small files to
`/srv/pdf-corpus/ingest/recall/tq50k/`, where the scripts look.

| File | Content | Size [estimate] |
|---|---|---|
| `scores.npy` | S for all 50 queries × all pages, f32 | 10 MB |
| `token_max.npy` | M for all 820 query tokens × all pages, f32: which query token a page wins or loses on | 164 MB |
| `queries.json` | query text, token count, row range in Q, SHA-256 of `query_vectors.json` | small |
| `manifest.json` | inputs and their SHA-256, script SHA-256, BLAS config, times, V1–V5 results | small |

The full score matrix is kept, not only a top-k list. Then every later
metric, tie rule or candidate set is a lookup, with no new scan. A new
query set needs one new scan of a few minutes.

#### Step 5: metrics

Definitions, for each query:
- **Truth order:** sort by S, high to low; on equal S, by point id.
- **Ties:** `T_k` = all pages with S ≥ S(k-th page) − ε, ε = 1e-4. The
  f32 error of a sum of 20 terms is about 1e-6 [estimate], so ε is 100 ×
  that.
- **Duplicates:** pages with the same `page_sha256` form one group, and
  count once. Report the count of tie and duplicate cases; if both are
  0, the two rules have no effect.
- **Recall of a candidate set C:** `R@k(C) = |C ∩ T_k| ÷ k`, at most 1.
- **nDCG@k of a final list L:** gain = 21 − (truth rank) for the truth
  top 20, else 0. Also report nDCG@10 with a binary gain (1 if the page
  is in `T_10`), and top-1 agreement and top-5 overlap, as
  `rescore_check.py` reports them.

Figures for each config:

| ID | Figure | C or L | Loss it measures |
|---|---|---|---|
| M1 | R@k, k = 1, 10, 20, 50 | the exact pooled top 100 (G1), for each pooled vector and for the union | pooling alone |
| M2 | R@k, same k | the real prefetch candidates (2 × 100, union) | pooling + HNSW + int8 |
| M3 | nDCG@10, nDCG@20, top-1, top-5 | the final top 10 | the whole pipeline |
| M4 | top-1, top-5 | the final top 10, against the f32 rank of C only (this is G2) | the rerank alone |

Report the mean of the 50 queries and a per-query TSV. For two configs,
report the count of queries better, equal and worse. The noise rule in
"Decision criteria" applies. For comparison only: Qdrant's demo measured
nDCG@20 0.952 for mean pooling against exact search on 21,000 pages
[external]; its gain definition is not known, so the numbers are not
directly comparable.

### T3: the pooled matrix (Q1, Q2, Q6)

Configs on `pooled_rows` and `pooled_cols` together. `original` stays
binary.

| ID | Pooled quantization |
|---|---|
| P0 | int8 scalar, `pinned` (production) |
| P1 | TQ `bits4`, `pinned` |
| P2 | TQ `bits2`, `pinned` |
| P3 | TQ `bits1_5`, `pinned` |
| P4 | TQ `bits1`, `pinned` |

For each config:
1. Do the `PATCH`. Record the rebuild time and the size of the quantized
   files.
2. Run one pass of the 50 queries to warm the data, then 3 measured
   passes.
3. Measure at `hnsw_ef` 128 with oversampling 1.0 and 2.0 (`rescore:
   true`, as the service sends it).
4. Queries: one prefetch only; the service shape (two prefetches of 100
   + rerank of 10, `rescore: false` on the rerank).
5. Clients: 1, 8, 16. Record p50, p90, p99 and queries per second.
6. Record `perf stat` (cycles, instructions) and one `perf record`
   during the 8-client run. Confirm that the hot function is
   `dotprod_raw_avx512_vnni` for P1–P4.
7. Record the f32 bytes read from `tank` (`zpool iostat`) and the
   L2ARC hits. Oversampling 2.0 reads f32 rows for the rescore.

One extra series: P0 and the best TQ config with the test instance
pinned to socket 0 (CPUs and memory), to measure the NUMA effect.

### T3m: MUVERA prefetch (A3, Q9)

Needs the T2a export and G3. Runs after T3, so that it does not change
the T3 collection.

**The FDE code.** Use our own NumPy code, not the FastEmbed package.
FastEmbed's `Muvera` accepts our multivectors (F17), but it loops over
the tokens in Python: about 50,000 × 1,275 × 20 = 1.3 billion loop
steps for one size [estimate], which is hours on one core. Our code
does one matrix product for each repetition (a 0/1 bucket matrix times
the tokens). It copies FastEmbed's method exactly: the same random
generator and the same order of draws (`default_rng(seed)`, then
`r_reps` × `normal(320, k_sim)`, then `choice([-1, 1], (r_reps, 320,
dim_proj))`), the same document rule (bucket mean, empty bucket filled
from the nearest non-empty bucket) and query rule (bucket sum, no
fill), and the same 1/√`dim_proj` scale. Check: on 100 pages and the
50 queries, our FDEs equal FastEmbed's `muvera.py` (a copy of the one
file, which needs only NumPy) within 1e-5.

**Sizes** (`r_reps` 20, `dim_proj` 16 for all; only `k_sim` changes):

| ID | `k_sim` | FDE dims | int8, 50,000 pages | int8, 934,834 pages [estimate] |
|---|---|---|---|---|
| U1 | 4 | 5,120 | 0.26 GB | 4.8 GB |
| U2 | 5 | 10,240 (FastEmbed default) | 0.51 GB | 9.6 GB |
| U3 | 6 | 20,480 | 1.02 GB | 19.1 GB |

U3 at full scale is the same RAM as the int8 pooled copies today
(19 GB, measured), so it replaces them only at equal RAM. A query has
14–20 tokens, so at `k_sim` 6 most of the 64 query buckets are empty
(zero). The test shows if that hurts.

1. **T3m-a, offline screen (no Qdrant).** Compute the page FDEs from the
   export and the query FDEs from the 50 queries. Score all pages with
   an exact f32 dot product. Report M1-style R@k (k = 10, 20, 50)
   against G3 for the top 100, 200 and 400 FDE pages, and the same
   against G1. This ranks U1–U3 in minutes, before any HNSW build.
2. **T3m-b, in Qdrant.** Make a separate collection `tq50k_muvera` on
   `qdrant-tq`, with the same point ids and one single named vector for
   each size kept from T3m-a. Distance `Dot`, not `Cosine`: the FDE dot
   product is the MaxSim estimate, and `Cosine` would normalize it.
   int8 scalar, `pinned`, the same `quantile` as P0; HNSW `m` and
   `ef_construct` as the production pooled vectors. Record the HNSW
   build time and the size of the files.
3. Measure as for T3: one prefetch, `limit` 100 and 200, `hnsw_ef` 128,
   oversampling 1.0 and 2.0, 1, 8 and 16 clients; p50, p90, p99, q/s,
   `perf stat`. Recall: M2 against G3 and against G1.
4. **T3m-c, service shape, only if a size reaches the P0 recall in
   T3m-b.** Add the best size as the named vector `muvera` to the test
   collection with `PUT /collections/<c>/vectors/muvera` (F16), and fill
   it with `PUT /points/vectors`. Run this after T4, because F16 does
   not say if it rebuilds the segment. Query: prefetch `muvera` (limit
   200) → rerank `original`. Compare M3 and the 8-client q/s with the
   P0 service shape.
5. Record the FDE compute time for each size. At full scale it runs once
   for 934,834 pages and once for each new page at ingest.

### T4: the `original` matrix (Q3, Q7)

Pooled stays at P0. The rerank always gets the same candidate set.

| ID | `original` quantization | Fits production RAM? |
|---|---|---|
| O0 | binary, `rescore: false` (production) | yes, 56–62 GB measured |
| O0r | binary, `rescore: true` | yes, but reads f32 from disk (2.34 s p50 cold on 2026-10-15) |
| O1 | TQ `bits1`, `rescore: false` | yes, about 57 GB of codes |
| O2 | TQ `bits1_5`, `rescore: false` | yes, about 81 GB of codes |
| O3 | TQ `bits2`, `rescore: false` | probably, about 105 GB of codes; less margin during ingest |
| O4 | TQ `bits4`, `rescore: false` | no (about 200 GB of codes); a quality limit only |
| O5 (A1) | binary 1-bit pages, `query_encoding: scalar8bits`, `rescore: false` | yes, the same codes as O0 |
| O6 (A1) | binary 1-bit pages, `query_encoding: scalar4bits`, `rescore: false` | yes, the same codes as O0 |

For each config, measure top-1 agreement and top-5 overlap against the
f32 rank of the candidate set (G2), M3 against G3 if T2a ran, the
rerank p50 and p90 at 1 and 8 clients, the CPU time per query, and the
RAM size. Production today [measured, upgrade log step 0b, 18
segments]: top-1 0.54, top-5 overlap 0.696, top-10 0.778; prefetch
50 + 50 and rerank, `rescore: false`, p50 0.32 s. The first draft said
"rerank p50 about 0.02 s warm": that is the R530 figure for the rerank
alone (`query-path.md` §4.5), not a C240 figure.

**O5 and O6 need a rebuild each (F12, F13).** Do the `PATCH` with the
full binary config (F14 replaces the whole config) and wait for `green`.
Record the rebuild time. Return to O0 with exactly the O0 form.

**Offline preview of O0, O5 and O6.** If T2a ran, compute the scores of
(B3) and (B4) in `qdrant-internals.md` §7.3 in NumPy, from the export,
for the same candidate sets. Use the per-token query range of F15. This
predicts the O5 and O6 agreement before the two rebuilds, and checks
the Qdrant figures. The Qdrant run is still the measurement; the
preview is not.

### T5: VNNI against AVX2 in Qdrant (Q4)

The tests in T3 and T4 compare configs. They do not separate VNNI from
the rest of TurboQuant. To separate it, run the same binary on a CPU that
does not report VNNI (F6).

1. Make a KVM guest on vector-store with `-cpu host,-avx512vnni` and
   one more guest with `-cpu host`. Give each guest the same vCPU count,
   RAM and NUMA pinning.
2. Give each guest a ZFS clone of the `tank/qdrant-tq` snapshot after
   T3. A clone uses almost no space.
3. Run the T3 query set on P1 (and on P2 if T3 selects it) in both
   guests.
4. In the guest without VNNI, confirm with `perf` that the AVX2 kernel
   runs.

Both arms run in a guest, so the VM overhead is in both arms. The
`-cpu host` guest against the host run in T3 measures that overhead.

`clearcpuid=` on the host kernel is not an alternative. Qdrant reads
CPUID directly, and the kernel option does not hide the feature from
user space on this CPU.

### T6: report and decision

1. Put all tables in the "Results" section below.
2. Project the results to 18 segments and the full corpus: RAM, rebuild
   time, and the expected query rate. Include O5/O6 and the MUVERA
   sizes, and the loss of each stage against G3 (M1–M4).
3. The user decides if a production change goes into a new plan.

## Decision criteria (proposed; the user sets the values)

- **Pooled TurboQuant (Q1, Q2):** adopt a config only if recall@50 at
  oversampling 2.0 is within 0.005 of P0, top-1 is equal, and the
  service-shaped rate at 8 clients is at least 1.2 × P0. A config that
  is equal in speed and smaller in RAM is a RAM decision, not a speed
  decision.
- **`original` TurboQuant (Q3):** adopt a config only if top-1 agreement
  is clearly above 0.54 (for example 0.80 or more), the rerank p50 stays
  at or below 0.05 s warm, and the RAM size fits with the ingest JVM
  running.
- **Asymmetric binary (Q7):** the same values as `original`
  TurboQuant. O5 or O6 has no RAM cost, so only the agreement and the
  rerank CPU time decide.
- **MUVERA (Q9):** keep a size only if its M2 R@20 against G3 is at
  least that of the P0 union, the service-shaped rate at 8 clients is at
  least 1.2 × P0, and its int8 size at 934,834 pages is at most the
  19 GB of the int8 pooled copies.
- **Noise:** 50 queries give a coarse recall figure. One query is 0.02
  of top-1. A difference of one or two queries is not a result.

## Risks

- **Per-call overhead (F3).** One stored token at `bits4` is 168 bytes,
  which is fewer than 3 ZMM loads. The call overhead for each token pair
  can be larger than the gain from VNNI. T1 against T3 measures this.
- **Low VNNI rate.** The 2026-10-11 benchmark measured only about 0.75
  VPDPBUSD per cycle. The cause was not found. The T1 numbers can be
  lower than expected for this reason.
- **Clock.** AVX-512 code runs at a lower clock (2.0 GHz against 2.4 GHz
  for AVX2 with the current BIOS limit). A VNNI kernel can be slower per
  second than the instruction count suggests.
- **RAM pressure.** The copy job and two Qdrant instances run together.
  On 2026-10-15 the end of each production load caused swap and a
  memory stall, and there was 1 hard reset in 4 loads. Do not restart
  the production Qdrant during the tests.
- **Disk space.** The test dataset needs about 84 GB plus the quantized
  files. The export `tank/tq-export` needs about 86 GB more [estimate].
  `tank` had 15.3 TB free on 2026-11-01 [measured].
- **Memory headroom now.** On 2026-11-01 the production Qdrant had an
  RSS of 216 GiB and `MemAvailable` was 154 GiB [measured]. The copy job,
  `qdrant-tq` and the T2a scan all add to it. Give each long job a
  `MemoryMax` and watch PSI memory, as in the upgrade log.
- **Reference BLAS.** The system NumPy uses the reference BLAS. The A2
  scan with it takes hours [estimate]. T0 step 6 replaces it in a venv;
  do not change the system BLAS alternative.
- **A1 rebuilds.** Each `query_encoding` change rebuilds the whole
  segment (F13). On production that is all 18 segments, the same cost
  as a TurboQuant `PATCH`.
- **The single-channel RAM region.** Memory-bound numbers can change
  from one start to the next, because the location of the pages is not
  controlled. Repeat each series after one restart of `qdrant-tq` and
  compare.

## Not in this plan

- **The CPU query embedding in the sidecar.** It takes about 1.8–1.9 s
  of a 2.7 s warm search on the C240. An int8 query encoder (oneDNN,
  OpenVINO or ONNX Runtime) can use VNNI. This needs a separate plan
  with its own embedding-quality test.
- **The text collection** `dtic_archive`.
- **A change to production.**

## Open questions for the user

1. Change the BIOS `PackageCStateLimit` before T0, or keep C0/C1 for all
   tests? A change needs a reboot.
2. Accept a Rust build container on the host for T1? It downloads crates.
3. Accept two KVM guests for T5? `phi-host` already uses libvirt on this
   host.
4. Accept about 84 GB on `tank` for `tank/qdrant-tq`?
5. Set the decision values, or accept the proposed values.
6. Is a query set larger than 50 queries available? A larger set reduces
   the noise in Q1 and Q3.
7. A2 (T2a), to discuss before it runs: the export from `qdrant-tq` to
   a new dataset `tank/tq-export` (about 86 GB); kernel K1 now and K2
   as an optional item for you; ε = 1e-4 for ties; the graded gain
   21 − rank for nDCG; the location of the truth files.
8. Is a venv with the NumPy wheel, `qdrant-client` and `grpcio`
   acceptable? Are `pypi.org` and `files.pythonhosted.org` (and the
   T1 crate hosts) on the LAB allowlist, or do you add them?
9. A3: accept U1–U3 (`k_sim` 4, 5, 6), our own NumPy FDE code checked
   against FastEmbed, and a separate collection `tq50k_muvera`?
10. sudo for the `systemd-run` units: you type the password each time;
    I do not store it.

## Order of the phases

T0 → T1 → T2 → T2a (gate: A2 discussion) → T3 → T3m-a, T3m-b → T4
(O0–O6) → T3m-c → T5 → T6. A report after each phase. T3 and T4 can run
without T2a; then G2 uses `quantization.ignore: true` and M1–M3 are
missing.

## Results

The run log is in [`../runs/turboquant-vnni/`](../runs/turboquant-vnni/README.md),
one document for each phase.

- **T0 (2026-11-01):** done except the root items.
  [`t0-host-baseline.md`](../runs/turboquant-vnni/t0-host-baseline.md).
  It corrects this plan in 7 places (its section 6): 17 data segments,
  not 18; binary codes are 48 B per token, not 40; 1,173,656,993
  `original` tokens; memory bandwidth is now 115–147 GB/s and changes
  from run to run (mixed 16 GB and 64 GB DIMMs). The tables above are
  not edited yet.

## Sources

- Qdrant source, tag v1.19.2 (commit `016542aa5deb`), files in the
  findings table.
- [qdrant-upgrade-1.19-v1.md](qdrant-upgrade-1.19-v1.md): step 0–6 log
  and the rerank rescore numbers.
- [../components/query-path.md](../components/query-path.md): request
  shape, per-stage cost, production speedups.
- [../accelerators/benchmarks.md](../accelerators/benchmarks.md): MaxSim
  benchmarks across the fleet.
- Quantization guide: https://qdrant.tech/documentation/guides/quantization/
- [../discussions/2026-10-27-turboquant-test-plan-additions.md](../discussions/2026-10-27-turboquant-test-plan-additions.md):
  A1–A3.
- [../discussions/2026-10-26-qdrant-multivector-guidance-overlap.md](../discussions/2026-10-26-qdrant-multivector-guidance-overlap.md):
  the gaps that A1–A3 close.
- FastEmbed, branch `main` (version 0.9.1), `fastembed/postprocess/muvera.py`,
  read 2026-11-01: https://github.com/qdrant/fastembed
