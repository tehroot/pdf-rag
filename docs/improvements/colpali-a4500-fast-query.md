# ColPali RTX A4500 Query-Embedding Optimization: Triton + FlashAttention-2 + Static CUDA Graphs

| | |
|---|---|
| Date | 2026-12-26 – 2026-12-27 |
| Branch | `feat/a4500-fast-query` (branched cleanly off `main` @ `d07f543`) |
| Target Hardware | `big-dumb` GPU 1 — NVIDIA RTX A4500 (`sm_86`, 20 GiB GDDR6, 320-bit bus, `640 GB/s` spec / `568.8 GB/s` measured copy BW, UUID `GPU-b674f71d-17e7-f721-424c-ef445b4775a1`) |
| Target Model | `TomoroAI/tomoro-colqwen3-embed-4b`, revision `bf790bd8780b098b86453444632a184bb770be1a` (Qwen3-VL text backbone + 320-dim linear projection + L2 norm) |
| Status | **Implemented, unit-tested (93 passed), shadow-verified, and live on `colpali-q-a4500` (`10.250.0.2:8120`) via `pdf-rag-colpali-server:a4500-opt`.** All new switches default to `off` / `false` so existing A100 page/query containers are unaffected. |
| Directive | **Accuracy first, speed second.** Retain or improve token-level embedding accuracy relative to live A4500 and true FP32 ground truth; evaluate 8-bit (`Q8_0`, `INT8`, `FP8`) thoroughly to empirically verify whether sub-16-bit precision preserves token accuracy. |
| Headline Result | **2.16× faster end-to-end HTTP `/embed_query`** (`34.0 ms → 15.74 ms` median, p95 `16.29 ms`, max `16.65 ms`; `66.9 QPS` under 4-thread concurrency), **14.16 ms GPU forward** (**90.3 %** of A4500's measured GDDR6 streaming copy floor), **strictly higher FP32 accuracy** (`0.999984` mean / `0.9976` min / `0` tokens `< 0.99` vs. live BF16's `0.999193` / `0.8952` / `1`), and **`-560 MiB` VRAM** (`8,726 → 8,166 MiB`). |

---

## 1. Executive Summary & Architectural Decision

Prior to this change, `colpali-q-a4500` on `big-dumb` GPU 1 ran `pdf-rag-colpali-server:e1` (uncompiled PyTorch 2.8.0 eager BF16 with `use_cache=True`, full VLM vision encoder resident in VRAM, and Pydantic float-list serialization on `/embed_query`), serving single queries (`N = 13–24` tokens) at **34 ms median HTTP latency**.

At batch=1 (`N = 13–24`), `TomoroAI/tomoro-colqwen3-embed-4b` is strictly **memory-bandwidth and kernel-launch bound**:
- Text backbone weights (36 Qwen3 layers, no `lm_head`): **7.27 GB** in 16-bit.
- Measured RTX A4500 GDDR6 streaming copy bandwidth: **568.8 GB/s** (`640 GB/s` theoretical 320-bit × 16 Gbps).
- **Physical 16-bit weight-read floor:** `7.27 GB / 568.8 GB/s = 12.78 ms`.

We evaluated **15 configurations** across PyTorch eager, static CUDA Graphs, `torch.compile` (`default` and `max-autotune`), hand-fused Triton + FlashAttention-2, `llama.cpp` CUDA (`BF16`, `F16`, `Q8_0`), Triton W8A16 `INT8` (per-channel and group-32), and emulated W8A16 `FP8-E4M3` / `FP8-E5M2`.

### Decisions Made

1. **Selected production path (`COLPALI_FAST_QUERY=cudagraph`, `COLPALI_DTYPE=float16`, `COLPALI_QUERY_ONLY=true`):**
   - **Hybrid GEMM layout:** horizontally fuse `Q + K + V` into one cuBLAS GEMM per layer (`-0.42 ms`), while keeping `Gate` and `Up` separate (`-0.19 ms` vs. fused Gate+Up, hitting `537.5 GB/s` = 94.5 % of copy BW).
   - **Fused Triton elementwise kernels + native FlashAttention-2:** collapse ~2,000 tiny PyTorch ops across 36 layers into 5 Triton/FA2 launches per layer (`RMSNorm`, `Add + RMSNorm`, `QKV split + Q/K-Norm + RoPE`, `aten._flash_attention_forward`, `SwiGLU`).
   - **Right-padded static CUDA Graphs (`buckets = 16, 24, 32, 48, 64, 128, 256`):** eliminate 100 % of the ~13 ms Python/CUDA dispatch gap; strictly causal attention guarantees right-padding is mathematically invariant for tokens `0..L-1`. Queries with `L > 256` execute dynamically through the exact same fused Triton + FA2 kernels.
   - **FP16 over BF16:** on A4500, FP16 is simultaneously **faster** (`14.16 ms` vs. `14.52 ms` GPU) and **dramatically more accurate** against true FP32 ground truth (`mean 0.999984, min 0.9976, 0 tokens < 0.99` vs. live A4500 BF16 `mean 0.999193, min 0.8952, 1 token < 0.95`), with **7.7× activation headroom** below FP16 max (`8,488 / 65,504`) and a runtime `np.isfinite()` guard on every request.
   - **Zero-Pydantic `orjson` `/embed_query` serialization:** matches `/embed_pages` (`embed_pages_bytes`) by serializing float32 numpy directly via `orjson.OPT_SERIALIZE_NUMPY` with identical JSON wire shape.
   - **Query-only VRAM trim (`COLPALI_QUERY_ONLY=true`):** strips `vlm.model.visual` before moving tensors to CUDA and frees the CPU model copy once `QueryFastPath` owns GPU weights (`8,726 → 8,166 MiB`, freeing `560 MiB` on GPU 1).

2. **Rejected alternatives (with measured evidence in Section 4):**
   - **All 8-bit formats (`Q8_0`, `INT8`, `FP8`):** rejected under the accuracy-first directive. Every 8-bit format degrades token-level cosine (`mean 0.975–0.998`, `6–98` tokens `< 0.99`, `52–285` `< 0.999` vs. FP32). Furthermore, `llama.cpp` CUDA `Q8_0` (`15.44 ms`) is **slower** than 16-bit Triton + CUDA Graph (`14.16 ms`), and Ampere `sm_86` lacks native `fp8e4m3` tensor cores.
   - **`llama.cpp` CUDA (`BF16`/`F16`):** slower (`~20.0–20.3 ms` GPU vs. `14.16 ms`) and introduces a second model format/serving stack on `big-dumb`.
   - **`torch.compile` (`default` / `max-autotune`):** slower startup (54–83 s compile vs. 3.85 s), slightly slower runtime (`14.92 ms` vs. `14.16 ms`), and worse vector parity in BF16 (`min 0.831` vs. A4500).

---

## 2. Root-Cause Profiling & Roofline Analysis

All profiling ran on `big-dumb` GPU 1 (`NVIDIA RTX A4500`, Driver `610.43.03`, CUDA `13.3`, PyTorch `2.8.0`, `transformers` `4.57.6`) against the 16 DTIC queries in `/srv_big/bc250-gguf/tokens.json` (285 total tokens, 13–24 tokens/query, including the 10 trailing `<|endoftext|>` pad tokens required by ColQwen3).

### 2.1 Measured Hardware Ceiling

Streaming copy benchmark (`256 MB` BF16 `dst.copy_(src)`, 50 iterations on GPU 1):
- **Theoretical peak:** `320 bit × 16 Gbps / 8 = 640.0 GB/s`
- **Measured streaming copy BW:** **`568.8 GB/s`** (88.9 % of spec)
- **Physical 16-bit weight-read floor (`7.27 GB`):** **`12.78 ms`**

### 2.2 Live `:e1` Baseline Breakdown (`n = 20`, `torch.profiler`)

| Component | Live `:e1` (`use_cache=True`) | Share / Cause |
|---|---:|---|
| `aten::mm` (252 cuBLAS BF16 GEMMs across 36 layers) | **14.27 ms** | 77.3 % of actual GPU compute (`509 GB/s` avg) |
| ~2,000 tiny unfused ops (`mul`, `mean`, `copy_`, `add`, `cat`, `rsqrt`, `pow`, RoPE, SiLU, SDPA) | **4.19 ms** | 22.7 % of actual GPU compute |
| **Total GPU kernel time (`Self CUDA total`)** | **18.46 ms** | — |
| Python/CPU dispatch gaps + `create_causal_mask` sync + KV cache allocation | **12.91 ms** | GPU sits idle between ~2,000 tiny launches (`use_cache=True` costs `1.82 ms` alone) |
| Tokenization + H2D + D2H | **0.29 ms** | `tok = 0.16 ms`, `h2d = 0.06 ms`, `d2h = 0.07 ms` |
| **Python end-to-end (`total_py`)** | **31.66 ms** | — |
| FastAPI + Pydantic `list[list[float]]` validation + JSON encode | **~2.3 ms** | Validates 6,400 Python floats per 20-token query |
| **Live HTTP `/embed_query` median** | **~34.0 ms** | **2.66× slower than physical floor (`12.78 ms`)** |

### 2.3 Per-Projection cuBLAS BF16 Efficiency at `S = 20` (Why Hybrid Fused-QKV + Separate Gate/Up)

Microbenchmarking each Qwen3-4B linear projection across 200 iterations on GPU 1 revealed a counterintuitive cuBLAS tile-selection boundary on `sm_86`:

| Projection (× 36 layers) | Per-call | 36-layer total | Effective BW | % of 568.8 GB/s copy BW | Decision |
|---|---:|---:|---:|---:|---|
| `Q_proj` (`4096 × 2560`) | 42.90 µs | 1.54 ms | 495.0 GB/s | 87.0 % | — |
| `K_proj` (`1024 × 2560`) | 14.76 µs | 0.53 ms | 365.0 GB/s | 64.2 % | Starved (small `M`) |
| `V_proj` (`1024 × 2560`) | 14.67 µs | 0.53 ms | 367.1 GB/s | 64.5 % | Starved (small `M`) |
| **Fused `QKV` (`6144 × 2560`)** | **60.57 µs** | **2.18 ms** | **525.1 GB/s** | **92.3 %** | **Adopted (`-0.42 ms` vs. 2.60 ms separate)** |
| `O_proj` (`2560 × 4096`) | 51.34 µs | 1.85 ms | 413.7 GB/s | 72.7 % | Kept |
| **`Gate_proj` (`9728 × 2560`)** | **93.58 µs** | **3.37 ms** | **537.5 GB/s** | **94.5 %** | **Kept separate (`-0.19 ms` vs. fused)** |
| **`Up_proj` (`9728 × 2560`)** | **93.61 µs** | **3.37 ms** | **537.3 GB/s** | **94.5 %** | **Kept separate (`-0.19 ms` vs. fused)** |
| Fused `Gate+Up` (`19456 × 2560`) | 192.49 µs | 6.93 ms | 522.1 GB/s | 91.8 % | Rejected (`+0.19 ms` slower than separate) |
| `Down_proj` (`2560 × 9728`) | 102.05 µs | 3.67 ms | 492.9 GB/s | 86.7 % | Kept |

Combining **Fused QKV (`2.18 ms`) + Separate Gate & Up (`6.74 ms`) + O (`1.85 ms`) + Down (`3.67 ms`)** yields **`14.44 ms`** of cuBLAS GEMM time in BF16 (and **`14.16 ms`** total end-to-end GPU time in FP16 including all Triton/FA2/embedding/projection kernels — **90.3 % of A4500's physical GDDR6 streaming ceiling**).

---

## 3. Code Changes & Architectural Traceability

Every change is isolated, opt-in (zero behavior change when env vars are unset), and preserves the exact HTTP wire contract consumed by Java `ColPaliClient` and Python clients.

| File | Symbols Added / Modified | Purpose & Contract |
|---|---|---|
| [`sidecar/src/colpali_server/query_fast_path.py`](../../sidecar/src/colpali_server/query_fast_path.py) *(new)* | `DEFAULT_BUCKETS`, `_build_triton_kernels`, `QueryFastPath` | Self-contained zero-dependency Triton + FA2 + CUDA Graph query engine. |
| [`sidecar/src/colpali_server/config.py`](../../sidecar/src/colpali_server/config.py) | `Settings.fast_query`, `Settings.query_only` | Adds `COLPALI_FAST_QUERY` (`"off"` \| `"cudagraph"`, default `"off"`) and `COLPALI_QUERY_ONLY` (`bool`, default `False`). |
| [`sidecar/src/colpali_server/schemas.py`](../../sidecar/src/colpali_server/schemas.py) | `InfoResponse.fast_query`, `InfoResponse.query_only` | Exposes live runtime state on `GET /info` (backwards-compatible optional fields with defaults). |
| [`sidecar/src/colpali_server/tomoro.py`](../../sidecar/src/colpali_server/tomoro.py) | `TomoroColQwen3Handle.__init__`, `fast_query_mode`, `query_only`, `_enable_fast_query`, `embed_query_array`, `embed_query` | Strips `vlm.model.visual` before CUDA transfer in `query_only` mode; wires `QueryFastPath` under `_gpu_lock`; preserves OOM passthrough and eager fallback on non-OOM faults. |
| [`sidecar/src/colpali_server/inference.py`](../../sidecar/src/colpali_server/inference.py) | `embed_query_bytes` | Serializes `embed_query_array()` float32 numpy directly via `orjson.dumps({"vectors": arr}, option=orjson.OPT_SERIALIZE_NUMPY)` — identical wire JSON to `EmbedQueryResponse`. |
| [`sidecar/src/colpali_server/main.py`](../../sidecar/src/colpali_server/main.py) | `info`, `embed_pages`, `embed_query` | Reports `fast_query`/`query_only` on `/info`; returns HTTP `501` on `/embed_pages` when `query_only=True`; routes `/embed_query` through `embed_query_bytes`. |
| [`sidecar/tests/test_query_fast_path.py`](../../sidecar/tests/test_query_fast_path.py) *(new)* | 7 unit tests | Validates settings, buckets, `/info`, HTTP `501`, `orjson` wire parity, HTTP round-trip, and OOM vs. runtime fallback without needing torch. |
| [`deploy/bigdumb-query-a4500-compose.yml`](../../deploy/bigdumb-query-a4500-compose.yml) *(new)* | `colpali-q-a4500` service | Canonical compose definition matching `/srv_big/pdf-rag-sidecar/docker-compose.query-a4500.yml` on `big-dumb`. |
| [`sidecar/README.md`](../../sidecar/README.md) | Embed path & Configuration tables | Documents new flags, `embed_query_bytes`, and updated test count (`93 passed`). |

### 3.1 Key Correctness & Memory Invariants in `QueryFastPath`

1. **Causal Right-Padding Invariance:**
   Single-query tokenization (`process_texts(texts=[query])`) emits a single contiguous sequence of length `L` with an all-1s `attention_mask` (`L` valid tokens, ending with `10 × <|endoftext|>`). When `L <= 256`, `embed_ids` copies `ids_1d_cpu` into `self._ids_buf[:L]`, fills `self._ids_buf[L:S]` with `pad_token_id` (`151643`), and replays the pre-captured CUDA Graph for bucket `S` (`16, 24, 32, 48, 64, 128, 256`). Because FlashAttention runs with `is_causal=True` and every layer's RMSNorm, RoPE, linear projection, and SwiGLU are strictly token-independent, positions `0..L-1` never read positions `L..S-1`. Slicing `out_buf[:L]` is mathematically identical to unpadded execution.
   - *Guard:* `TomoroColQwen3Handle.embed_query_array` explicitly checks `attn_mask is None or bool(attn_mask.all().item())` before entering `QueryFastPath`, falling back to eager if a future processor ever introduces left-padding on a single query.
2. **Dynamic Long-Query Fallback (`L > 256`):**
   If a query exceeds `256` tokens, `embed_ids` calls `_run_dynamic`, which computes rotary `cos`/`sin` for exact length `S = L` and executes the exact same `_forward_into` fused Triton + FA2 kernels eagerly on GPU (no truncation, no graph recapture, no OOM from oversized static buffers).
3. **Shared Workspace & Shared CUDA Graph Memory Pool:**
   All 7 bucket graphs slice from one pre-allocated workspace (`max_bucket = 256`) and share a single `torch.cuda.graph_pool_handle()`. Serialized access is guaranteed by `TomoroColQwen3Handle._gpu_lock`. This saves ~350 MiB of workspace VRAM and keeps total container VRAM at `8,166 MiB` (`-560 MiB` vs. `:e1`).
4. **Race-Free Pinned Host Transfers:**
   Input token IDs are copied into a pinned CPU staging buffer (`_cpu_ids_buf`) before async H2D transfer, and final FP32 normalized outputs (`L × 320 × 4 B` ≈ 25 KB) are copied synchronously into a pinned CPU buffer (`_cpu_out_buf`) and `.copy()`'d before releasing `_gpu_lock`.
5. **Runtime Finiteness Guard & Fault Isolation:**
   Every response is checked with `np.isfinite(arr).all()` on CPU (~2 µs). If non-finite values ever occurred, `embed_ids` raises `FloatingPointError`: on shared hosts (`_model is not None`), `TomoroColQwen3Handle` permanently disables `fast_query` (`fast_query_mode → "off"` on `/info`) and transparently retries eager; in `query_only=True` mode (where the duplicate CPU model was freed to save RAM), the error surfaces explicitly rather than returning corrupted vectors. `torch.OutOfMemoryError` is always re-raised without disabling `fast_query`.

---

## 4. Complete Experimental Matrix & Traceability

All 15 configurations were benchmarked on `big-dumb` GPU 1 (isolated shadow containers while live `colpali-q-a4500` remained running on `:e1`). Reference files:
- Queries: `/srv_big/bc250-gguf/tokens.json` (16 DTIC queries, 285 tokens, lengths 13–24)
- Live A4500 reference: `/srv_big/bc250-gguf/ref.npz` (collected from live `colpali-q-a4500` `:e1`, BF16 eager)
- Live A100 control: `/srv_big/bc250-gguf/ref_a100.npz` (collected from live A100 sidecar, BF16 eager)
- True FP32 ground truth: computed on CPU in `torch.float32` from the exact same `bf790bd8780b` snapshot (text-only + `embedding_proj_layer`)

Cosine similarity is computed in `float64` on L2-normalized vectors: `(a / ||a||) · (b / ||b||)`.

| # | Configuration (A4500 GPU 1) | GPU ms | Python ms | HTTP ms | vs. Live A4500 (mean / min / `<0.99` / `<0.95`) | vs. True FP32 (mean / min / `<0.99` / `<0.95`) | VRAM | Verdict |
|---:|---|---:|---:|---:|---|---|---:|---|
| 1 | Live `:e1` Eager BF16 (`use_cache=True`) | 31.37 | 31.66 | ~34.0 | `1.000000 / 1.0000 / 0 / 0` (ref) | `0.999193 / 0.8952 / 1 / 1` | 8.7 GB | Baseline |
| 2 | Eager BF16 (`use_cache=False`, drop vision) | 29.56 | 29.84 | ~32.0 | `1.000000 / 1.0000 / 0 / 0` (`max_abs=0`) | `0.999193 / 0.8952 / 1 / 1` | 8.1 GB | Intermediate |
| 3 | Eager BF16 + CUDA Graph (exact-S) | 17.69 | 17.91 | ~19.3* | `1.000000 / 1.0000 / 0 / 0` (`max_abs=0`) | `0.999193 / 0.8952 / 1 / 1` | 8.1 GB | Bit-exact runner-up |
| 4 | Eager BF16 + CUDA Graph (pad 16/24/32) | 17.86 | 18.08 | ~19.5* | `0.999987 / 0.9995 / 0 / 0` (`0 <0.999`) | `0.999193 / 0.8952 / 1 / 1` | 8.1 GB | Runner-up |
| 5 | `torch.compile(default)` + CUDA Graph (BF16) | 14.92 | 15.14 | ~16.5* | `0.998821 / 0.8312 / 2 / 1` | — | 8.1 GB | Slow compile (54 s) |
| 6 | `torch.compile(max-autotune)` + CUDA Graph (BF16) | 14.93 | 15.16 | ~16.5* | `0.998753 / 0.8701 / 5 / 1` | — | 8.1 GB | Slow compile (83 s) |
| 7 | Sep-GEMM Triton + FA2 + CUDA Graph (BF16) | 14.71 | 14.92 | ~16.3* | `0.998931 / 0.9243 / 4 / 2` | `0.999338 / 0.9564 / 3 / 0` | 8.1 GB | Superseded by #9 |
| 8 | Hybrid FusedQKV + Triton + FA2 + CG (BF16) | 14.52 | 14.71 | ~16.1* | `0.998932 / 0.9150 / 4 / 1` | `0.999150 / 0.8903 / 5 / 1` | 8.1 GB | Supported via env var |
| 9 | **Hybrid FusedQKV + Triton + FA2 + CG (FP16)** | **14.16** | **14.37** | **15.74** | **`0.999206 / 0.9010 / 1 / 1`** | **`0.999984 / 0.9976 / 0 / 0`** | **8.1 GB** | **★ Deployed (`a4500-opt`)** |
| 10 | `llama.cpp` CUDA BF16 (`llamacpp160g-mainline`) | ~20.0 | — | ~23* | `0.999035 / 0.8671 / 1 / 1` | `0.999962 / 0.9976 / 0 / 0` | ~8.2 GB | Slower + 2nd stack |
| 11 | `llama.cpp` CUDA F16 | 20.26 | — | ~23* | `0.999318 / 0.9843 / 2 / 0` | `0.999570 / 0.9572 / 1 / 0` | ~8.2 GB | Slower + 2nd stack |
| 12 | `llama.cpp` CUDA `Q8_0` | 15.44 | — | ~18* | `0.997921 / 0.8952 / 6 / 1` (`93 <0.999`) | `0.998115 / 0.9179 / 9 / 2` | ~4.4 GB | Rejected (slower + drift) |
| 13 | Triton W8A16 `INT8` (group-32) + CG | 14.14 | 14.38 | ~15.8* | `0.996702 / 0.6024 / 6 / 3` (`58 <0.999`) | `0.997073 / 0.5607 / 6 / 3` | 4.8 GB | Rejected (accuracy loss) |
| 14 | Triton W8A16 `INT8` (per-channel) + CG | 10.15 | 10.36 | ~11.8* | `0.996444 / 0.8945 / 23 / 3` (`177 <0.999`) | `0.997099 / 0.8761 / 21 / 1` | 4.6 GB | Rejected (accuracy loss) |
| 15 | W8A16 `FP8-E4M3` (g32 / per-ch) & `FP8-E5M2` (g32) | N/A† | — | — | `E4M3 g32: 0.9958 / 16 <0.99`; `E5M2: 0.9759 / 98 <0.99` | `E4M3 g32: 0.9965 / 14 <0.99`; `E5M2: 0.9748 / 102 <0.99` | — | Rejected (no `sm_86` FP8 + drift) |

*\*Estimated HTTP adds the measured `+1.37 ms` orjson HTTP delta (`15.74 - 14.37 ms`). Configuration #9 was measured end-to-end over real HTTP.*
*†Triton on Ampere `sm_86` raises `ValueError: type fp8e4nv not supported in this architecture`. FP8 accuracy was evaluated via fake-quantized W8A16 dequantization.*

### 4.1 Per-Token Outlier Audit (Why FP16 Beats Both Live BF16 GPUs)

Inspecting every single token across all 285 tokens where any pair fell below `0.99` revealed **only one token** (`q7`, token index `17/21`, id `151643` = trailing `<|endoftext|>` pad token):

| Comparison | Cosine on `q7 tok[17/21]` (pad token) | Interpretation |
|---|---:|---|
| **`a4500-opt` (FP16) vs. True FP32** | **`0.999896`** | Matches true FP32 to four nines |
| Live A4500 (`:e1`, BF16) vs. True FP32 | `0.895153` | BF16 7-bit mantissa drift across 36 layers |
| Live A100 (BF16) vs. True FP32 | `0.925873` | BF16 7-bit mantissa drift across 36 layers |
| `a4500-opt` (FP16) vs. Live A4500 (BF16) | `0.901020` | Entire delta comes from live BF16's drift from FP32 |

Every single non-pad content token across all 16 queries had cosine `> 0.99` against both live A4500 and true FP32 (`min 0.997648` vs. FP32).

---

## 5. FP16 Dynamic-Range & Overflow Safety Audit

Because FP16 has a smaller exponent range (`±65,504`) than BF16 (`±3.4×10^38`), we instrumented forward hooks on every `layer`, `self_attn`, `mlp`, and `embedding_proj_layer` across all 36 layers in FP16 and ran **24 stress queries** (all 16 DTIC queries plus `"a"`, `"?"`, `"1234567890"`, multilingual/symbol unicode `"ΔT = 1,250.5 °C — §3.14 (μm) 日本語 тест"`, repeated tokens `"the " * 60` and `"hypersonic " * 120`, and concatenated multi-sentence queries up to **362 tokens**):

| Submodule (all 36 layers) | Max `|activation|` | Headroom vs. FP16 Max (`65,504`) | Non-finite tensors |
|---|---:|---:|---:|
| Decoder layer `hidden_state` | `8,488.0` | **7.72×** | 0 |
| `mlp` output | `8,264.0` | **7.93×** | 0 |
| `self_attn` output | `161.88` | **404.6×** | 0 |
| `embedding_proj_layer` output | `13.75` | **4,763.9×** | 0 |

Combined with the per-request `np.isfinite(arr).all()` check in `QueryFastPath.embed_ids`, FP16 is safe across normal and adversarial queries. If a future model checkpoint ever exhibits larger activation spikes, switching `COLPALI_DTYPE=bfloat16` in the compose file retains the exact same `QueryFastPath` at `14.52 ms` GPU (`+0.36 ms`).

---

## 6. Verification & Testing Evidence

### 6.1 Unit Test Suite (`pytest`)

Ran against `sidecar/tests` (`PYTHONPATH=sidecar/src sidecar/.venv/bin/pytest -v sidecar/tests`):
- **93 passed, 0 failed** (86 existing sidecar tests + 7 new tests in `test_query_fast_path.py` covering settings validation, bucket invariants, `/info` reporting, HTTP `501` on `/embed_pages` in `query_only` mode, `orjson` byte parity vs. Pydantic, HTTP round-trip, OOM passthrough, and runtime fault fallback).

### 6.2 Isolated Shadow HTTP Evaluation (`127.0.0.1:18120`, GPU 1)

Before touching production, `pdf-rag-colpali-server:a4500-opt` ran in an isolated shadow container (`colpali-q-a4500-shadow`) alongside live `colpali-q-a4500` on GPU 1:

- **Cold startup → `/healthz` ready:** `10 s` (`3.85 s` Triton JIT + 7 CUDA Graph captures).
- **VRAM footprint:** `8,166 MiB` (`-560 MiB` vs. live `:e1`'s `8,726 MiB`).
- **Contract checks:** `/healthz` → `200 {"status":"ok","ready":true}`; `/info` → `200` with `"fast_query":"cudagraph","query_only":true`; blank query → `400`; `/embed_pages` → `501`.
- **Edge-case HTTP checks:** 1-char (`11 tok`), unicode (`37 tok`), repeated tokens (`70 tok`), and long prompt (`362 tok`, exercising `L > 256` dynamic path) all returned `200`, `finite=True`, unit L2 norms (`[1.00000, 1.00000]`).
- **80-request benchmark (5 rounds × 16 DTIC queries):**
  - Median **`15.74 ms`**, p95 **`16.29 ms`**, min **`15.34 ms`**, max **`16.65 ms`**
  - 5-run bit-exact determinism: **`True`** (`np.array_equal` across all 5 rounds)
- **Token-length HTTP sweep (every CUDA Graph bucket + dynamic fallback):**

| Tokens | HTTP Median | Min / Max | Execution Path |
|---:|---:|---:|---|
| 12 | 15.24 ms | 15.19 / 15.29 ms | Static CUDA Graph (bucket 16) |
| 16 | 15.46 ms | 15.41 / 15.60 ms | Static CUDA Graph (bucket 16) |
| 21 | 15.82 ms | 15.71 / 15.83 ms | Static CUDA Graph (bucket 24) |
| 25 | 16.38 ms | 16.27 / 16.45 ms | Static CUDA Graph (bucket 32) |
| 31 | 16.53 ms | 16.45 / 16.69 ms | Static CUDA Graph (bucket 32) |
| 46 | 18.29 ms | 18.22 / 18.49 ms | Static CUDA Graph (bucket 48) |
| 61 | 19.83 ms | 19.63 / 20.00 ms | Static CUDA Graph (bucket 64) |
| 116 | 24.76 ms | 24.16 / 26.32 ms | Static CUDA Graph (bucket 128) |
| 231 | 48.41 ms | 47.22 / 48.58 ms | Static CUDA Graph (bucket 256) |
| 321 | 64.17 ms | 63.34 / 66.61 ms | Dynamic fused Triton + FA2 (`L > 256`) |

- **Concurrent load test (4 client threads × 16 queries = 64 requests):**
  - Completed in `0.96 s` → **`66.9 QPS`** (`14.9 ms/query` amortized; `p50 59.19 ms`, `p95 59.94 ms`, `max 62.54 ms` queueing latency across 4 threads)
  - Bit-identical to single-threaded outputs under concurrency: **`True`**

### 6.3 Live Production Cutover Verification (`10.250.0.2:8120`, 2026-12-27)

1. Backed up prior container inspection JSON to `/srv_big/pdf-rag-sidecar/colpali-q-a4500.inspect.bak-20261227.json`.
2. Stopped and renamed the old `:e1` container to `colpali-q-a4500-e1-backup` (stopped, 0 VRAM, preserved for instant rollback).
3. Deployed `/srv_big/pdf-rag-sidecar/docker-compose.query-a4500.yml` under compose project `colpali-query-a4500`.
4. Verified live endpoint:
   - Ready after **`11 s`** (`/healthz` → `{"status":"ok","ready":true}`)
   - `/info` → `{"model_name":"TomoroAI/tomoro-colqwen3-embed-4b","vector_dim":320,...,"fast_query":"cudagraph","query_only":true}`
   - GPU 1 total VRAM dropped from `9,215 MiB` → **`8,655 MiB`** (`11,388 MiB` free, `37 °C`)
   - 3-query live smoke test on `http://10.250.0.2:8120/embed_query`:
     - Cold P8-wake query (`14 tok`): `34.17 ms`
     - Warm query (`18 tok`): **`16.49 ms`**
     - Warm query (`21 tok`): **`17.42 ms`**

---

## 7. Operations & Maintenance Runbook

### 7.1 Environment Variables & Runtime Observability

All new knobs default to safe off states:

| Variable | Default | Live A4500 Value | Behavior |
|---|---:|---:|---|
| `COLPALI_FAST_QUERY` | `off` | `cudagraph` | Enables `QueryFastPath` on `TomoroColQwen3Handle` (CUDA + `float16`/`bfloat16` only; silently falls back to eager on CPU/MPS/FP32). |
| `COLPALI_QUERY_ONLY` | `false` | `true` | Drops `vlm.model.visual` before CUDA transfer (`-560 MiB`), drops duplicate CPU model when paired with `cudagraph`, and returns HTTP `501` on `/embed_pages`. |
| `COLPALI_DTYPE` | `bfloat16` | `float16` | `float16` gives best accuracy vs. FP32 (`0.999984`) and lowest latency (`15.74 ms`); `bfloat16` works identically (`+0.36 ms`). |
| `COLPALI_QUERY_CONCURRENCY` | `1` | `2` | Overlaps CPU tokenization & `orjson` response serialization with the active GPU CUDA Graph replay under `_gpu_lock`. |

Verify active state anytime via `GET http://10.250.0.2:8120/info`:
- Confirm `"fast_query": "cudagraph"` and `"query_only": true`.
- If `"fast_query": "off"` appears unexpectedly on a shared container, check container logs for `"query fast path disabled:"` or `"query fast path init failed"`.

### 7.2 Rebuilding & Deploying on `big-dumb`

```bash
# Build image layered on pdf-rag-colpali-server:latest (offline, ~1s)
cd /srv_big/pdf-rag-sidecar/build-a4500-opt
docker build --network=none -f Dockerfile.a4500 -t pdf-rag-colpali-server:a4500-opt .

# Deploy or restart live A4500 query sidecar
docker compose -p colpali-query-a4500 \
  -f /srv_big/pdf-rag-sidecar/docker-compose.query-a4500.yml up -d
```

*(Note: `/` on `big-dumb` has limited free space; keep build scratch and temp artifacts in `/tmp` [63 GB tmpfs] or `/srv_big`.)*

### 7.3 Switching `float16` ↔ `bfloat16`

Edit `COLPALI_DTYPE` in `/srv_big/pdf-rag-sidecar/docker-compose.query-a4500.yml` and run `docker compose -p colpali-query-a4500 -f /srv_big/pdf-rag-sidecar/docker-compose.query-a4500.yml up -d` (~11 s restart). No image rebuild required.

### 7.4 Instant Rollback to `:e1`

Option A (restart preserved `:e1` container):
```bash
docker compose -p colpali-query-a4500 \
  -f /srv_big/pdf-rag-sidecar/docker-compose.query-a4500.yml down
docker rename colpali-q-a4500-e1-backup colpali-q-a4500
docker start colpali-q-a4500
```

Option B (via compose): set `image: pdf-rag-colpali-server:e1`, `COLPALI_DTYPE: bfloat16`, remove `COLPALI_FAST_QUERY` and `COLPALI_QUERY_ONLY`, and run `up -d`.

### 7.5 Failure Modes & Triage

| Symptom | Likely Cause | Action |
|---|---|---|
| HTTP `500` with `FloatingPointError: Non-finite query embedding` | Rare FP16 overflow on a new model revision or extreme adversarial input | Switch `COLPALI_DTYPE: bfloat16` in compose and restart (`+0.36 ms`, full FP32 exponent range). |
| HTTP `501` on `/embed_pages` | Client routed page-embedding traffic to the query-only A4500 container | Fix upstream routing (`colpali-lb.conf` / ingest config) — GPU 1 is query-only. |
| Startup log `"query fast path init failed"` | Model architecture changed (e.g., non-Qwen3 checkpoint without `vlm.model.language_model`, `q_norm`/`k_norm`, or `embedding_proj_layer`) | `TomoroColQwen3Handle` automatically falls back to eager PyTorch on GPU (`fast_query: "off"` on `/info`); update `QueryFastPath` if switching model family. |
| `torch.OutOfMemoryError` on GPU 1 | Another process (`text-embed-a4500`, `roman-gpu`, or ad-hoc job) consumed GPU 1 VRAM | Check `nvidia-smi -i 1`; `colpali-q-a4500` requires `~8.2 GiB` fixed VRAM and does not grow across queries. |

### 7.6 Model-Revision & PyTorch Upgrade Checklist

Before changing `COLPALI_MODEL_REVISION` or upgrading the base PyTorch/CUDA image:
1. Verify `vlm.model.language_model` still uses Qwen3 decoder structure (`input_layernorm`, `q_proj`/`k_proj`/`v_proj`/`o_proj`, `q_norm`/`k_norm`, `post_attention_layernorm`, `gate_proj`/`up_proj`/`down_proj`, `rotary_emb`, `norm`, `embedding_proj_layer`).
2. Re-run the FP16 activation dynamic-range audit (verify `max |act| << 65,504` and `0` non-finite outputs).
3. Run a shadow container on a spare localhost port (e.g. `127.0.0.1:18120`) and confirm cosine `≥ 0.999` vs. eager FP32/BF16 on `tokens.json` before cutting over `10.250.0.2:8120`.

### 7.7 Interaction with Future BC-250 Migration

The wire contract (`POST /embed_query` → `{"vectors": [[...]]}`, `GET /info`, `GET /healthz`) is unchanged, so migrating live query traffic to the AMD BC-250 later (see `bc250-kernel/`) requires only swapping the upstream URL once a BC-250 `/embed_query` wrapper service is built.

---

## 8. Reproducibility Commands

```bash
# 1. Run full sidecar unit test suite locally (no GPU or torch required)
PYTHONPATH=sidecar/src sidecar/.venv/bin/pytest -v sidecar/tests

# 2. Verify live A4500 health, metadata, and latency on big-dumb
curl -sf http://10.250.0.2:8120/healthz
curl -sf http://10.250.0.2:8120/info
nvidia-smi -i 1 --query-gpu=memory.used,memory.free,temperature.gpu --format=csv
```
