"""Zero-dependency CUDA Graph + Triton fast path for ColQwen3 single-query embedding.

Designed for dedicated or shared CUDA sidecars serving ``/embed_query`` on
``TomoroAI/tomoro-colqwen3-embed-*`` (Qwen3-VL text backbone + 320-dim linear
projection + L2 normalization).

Architecture:
- **Hybrid GEMM layout:** Horizontally fuses ``Q + K + V`` into one cuBLAS GEMM
  per layer (saves 72 launches and improves bandwidth on small K/V projections)
  while keeping ``Gate`` and ``Up`` separate (which hit ~94.5% of RTX A4500's
  measured GDDR6 copy bandwidth at ``9728 x 2560``).
- **Fused Triton elementwise kernels:** ``RMSNorm``, ``Residual Add + RMSNorm``,
  ``QKV split + Q/K RMSNorm + RoPE``, and ``SwiGLU`` collapse ~2,000 tiny
  eager PyTorch ops into 5 Triton/FA2 launches per layer.
- **Native FlashAttention-2:** ``torch.ops.aten._flash_attention_forward`` with
  native GQA (32 Q heads, 8 KV heads) and ``is_causal=True``.
- **Right-padded Static CUDA Graphs:** Because attention is strictly causal,
  right-padding an ``L``-token query to the next bucket ``S`` in
  ``(16, 24, 32, 48, 64, 128, 256)`` is mathematically invariant for tokens
  ``0..L-1``. All buckets share one workspace buffer allocated at ``max_s``,
  and the graph outputs ``float32`` normalized vectors directly so D2H transfers
  only ``L x 320 x 4`` bytes with zero ``.tolist()`` overhead.
- **Long queries (``L > 256``):** Handled dynamically by the same fused Triton +
  FA2 kernels without truncation or graph recapture.
"""

from __future__ import annotations

import logging
import math
from typing import Any

import numpy as np

log = logging.getLogger("colpali_server")

DEFAULT_BUCKETS: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)


def _build_triton_kernels():
    import triton
    import triton.language as tl

    @triton.jit
    def _rmsnorm_kernel(
        X, W, Y, stride_x, N: tl.constexpr, EPS: tl.constexpr, BLOCK: tl.constexpr
    ):
        row = tl.program_id(0)
        cols = tl.arange(0, BLOCK)
        mask = cols < N
        x = tl.load(X + row * stride_x + cols, mask=mask, other=0.0).to(tl.float32)
        w = tl.load(W + cols, mask=mask, other=0.0).to(tl.float32)
        var = tl.sum(x * x, axis=0) / N
        rstd = tl.math.rsqrt(var + EPS)
        y = (x * rstd) * w
        tl.store(Y + row * stride_x + cols, y.to(Y.dtype.element_ty), mask=mask)

    @triton.jit
    def _add_rmsnorm_kernel(
        H, D, W, H_OUT, Y_OUT, stride, N: tl.constexpr, EPS: tl.constexpr, BLOCK: tl.constexpr
    ):
        row = tl.program_id(0)
        cols = tl.arange(0, BLOCK)
        mask = cols < N
        h = tl.load(H + row * stride + cols, mask=mask, other=0.0).to(tl.float32)
        d = tl.load(D + row * stride + cols, mask=mask, other=0.0).to(tl.float32)
        ho = (h + d).to(H_OUT.dtype.element_ty)
        tl.store(H_OUT + row * stride + cols, ho, mask=mask)
        x = ho.to(tl.float32)
        w = tl.load(W + cols, mask=mask, other=0.0).to(tl.float32)
        var = tl.sum(x * x, axis=0) / N
        rstd = tl.math.rsqrt(var + EPS)
        y = (x * rstd) * w
        tl.store(Y_OUT + row * stride + cols, y.to(Y_OUT.dtype.element_ty), mask=mask)

    @triton.jit
    def _qkv_split_qknorm_rope_kernel(
        QKV, QNW, KNW, COS, SIN, Q_OUT, K_OUT, V_OUT,
        HQ: tl.constexpr, HKV: tl.constexpr, D: tl.constexpr, HALF: tl.constexpr, EPS: tl.constexpr,
    ):
        t = tl.program_id(0)
        h = tl.program_id(1)
        tot_h = HQ + 2 * HKV
        row_base = t * (tot_h * D) + h * D

        if h >= HQ + HKV:
            vh = h - (HQ + HKV)
            cols = tl.arange(0, D)
            v = tl.load(QKV + row_base + cols)
            tl.store(V_OUT + (t * HKV + vh) * D + cols, v)
            return

        is_q = h < HQ
        d1 = tl.arange(0, HALF)
        d2 = d1 + HALF
        x1 = tl.load(QKV + row_base + d1).to(tl.float32)
        x2 = tl.load(QKV + row_base + d2).to(tl.float32)
        var = (tl.sum(x1 * x1, axis=0) + tl.sum(x2 * x2, axis=0)) / D
        rstd = tl.math.rsqrt(var + EPS)

        if is_q:
            w1 = tl.load(QNW + d1).to(tl.float32)
            w2 = tl.load(QNW + d2).to(tl.float32)
        else:
            w1 = tl.load(KNW + d1).to(tl.float32)
            w2 = tl.load(KNW + d2).to(tl.float32)

        dt = Q_OUT.dtype.element_ty
        n1 = ((x1 * rstd) * w1).to(dt).to(tl.float32)
        n2 = ((x2 * rstd) * w2).to(dt).to(tl.float32)

        c1 = tl.load(COS + t * D + d1).to(tl.float32)
        c2 = tl.load(COS + t * D + d2).to(tl.float32)
        s1 = tl.load(SIN + t * D + d1).to(tl.float32)
        s2 = tl.load(SIN + t * D + d2).to(tl.float32)

        o1 = n1 * c1 - n2 * s1
        o2 = n2 * c2 + n1 * s2

        if is_q:
            out_base = (t * HQ + h) * D
            tl.store(Q_OUT + out_base + d1, o1.to(dt))
            tl.store(Q_OUT + out_base + d2, o2.to(dt))
        else:
            kh = h - HQ
            out_base = (t * HKV + kh) * D
            tl.store(K_OUT + out_base + d1, o1.to(dt))
            tl.store(K_OUT + out_base + d2, o2.to(dt))

    @triton.jit
    def _swiglu_sep_kernel(G, U, OUT, stride, M: tl.constexpr, BLOCK: tl.constexpr):
        row = tl.program_id(0)
        pid_c = tl.program_id(1)
        cols = pid_c * BLOCK + tl.arange(0, BLOCK)
        mask = cols < M
        g = tl.load(G + row * stride + cols, mask=mask, other=0.0).to(tl.float32)
        u = tl.load(U + row * stride + cols, mask=mask, other=0.0).to(tl.float32)
        out = (g * tl.sigmoid(g)) * u
        tl.store(OUT + row * stride + cols, out.to(OUT.dtype.element_ty), mask=mask)

    return _rmsnorm_kernel, _add_rmsnorm_kernel, _qkv_split_qknorm_rope_kernel, _swiglu_sep_kernel


class QueryFastPath:
    """Fused Triton + FlashAttention-2 + Static CUDA Graph engine for ColQwen3 queries."""

    def __init__(
        self,
        model: Any,
        *,
        device: str,
        dtype: Any,
        pad_token_id: int = 151643,
        buckets: tuple[int, ...] = DEFAULT_BUCKETS,
        detach_source_weights: bool = False,
    ) -> None:
        import time

        import torch
        import triton

        self._triton = triton
        (
            self._rmsnorm_kernel,
            self._add_rmsnorm_kernel,
            self._qkv_qknorm_rope_kernel,
            self._swiglu_kernel,
        ) = _build_triton_kernels()

        t0 = time.perf_counter()
        lm = model.vlm.model.language_model
        cfg = lm.config
        self._device = torch.device(device)
        self._dtype = dtype
        self._pad_token_id = int(pad_token_id)
        self._buckets = tuple(sorted(buckets))
        self._max_bucket = self._buckets[-1]

        self._H = int(cfg.hidden_size)
        self._HQ = int(cfg.num_attention_heads)
        self._HKV = int(cfg.num_key_value_heads)
        self._D = int(cfg.head_dim)
        self._M = int(cfg.intermediate_size)
        self._eps = float(cfg.rms_norm_eps)
        self._scale = 1.0 / math.sqrt(self._D)
        self._block_h = triton.next_power_of_2(self._H)
        self._enabled = True

        def _move(t: Any) -> Any:
            return t.detach().to(device=self._device, dtype=dtype).contiguous()

        self._embed = _move(lm.embed_tokens.weight)
        self._norm_w = _move(lm.norm.weight)
        self._proj_w = _move(model.embedding_proj_layer.weight)
        self._proj_b = (
            _move(model.embedding_proj_layer.bias)
            if model.embedding_proj_layer.bias is not None
            else None
        )
        self._proj_dim = int(self._proj_w.shape[0])
        self._rotary = lm.rotary_emb.to(self._device)

        self._layers: list[tuple[Any, ...]] = []
        for layer in lm.layers:
            sa = layer.self_attn
            mlp = layer.mlp
            w_qkv = torch.cat(
                [sa.q_proj.weight.detach(), sa.k_proj.weight.detach(), sa.v_proj.weight.detach()],
                dim=0,
            ).to(device=self._device, dtype=dtype).contiguous()
            entry = (
                _move(layer.input_layernorm.weight),
                w_qkv,
                _move(sa.q_norm.weight),
                _move(sa.k_norm.weight),
                _move(sa.o_proj.weight),
                _move(layer.post_attention_layernorm.weight),
                _move(mlp.gate_proj.weight),
                _move(mlp.up_proj.weight),
                _move(mlp.down_proj.weight),
            )
            self._layers.append(entry)
            if detach_source_weights:
                sa.q_proj.weight = None
                sa.k_proj.weight = None
                sa.v_proj.weight = None

        # Precompute rotary cos/sin up to max_bucket
        cos_full, sin_full = self._compute_rotary(self._max_bucket)
        self._cos_full = cos_full
        self._sin_full = sin_full

        # Single shared scratch workspace allocated once at max_bucket (saves ~350 MB VRAM)
        ms = self._max_bucket
        dev = self._device
        self._ids_buf = torch.full((ms,), self._pad_token_id, dtype=torch.long, device=dev)
        self._h_buf = torch.empty((ms, self._H), dtype=dtype, device=dev)
        self._y_buf = torch.empty((ms, self._H), dtype=dtype, device=dev)
        self._qkv_buf = torch.empty((ms, (self._HQ + 2 * self._HKV) * self._D), dtype=dtype, device=dev)
        self._q_buf = torch.empty((ms, self._HQ, self._D), dtype=dtype, device=dev)
        self._k_buf = torch.empty((ms, self._HKV, self._D), dtype=dtype, device=dev)
        self._v_buf = torch.empty((ms, self._HKV, self._D), dtype=dtype, device=dev)
        self._o_buf = torch.empty((ms, self._H), dtype=dtype, device=dev)
        self._g_buf = torch.empty((ms, self._M), dtype=dtype, device=dev)
        self._u_buf = torch.empty((ms, self._M), dtype=dtype, device=dev)
        self._act_buf = torch.empty((ms, self._M), dtype=dtype, device=dev)
        self._down_buf = torch.empty((ms, self._H), dtype=dtype, device=dev)
        self._out_buf = torch.empty((ms, self._proj_dim), dtype=torch.float32, device=dev)
        self._cpu_ids_buf = torch.full((ms,), self._pad_token_id, dtype=torch.long, pin_memory=True)
        self._cpu_out_buf = torch.empty((ms, self._proj_dim), dtype=torch.float32, pin_memory=True)

        self._graph_pool = torch.cuda.graph_pool_handle()
        self._graphs: dict[int, tuple[Any, Any, Any, Any]] = {}
        self._capture_graphs()
        log.info(
            "query fast path ready: dtype=%s buckets=%s build=%.2fs vram=%.2fGB",
            dtype,
            self._buckets,
            time.perf_counter() - t0,
            torch.cuda.memory_allocated(self._device) / 1e9,
        )

    @property
    def enabled(self) -> bool:
        return self._enabled

    def disable(self, reason: str) -> None:
        if self._enabled:
            log.error("query fast path disabled: %s", reason)
        self._enabled = False

    def _compute_rotary(self, seq_len: int) -> tuple[Any, Any]:
        import torch

        pos = torch.arange(seq_len, device=self._device).view(1, 1, seq_len).expand(3, 1, seq_len)
        dummy = torch.empty((1, seq_len, self._H), device=self._device, dtype=self._dtype)
        cos, sin = self._rotary(dummy, pos)
        return cos[0].to(self._dtype).contiguous(), sin[0].to(self._dtype).contiguous()

    def _forward_into(
        self,
        ids: Any,
        cos: Any,
        sin: Any,
        cu_seqlens: Any,
        S: int,
        h: Any,
        y: Any,
        qkv: Any,
        q_out: Any,
        k_out: Any,
        v_out: Any,
        o_proj: Any,
        g_raw: Any,
        u_raw: Any,
        act: Any,
        down: Any,
        out_f32: Any,
    ) -> None:
        import torch
        import torch.nn.functional as F

        h.copy_(F.embedding(ids, self._embed))
        self._rmsnorm_kernel[(S,)](
            h, self._layers[0][0], y, h.stride(0), N=self._H, EPS=self._eps, BLOCK=self._block_h, num_warps=8
        )
        grid_qkv = (S, self._HQ + 2 * self._HKV)
        grid_glu = (S, self._triton.cdiv(self._M, 256))
        for idx, (in_w, w_qkv, qnw, knw, w_o, post_w, w_g, w_u, w_d) in enumerate(self._layers):
            if idx > 0:
                self._add_rmsnorm_kernel[(S,)](
                    h, down, in_w, h, y, h.stride(0), N=self._H, EPS=self._eps, BLOCK=self._block_h, num_warps=8
                )
            torch.mm(y, w_qkv.t(), out=qkv)
            self._qkv_qknorm_rope_kernel[grid_qkv](
                qkv, qnw, knw, cos, sin, q_out, k_out, v_out,
                HQ=self._HQ, HKV=self._HKV, D=self._D, HALF=self._D // 2, EPS=self._eps, num_warps=4,
            )
            fa = torch.ops.aten._flash_attention_forward(
                q_out, k_out, v_out, cu_seqlens, cu_seqlens, S, S,
                0.0, True, False, scale=self._scale,
            )[0]
            torch.mm(fa.view(S, self._HQ * self._D), w_o.t(), out=o_proj)
            self._add_rmsnorm_kernel[(S,)](
                h, o_proj, post_w, h, y, h.stride(0), N=self._H, EPS=self._eps, BLOCK=self._block_h, num_warps=8
            )
            torch.mm(y, w_g.t(), out=g_raw)
            torch.mm(y, w_u.t(), out=u_raw)
            self._swiglu_kernel[grid_glu](
                g_raw, u_raw, act, g_raw.stride(0), M=self._M, BLOCK=256, num_warps=4
            )
            torch.mm(act, w_d.t(), out=down)

        self._add_rmsnorm_kernel[(S,)](
            h, down, self._norm_w, h, y, h.stride(0), N=self._H, EPS=self._eps, BLOCK=self._block_h, num_warps=8
        )
        e = F.linear(y, self._proj_w, self._proj_b).float()
        denom = e.norm(dim=-1, keepdim=True).clamp_min(1e-12)
        out_f32.copy_(e / denom)

    def _capture_graphs(self) -> None:
        import torch

        with torch.cuda.device(self._device):
            for S in self._buckets:
                ids = self._ids_buf[:S]
                cos = self._cos_full[:S].contiguous()
                sin = self._sin_full[:S].contiguous()
                cu = torch.tensor([0, S], dtype=torch.int32, device=self._device)
                views = (
                    self._h_buf[:S],
                    self._y_buf[:S],
                    self._qkv_buf[:S],
                    self._q_buf[:S],
                    self._k_buf[:S],
                    self._v_buf[:S],
                    self._o_buf[:S],
                    self._g_buf[:S],
                    self._u_buf[:S],
                    self._act_buf[:S],
                    self._down_buf[:S],
                    self._out_buf[:S],
                )
                stream = torch.cuda.Stream(device=self._device)
                stream.wait_stream(torch.cuda.current_stream(self._device))
                with torch.cuda.stream(stream), torch.no_grad():
                    for _ in range(3):
                        self._forward_into(ids, cos, sin, cu, S, *views)
                torch.cuda.current_stream(self._device).wait_stream(stream)

                graph = torch.cuda.CUDAGraph()
                with torch.cuda.graph(graph, pool=self._graph_pool), torch.no_grad():
                    self._forward_into(ids, cos, sin, cu, S, *views)
                self._graphs[S] = (graph, cos, sin, cu)

    def _run_dynamic(self, ids_1d_cpu: Any) -> np.ndarray:
        """Dynamic fused Triton + FA2 path for unusually long queries (L > max_bucket)."""
        import torch

        S = int(ids_1d_cpu.shape[0])
        dev = self._device
        dt = self._dtype
        with torch.no_grad():
            ids = ids_1d_cpu.to(dev, non_blocking=True)
            cos, sin = self._compute_rotary(S)
            cu = torch.tensor([0, S], dtype=torch.int32, device=dev)
            out_f32 = torch.empty((S, self._proj_dim), dtype=torch.float32, device=dev)
            self._forward_into(
                ids, cos, sin, cu, S,
                torch.empty((S, self._H), dtype=dt, device=dev),
                torch.empty((S, self._H), dtype=dt, device=dev),
                torch.empty((S, (self._HQ + 2 * self._HKV) * self._D), dtype=dt, device=dev),
                torch.empty((S, self._HQ, self._D), dtype=dt, device=dev),
                torch.empty((S, self._HKV, self._D), dtype=dt, device=dev),
                torch.empty((S, self._HKV, self._D), dtype=dt, device=dev),
                torch.empty((S, self._H), dtype=dt, device=dev),
                torch.empty((S, self._M), dtype=dt, device=dev),
                torch.empty((S, self._M), dtype=dt, device=dev),
                torch.empty((S, self._M), dtype=dt, device=dev),
                torch.empty((S, self._H), dtype=dt, device=dev),
                out_f32,
            )
            return out_f32.to("cpu").numpy()

    def embed_ids(self, ids_1d_cpu: Any) -> np.ndarray:
        """Run query embedding for 1-D CPU token ids; returns ``(L, dim)`` float32 ndarray.

        Caller must hold the handle's GPU lock.
        """
        import torch

        L = int(ids_1d_cpu.shape[0])
        if L <= self._max_bucket:
            S = next(b for b in self._buckets if b >= L)
            graph = self._graphs[S][0]
            with torch.cuda.device(self._device):
                self._cpu_ids_buf[:L].copy_(ids_1d_cpu)
                self._ids_buf[:L].copy_(self._cpu_ids_buf[:L], non_blocking=True)
                if L < S:
                    self._ids_buf[L:S].fill_(self._pad_token_id)
                graph.replay()
                cpu_view = self._cpu_out_buf[:L]
                cpu_view.copy_(self._out_buf[:L], non_blocking=False)
            arr = cpu_view.numpy().copy()
        else:
            arr = self._run_dynamic(ids_1d_cpu)

        if not np.isfinite(arr).all():
            raise FloatingPointError(f"Non-finite query embedding produced (L={L}, dtype={self._dtype})")
        return arr
