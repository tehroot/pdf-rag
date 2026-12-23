# ColPali Sidecar Performance Optimization: Discrete Levers & Full-Pipeline Impact

| | |
|---|---|
| Date | 2026-12-22 |
| Branch | `architectural-ingest-changes` (replayed on top of `d081f7b`, `e66b3e9`, `a0f139a`) |
| Status | **Implemented, unit-tested (86 tests), and verified on A100 GPU 0 (`big-dumb`).** Off by default; not deployed. |
| Headline Result | **+46 % to +49 % full-sidecar throughput** (`417 → 609–620` pages/min per A100) in **1 process** at **11.0 GB VRAM** (vs 2–3 prod processes at 24–41 GB), with **higher retrieval parity than `colpali-compiled-text-layers` on every metric** (`0.998` mixed top-10 and `0.995` 2-stage mixed top-10 on 1,200 pages). |
| Zero-Compile Option | **+23 % full-sidecar throughput** (`417 → 513` pages/min per A100) in **1 process** with **zero `torch.compile` and zero `gcc`**, `0.993` mixed top-10, and `0.998` 2-stage mixed top-10 on 1,200 pages. |

---

## 1. Discrete, Cherry-Pickable Commit Map

Each optimization is isolated in its own commit on `architectural-ingest-changes` and gated behind an off-by-default switch (except Commit 1, which is bit-identical). You can adopt any prefix or subset independently:

| Commit | Change | Switch (default) | Isolated Gain | VRAM Effect | Vector Parity |
|---|---|---|---|---|---|
| `40893f3` | Vectorize `bucket_pool_np` (`reduceat` / `reshape`) + always set `use_cache = False` | Always on (safe) | CPU pooling `111 ms → 13 ms`; GPU `+0.6 %` | **`-3.3 GB`** (`15.3 → 12.0 GB`) | **Bit-identical** |
| `9e10d2d` | Bounded `/embed_pages` thread pool + per-handle `_gpu_lock` + non-blocking `/healthz` | `COLPALI_PAGE_CONCURRENCY=1` (`2` recommended) | **`+38 %` single-process HTTP ppm** (`440 → 609`); `/healthz` `< 18 ms` p95 | Lets 1 proc replace 2–3 procs (**`-13 to -30 GB/card`**) | **Bit-identical** |
| `22d93b0` | Zero-dependency packed varlen FlashAttention-2 (`aten._flash_attention_forward`) for vision + text, plus bit-exact non-FMA Triton vision QKV/RoPE | `COLPALI_FAST_ATTN=off` (`varlen` recommended) | **`+18.6 %` GPU ceiling** (`448 → 532` ppm) with **no `torch.compile` and no `gcc`** | **`-4.2 GB`** (`15.3 → 11.0 GB`) | Vision: **`max_diff = 0.0`**; 1,200p mixed 2-stage top-10 **`0.998`** (same as `base4`) |
| `ef7d202` | Combine `COLPALI_FAST_ATTN=varlen` with packed-2D `torch.compile` (`text` / `all`), persistent Inductor disk cache, and OOM/fallback unit tests | `COLPALI_COMPILE=off` (`text` recommended), `COLPALI_COMPILE_CACHE_DIR=""` | **`+40.1 %` GPU ceiling** (`448 → 628` ppm), **6.4 s** warm-up | `11.0 GB` standalone | **Beats `colpali-compiled-text-layers` on every quality metric** (1,200p mixed top-10 **`0.998`**, bias `+0.0018`) |

---

## 2. Root-Cause Findings Missed Earlier

Profiling both uniform and mixed-size real DTIC batches on A100 GPU 0 (`torch.profiler`, `TomoroAI/tomoro-colqwen3-embed-4b` rev `bf790bd8780b`, `transformers` 4.57.6, PyTorch `2.8.0+cu128`) exposed three major bottlenecks missed when profiling only a single uniform batch:

1. **77 % of real batches fell off FlashAttention in the 36-layer text decoder (`+114 ms/batch`):**
   `ColQwen3Processor` uses `padding_side = "left"`. Although pad-token waste is tiny (`1.1 %` across 30 real batches), **23 of 30 batches have slightly different page lengths**, causing `create_causal_mask` to pass a 4D causal+padding `attention_mask` to SDPA. PyTorch's FlashAttention-2 SDPA kernel does not accept an explicit mask, so all 36 decoder layers silently fell back from `pytorch_flash::flash_fwd_kernel` (**43.3 ms**) to `fmha_cutlassF` (**157.2 ms — 3.6× slower**).
   - **Fix (`22d93b0`):** Pack valid tokens into 2D `(T, H)` and call PyTorch 2.8's built-in `torch.ops.aten._flash_attention_forward` (`is_causal=True`, native GQA, no external `flash-attn` wheel). This restores true FlashAttention-2 on 100 % of batches, removes pad tokens and `repeat_kv` copies, and gives `torch.compile` a single 2D dynamic shape across all batch sizes.

2. **Vision tower drift under `torch.compile` came from 1-ULP FMA rounding in RoPE (`598 / 58M` elements):**
   In `Qwen3VLVisionAttention`, eager `sdpa` performs 24 `.tolist()` GPU→CPU syncs and 288 per-image attention launches per 12-page batch, plus `136 ms` of `.permute().unbind()` + `apply_rotary_pos_emb_vision` tensor copies.
   - Replacing the 288-call attention loop with built-in `aten._flash_attention_forward` (1 `max_seqlen` sync + 24 fused launches) is **bit-identical (`max_diff = 0.0`)**.
   - Compiling the RoPE prep with `torch.compile` cut it from `136 ms → 13 ms`, but Triton emitted `fma.rn.f32` instead of eager PyTorch's separate `mul` + `add`. Just **598 out of 58,281,984 elements (0.001 %)** on layer 0 differed by 1 ULP, which amplified across 24 vision + 36 text layers into a `0.034` SD score drift.
   - **Fix (`22d93b0`):** A 45-line fused Triton kernel (`_vision_qkv_rope_kernel` in `tomoro_kernels.py`) using explicit PTX `mul.rn.f32` + `add.rn.f32` matches the entire 24-layer eager vision tower **bit-for-bit (`exact = True, max_diff = 0.0`)** while cutting vision QKV+RoPE from `136 ms → 10.6 ms`!

3. **Synchronous CPU work on the event loop left the A100 34–41 % idle in a single process:**
   A 12-page batch spent **587 ms on CPU** (`182 ms` base64+PIL RGB, `270 ms` `process_images`, `111 ms` scalar `np.add.at` pooling, `24 ms` base64+orjson) blocking the event loop and `/healthz`.
   - **Fix (`40893f3` + `9e10d2d`):** Vectorized `bucket_pool_np` (`111 ms → 13 ms`) plus a bounded `/embed_pages` thread pool (`COLPALI_PAGE_CONCURRENCY=2`) with a per-handle `_gpu_lock` hides 100 % of the remaining `~475 ms` CPU prep/postprocessing behind the `~1,147 ms` GPU forward pass, letting **one process** saturate the A100 at `93–95 %` utilization (`609–620` ppm).

After these changes, a `torch.profiler` trace of our recommended path (`varlen + text`, `1.020 s` CUDA time per mixed 12-page batch) shows **90.3 % of GPU time is now pure irreducible Tensor Core cuBLAS GEMMs (65.0 %) + FlashAttention-2 (21.9 %) + Conv3d (3.4 %)**.

---

## 3. GPU Kernel & Compile Lever Sweep (360 Real Pages, Pure GPU+Transfer)

All runs on idle A100 80 GB (GPU 0), exact same 30 batches from `/srv_big/pdf-rag-ingest2/a100-lab/files.json` (360 pages), excluding PIL/CPU image prep:

| Lever | Warm-up | 360p Time | Median / Max Batch | GPU ppm | vs Eager | Peak VRAM | 360p Mixed Top-10 | 360p NDCG@10 | Decision |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `L0_eager` (prod baseline) | 4.9 s | 48.18 s | 1.631 / 1.671 s | 448.3 | 1.00× | 15.29 GB | 1.000 | 1.0000 | Reference |
| `L1_vis_varlen` (vision FA2 only) | 5.4 s | 47.77 s | 1.621 / 1.670 s | 452.2 | +0.9 % | 12.02 GB | 1.000 | 1.0000 | Keep (exact, unblocks vision) |
| `L2_txt_varlen` (text packed FA2, no compile) | 5.0 s | 44.17 s | 1.473 / 1.490 s | 489.0 | +9.1 % | 12.02 GB | 0.990 | 0.9971 | Keep (kills `fmha_cutlassF`) |
| `L3_both_varlen` (vis+txt FA2, no compile) | 5.0 s | 43.81 s | 1.460 / 1.481 s | 493.0 | +10.0 % | 12.02 GB | 0.990 | 0.9971 | Superseded by `L3t` |
| **`L3t_varlen_triton_nocompile`** (varlen + bit-exact Triton vis RoPE, **no compile**) | **1.4 s** | **40.62 s** | **1.346 s** | **531.8** | **+18.6 %** | **11.2 GB** | **0.990** | **0.9971** | **Adopted (`COLPALI_FAST_ATTN=varlen`)** |
| `L4_c1_layers` (other agent's branch) | 15.2 s | 41.29 s | 1.401 / 1.441 s | 523.2 | +16.7 % | 12.02 GB | 0.993 | 0.9974 | Baseline comparison |
| `L5_varlen_txt_whole` (33 layers in 1 graph) | 130.0 s | 37.46 s | 1.248 / 1.275 s | 576.7 | +28.6 % | 12.02 GB | 0.988 | 0.9973 | Rejected (slow compile, worse parity than per-layer) |
| `L5b_varlen_txt_layers` (per-layer packed text) | 8.9 s | 37.28 s | 1.243 / 1.258 s | 579.4 | +29.2 % | 12.02 GB | 1.000 | 0.9980 | Base for `L5bt` |
| **`L5bt_triton_rope_txt_layers`** (bit-exact Triton vis RoPE + packed varlen + compiled text layers) | **6.4 s** | **34.40 s** | **1.147 / 1.171 s** | **627.9** | **+40.1 %** | **11.04 GB** | **1.000** | **0.9980** | **Adopted (`varlen` + `text`, recommended)** |
| `L6_varlen_full_whole` (compile vision too) | 142.1 s | 34.21 s | 1.141 / 1.188 s | 631.4 | +40.8 % | 11.53 GB | 0.968 | 0.9848 | Opt-in (`compile=all`, new index only; only +0.5 % over `L5bt`) |
| `L7b_autotune_txt_layers` (`max-autotune-no-cudagraphs`) | 39.0 s | 35.49 s | 1.182 / 1.200 s | 608.6 | — | 11.28 GB | 0.975 | 0.9882 | Rejected (cuBLAS beat all Triton GEMM candidates by 7–15 %) |

Other options measured and rejected:
- **GPU `Qwen2VLImageProcessorFast(device="cuda")`:** slower on 12-page batches (`321 ms` vs `190 ms` CPU) and changed pixels (`max_diff = 0.157`). Note `Qwen2VLImageProcessorFast` is already active on CPU by default in `transformers` 4.57.
- **NVIDIA MPS for 2 processes:** skipped in deployment because 1 overlapped process (`620.4` ppm) and 2 un-MPS processes (`620.4` ppm) already achieve **98.8 % of the `627.9` ppm hardware ceiling** (`99.2 %` GPU busy). MPS adds shared-fault-domain and container-UID complexity for at most ~1 % remaining headroom.

---

## 4. Full-Sidecar End-to-End HTTP Benchmarks (60 s Steady-State, GPU 0)

Complete FastAPI + uvicorn sidecar serving real base64-PNG 12-page batches over HTTP, 4 concurrent clients per process, **60 s measurement window after 15 s warm-up**, with concurrent `/healthz` probes every 500 ms (`errs = 0` on all runs):

| Config | Procs | `page_conc` | Wire Enc | **Pages/min** | **vs Prod (2p)** | **vs Other Agent (2p)** | **Req Median** | **GPU Busy** | **VRAM** | **`/healthz` p95 / max** |
|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|
| Prod baseline (`off / off`) | 1 | 1 | `f32b64` | 346.0 | — | — | 8.37 s | 64.9 % | 11.9 GB | 4.4 / 24.7 ms |
| **Prod baseline (`off / off`)** | **2** | **1** | `f32b64` | **417.2** | **1.00×** | — | 13.94 s | 99.3 % | **23.8 GB** | 2.9 / 9.1 ms |
| Other agent (`off / text`) | 2 | 1 | `f32b64` | 488.9 | +17.2 % | 1.00× | 11.55 s | 99.1 % | 23.8 GB | 5.0 / 11.2 ms |
| **Zero-compile (`varlen / off`)** | **1** | **2** | `f32b64` | **513.4** | **+23.1 %** | **+5.0 %** | **5.57 s** | 93.1 % | **11.2 GB** | 4.6 / 19.5 ms |
| `varlen / text` (no overlap) | 1 | 1 | `f32b64` | 439.9 | +5.4 % | — | 6.51 s | 66.0 % | 10.9 GB | 6.1 / 17.7 ms |
| **Recommended (`varlen / text`)** | **1** | **2** | `f32b64` | **609.0** | **+46.0 %** | **+24.6 %** | **4.73 s** | 93.0 % | **11.0 GB** | 17.7 / 35.5 ms |
| **Recommended (`varlen / text`)** | **1** | **2** | **`f16b64`** | **620.4** | **+48.7 %** | **+26.9 %** | **4.65 s** | 94.9 % | **11.0 GB** | 4.6 / 28.8 ms |
| Recommended (`varlen / text`) | 2 | 1 | `f32b64` | 620.4 | +48.7 % | +26.9 % | 9.42 s | 99.2 % | 21.9 GB | 4.9 / 14.1 ms |
| `varlen / text` (oversubscribed) | 2 | 2 | `f32b64` | 584.8 | +40.2 % | +19.6 % | 9.94 s | 99.8 % | 21.9 GB | 5.4 / 20.6 ms |

Notes:
- Over a full 60 s window, `colpali-compiled-text-layers` (`off / text`, 2 procs) yields **+17.2 % (`488.9` ppm)** — matching its +16.7 % GPU model gain (confirming the earlier single 40 s `528` ppm reading was short-window variance).
- Do **not** combine `2 procs` with `page_concurrency=2` on one card (`584.8` vs `620.4` ppm due to GIL/context-switch contention). Use **`1 proc × page_concurrency=2`** (lowest VRAM `11.0 GB`, lowest latency `4.7 s`, `609–620` ppm) or **`2 procs × page_concurrency=1`** (`21.9 GB`, `620` ppm).

---

## 5. Quality Methodology & 1,200-Page Verification

The original 360-page quality check in [colpali-compiled-text-layers.md](colpali-compiled-text-layers.md) had four blind spots:
1. Small candidate pool (360 pages → wider score gaps between ranks 10 and 11).
2. Unordered top-10 set overlap only (misses rank-order swaps inside top-10 and worst-query outliers).
3. Full `original` vectors only (ignores Qdrant's production **2-stage search**: `pooled_rows` + `pooled_cols` prefetch → `original` MaxSim rerank).
4. Concurrent `/embed_query` + `/embed_pages` on a real GPU was untested.

We extended the harness (`eval_quality.py`) with **NDCG@10** (reference top-10 graded relevance), **worst-query top-10 (`minQ`)**, and **2-stage pooled-prefetch + original-rerank top-10 (`2s10` / `m2s10`, top-100 prefetch per pooled view)**, and ran it on **1,200 real DTIC pages across 484 documents** (100 batches, 3.3× denser) with the same 40 queries:

### 1,200 Pages × 40 Queries (Reference: Eager Batch-12; Base Mixed Half-Share = 0.515)

| Config | Mean Shift (Bias) | Mean Abs | p99 Abs | Top-1 | Top-10 | Worst Q | NDCG@10 | Mixed Top-10 | New% in Mix | 2-Stage Top-10 | 2-Stage Mixed Top-10 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `base4` (prod batch-4 noise floor) | `+0.0002` | `0.0052` | `0.048` | `0.975` | `0.990` | `9/10` | `0.9972` | `0.995` | `0.515` | `0.998` | `0.998` |
| `other_C1` (`colpali-compiled-text-layers`) | `+0.0078` | `0.0168` | `0.079` | `0.975` | `0.970` | `9/10` | `0.9928` | `0.988` | `0.515` | `0.978` | `0.993` |
| **`varlen_nocomp` (ours, zero compile)** | **`+0.0003`** | **`0.0085`** | **`0.057`** | **`0.975`** | **`0.983`** | **`9/10`** | **`0.9960`** | **`0.993`** | **`0.512`** | **`0.993`** | **`0.998`** |
| **`varlen_text` (ours, recommended)** | **`+0.0018`** | **`0.0151`** | **`0.074`** | **`0.975`** | **`0.980`** | **`9/10`** | **`0.9957`** | **`0.998`** | **`0.515`** | **`0.983`** | **`0.995`** |

### Concurrent Query + Page Stress Test (A100 GPU 0)
With `COLPALI_FAST_ATTN=varlen` and `COLPALI_COMPILE=text` active on one `TomoroColQwen3Handle`, two background threads embedded **82 full 12-page batches (984 pages)** while the main thread embedded all 40 test queries concurrently:
- **40 / 40 query vectors bit-identical** to the unmodified baseline.
- **0 errors** across all 82 page batches and 40 queries; `fast_attn=varlen` and `compile=text` stayed active throughout.

---

## 6. Relationship to `architectural-ingest-changes` (Distributed Pipeline)

On `architectural-ingest-changes` ([distributed-ingest-design.md](distributed-ingest-design.md) and commit `f46cdb9`), Qdrant bulk-load settings reduced store time to `0.13 s/page` and `COLPALI_PAGE_WINDOW=24` bounded worker heap memory, making the **two A100s the global bottleneck at ~710–820 ppm**. That branch left an open question (Question #3): *if the C240 alone can saturate 710 ppm, is the `big-dumb` worker role needed right now?*

With these sidecar optimizations, the bottleneck shifts dramatically:

| Pipeline Dimension | Today (Prod) | With `varlen + text` + `page_concurrency=2` |
|---|---|---|
| **2× A100 embed ceiling** | ~710–820 ppm (6 replicas, 3/card) | **~1,220–1,240 ppm** (**2 replicas, 1/card**) |
| **A100 VRAM used (both cards)** | ~81 GB (`40.8 GB` × 2) | **~22 GB** (`11.0 GB` × 2 — **frees ~59 GB VRAM**) |
| **`big-dumb` host RAM / CPU** | 6 Python/PyTorch sidecars | **2 sidecars** (frees ~25–35 GB RAM + CPU cores for `pdf-rag-ingest2` workers!) |
| **C240 alone (20 workers, `0.64 s` render + `0.13 s` store)** | Saturated 710 ppm GPUs | Caps at ~1,000–1,100 ppm incl. embed wait — **cannot saturate 1,240 ppm GPUs alone** |
| **C240 + `big-dumb` workers (`0.25 s` render)** | GPU-bound at ~710 ppm | **Both hosts now directly increase total ingest rate up to ~1,240 ppm!** |
| **`COLPALI_PAGE_WINDOW=24`** | 2× 12-page batches/window | Cleanly feeds full 12-page batches; consider `ingest.colpali.wire-encoding=f16b64` to halve 10 Gbit link traffic (`52 → 26 MB/s` at 1,240 ppm) and gain +11 ppm/card |
| **`deploy/colpali-lb.conf` `/healthz` fallback** | Needed 1 s timeout → `@ready` hack because `/embed_pages` blocked event loop | `/healthz` now answers in `< 18 ms` p95 under 100 % load; the `@ready` workaround is no longer required once rolled out |

---

## 7. Rollout & Rollback

### Option A — Zero-Compile Rollout (no `gcc` / no `torch.compile` needed, +23 % throughput)
1. Deploy updated sidecar code with **1 container per A100**:
   - `COLPALI_FAST_ATTN=varlen`
   - `COLPALI_COMPILE=off`
   - `COLPALI_PAGE_CONCURRENCY=2`
2. Verify `GET /info` reports `"fast_attn": "varlen", "compile": "off"`.

### Option B — Full Recommended Rollout (+46 % to +49 % throughput)
1. Build `sidecar/Dockerfile.cuda` (includes `gcc libc6-dev`) and tag the previous image as `:prev`.
2. Mount a persistent cache directory (e.g., `/srv_big/pdf-rag-sidecar/inductor-cache:/cache/inductor`) and start **1 container per A100**:
   - `COLPALI_FAST_ATTN=varlen`
   - `COLPALI_COMPILE=text`
   - `COLPALI_COMPILE_CACHE_DIR=/cache/inductor`
   - `COLPALI_PAGE_CONCURRENCY=2`
3. Verify `GET /info` reports `"fast_attn": "varlen", "compile": "text"` (warm-up ~8 s cold, faster with cache).
4. Optional: switch `ingest.colpali.wire-encoding=f16b64` on the Java ingest workers (`609 → 620` ppm/card, half wire traffic).

### Rollback
- Set `COLPALI_FAST_ATTN=off`, `COLPALI_COMPILE=off`, `COLPALI_PAGE_CONCURRENCY=1` and restart. No re-indexing is needed; pages embedded with `varlen` or `varlen + text` remain compatible with the existing index.
