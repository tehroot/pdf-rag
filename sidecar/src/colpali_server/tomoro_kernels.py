"""Zero-dependency CUDA fast-attention kernels for Qwen3-VL (Tomoro ColQwen3).

Two complementary optimizations built purely on PyTorch's bundled FlashAttention-2
ATen op (``torch.ops.aten._flash_attention_forward``) and Triton (bundled with
PyTorch), requiring no external ``flash-attn`` wheel:

1. **Vision varlen FlashAttention-2 + bit-exact Triton QKV-split/RoPE:**
   In ``transformers`` 4.57, ``Qwen3VLVisionAttention`` under ``sdpa`` calls
   ``lengths.tolist()`` (a GPU->CPU sync) and loops over each image individually
   across all 24 layers (24 syncs + 288 attention launches per 12-page batch).
   Packing via ``aten._flash_attention_forward`` reduces this to 1 ``max_seqlen``
   sync and 24 fused varlen launches. Pairing it with a fused Triton QKV+RoPE
   kernel using explicit IEEE non-FMA ``mul.rn.f32`` + ``add.rn.f32`` eliminates
   ~120 ms/batch of eager tensor copies while remaining bit-identical
   (``max_diff = 0.0``) across all 24 vision layers.

2. **Text unpadded packed varlen causal FlashAttention-2:**
   ``ColQwen3Processor`` left-pads batches. On mixed-size batches (~77 % of real
   DTIC batches), the non-trivial 4D causal+padding mask forces PyTorch SDPA off
   FlashAttention onto ``fmha_cutlassF`` (~3.6x slower, +114 ms/batch). Packing
   valid tokens into 2D ``(T, H)`` and running native-GQA causal varlen
   ``aten._flash_attention_forward`` restores FlashAttention-2 on 100 % of
   batches, drops pad-token compute, removes ``repeat_kv`` copies, and gives
   ``torch.compile`` a single uniform 2D graph across all batch sizes.

Both patches are gated behind a thread-local context manager (``pages()``) so
``/embed_query`` stays on the untouched eager path, and ``disable()`` reverts
the entire process to eager on any runtime fault.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

log = logging.getLogger("colpali_server")


def _is_power_of_two(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def _build_triton_vision_rope() -> Callable[..., Any] | None:
    """Lazily compile the bit-exact non-FMA Triton QKV-split + RoPE launcher."""
    try:
        import torch
        import triton
        import triton.language as tl
    except Exception:
        return None

    @triton.jit
    def _vision_qkv_rope_kernel(
        qkv_ptr,
        cos_ptr,
        sin_ptr,
        q_out,
        k_out,
        v_out,
        T,
        H: tl.constexpr,
        D: tl.constexpr,
        HALF: tl.constexpr,
        BLOCK_T: tl.constexpr,
    ):
        pid = tl.program_id(0)
        t_offs = pid * BLOCK_T + tl.arange(0, BLOCK_T)
        t_mask = t_offs < T
        h_offs = tl.arange(0, H)
        d_offs = tl.arange(0, HALF)
        out_dtype = qkv_ptr.dtype.element_ty

        c1 = tl.load(
            cos_ptr + t_offs[:, None, None] * D + d_offs[None, None, :],
            mask=t_mask[:, None, None],
            other=0.0,
        ).to(tl.float32)
        c2 = tl.load(
            cos_ptr + t_offs[:, None, None] * D + (d_offs + HALF)[None, None, :],
            mask=t_mask[:, None, None],
            other=0.0,
        ).to(tl.float32)
        s1 = tl.load(
            sin_ptr + t_offs[:, None, None] * D + d_offs[None, None, :],
            mask=t_mask[:, None, None],
            other=0.0,
        ).to(tl.float32)
        s2 = tl.load(
            sin_ptr + t_offs[:, None, None] * D + (d_offs + HALF)[None, None, :],
            mask=t_mask[:, None, None],
            other=0.0,
        ).to(tl.float32)

        stride_t = 3 * H * D
        stride_hd = H * D
        out_base = t_offs[:, None, None] * stride_hd + h_offs[None, :, None] * D

        # Explicit IEEE non-FMA mul.rn.f32 + add.rn.f32 matches PyTorch eager RoPE bit-for-bit,
        # avoiding 1-ULP FMA rounding differences that amplify across 24 vision + 36 text layers.
        q_base = t_offs[:, None, None] * stride_t + h_offs[None, :, None] * D
        q1 = tl.load(qkv_ptr + q_base + d_offs[None, None, :], mask=t_mask[:, None, None], other=0.0).to(tl.float32)
        q2 = tl.load(qkv_ptr + q_base + (d_offs + HALF)[None, None, :], mask=t_mask[:, None, None], other=0.0).to(tl.float32)
        mq1c1 = tl.inline_asm_elementwise("mul.rn.f32 $0, $1, $2;", "=f,f,f", [q1, c1], dtype=tl.float32, is_pure=True, pack=1)
        mq2s1 = tl.inline_asm_elementwise("mul.rn.f32 $0, $1, $2;", "=f,f,f", [-q2, s1], dtype=tl.float32, is_pure=True, pack=1)
        oq1 = tl.inline_asm_elementwise("add.rn.f32 $0, $1, $2;", "=f,f,f", [mq1c1, mq2s1], dtype=tl.float32, is_pure=True, pack=1)
        mq2c2 = tl.inline_asm_elementwise("mul.rn.f32 $0, $1, $2;", "=f,f,f", [q2, c2], dtype=tl.float32, is_pure=True, pack=1)
        mq1s2 = tl.inline_asm_elementwise("mul.rn.f32 $0, $1, $2;", "=f,f,f", [q1, s2], dtype=tl.float32, is_pure=True, pack=1)
        oq2 = tl.inline_asm_elementwise("add.rn.f32 $0, $1, $2;", "=f,f,f", [mq2c2, mq1s2], dtype=tl.float32, is_pure=True, pack=1)
        tl.store(q_out + out_base + d_offs[None, None, :], oq1.to(out_dtype), mask=t_mask[:, None, None])
        tl.store(q_out + out_base + (d_offs + HALF)[None, None, :], oq2.to(out_dtype), mask=t_mask[:, None, None])

        k_base = q_base + stride_hd
        k1 = tl.load(qkv_ptr + k_base + d_offs[None, None, :], mask=t_mask[:, None, None], other=0.0).to(tl.float32)
        k2 = tl.load(qkv_ptr + k_base + (d_offs + HALF)[None, None, :], mask=t_mask[:, None, None], other=0.0).to(tl.float32)
        mk1c1 = tl.inline_asm_elementwise("mul.rn.f32 $0, $1, $2;", "=f,f,f", [k1, c1], dtype=tl.float32, is_pure=True, pack=1)
        mk2s1 = tl.inline_asm_elementwise("mul.rn.f32 $0, $1, $2;", "=f,f,f", [-k2, s1], dtype=tl.float32, is_pure=True, pack=1)
        ok1 = tl.inline_asm_elementwise("add.rn.f32 $0, $1, $2;", "=f,f,f", [mk1c1, mk2s1], dtype=tl.float32, is_pure=True, pack=1)
        mk2c2 = tl.inline_asm_elementwise("mul.rn.f32 $0, $1, $2;", "=f,f,f", [k2, c2], dtype=tl.float32, is_pure=True, pack=1)
        mk1s2 = tl.inline_asm_elementwise("mul.rn.f32 $0, $1, $2;", "=f,f,f", [k1, s2], dtype=tl.float32, is_pure=True, pack=1)
        ok2 = tl.inline_asm_elementwise("add.rn.f32 $0, $1, $2;", "=f,f,f", [mk2c2, mk1s2], dtype=tl.float32, is_pure=True, pack=1)
        tl.store(k_out + out_base + d_offs[None, None, :], ok1.to(out_dtype), mask=t_mask[:, None, None])
        tl.store(k_out + out_base + (d_offs + HALF)[None, None, :], ok2.to(out_dtype), mask=t_mask[:, None, None])

        v_base = k_base + stride_hd
        v1 = tl.load(qkv_ptr + v_base + d_offs[None, None, :], mask=t_mask[:, None, None], other=0.0)
        v2 = tl.load(qkv_ptr + v_base + (d_offs + HALF)[None, None, :], mask=t_mask[:, None, None], other=0.0)
        tl.store(v_out + out_base + d_offs[None, None, :], v1, mask=t_mask[:, None, None])
        tl.store(v_out + out_base + (d_offs + HALF)[None, None, :], v2, mask=t_mask[:, None, None])

    def launch(
        qkv: Any, cos: Any, sin: Any, num_heads: int, head_dim: int
    ) -> tuple[Any, Any, Any]:
        if not qkv.is_contiguous():
            qkv = qkv.contiguous()
        T = qkv.shape[0]
        q = torch.empty((T, num_heads, head_dim), dtype=qkv.dtype, device=qkv.device)
        k = torch.empty((T, num_heads, head_dim), dtype=qkv.dtype, device=qkv.device)
        v = torch.empty((T, num_heads, head_dim), dtype=qkv.dtype, device=qkv.device)
        block_t = 8
        grid = (triton.cdiv(T, block_t),)
        _vision_qkv_rope_kernel[grid](
            qkv, cos, sin, q, k, v,
            T, H=num_heads, D=head_dim, HALF=head_dim // 2, BLOCK_T=block_t,
            num_warps=4,
        )
        return q, k, v

    return launch


_TRITON_VISION_ROPE: Callable[..., Any] | None | bool = False


def _get_triton_vision_rope() -> Callable[..., Any] | None:
    global _TRITON_VISION_ROPE
    if _TRITON_VISION_ROPE is False:
        _TRITON_VISION_ROPE = _build_triton_vision_rope()
    return _TRITON_VISION_ROPE  # type: ignore[return-value]


def _rotate_half(x: Any) -> Any:
    import torch

    x1 = x[..., : x.shape[-1] // 2]
    x2 = x[..., x.shape[-1] // 2 :]
    return torch.cat((-x2, x1), dim=-1)


def _apply_rope_packed(q: Any, k: Any, cos: Any, sin: Any) -> tuple[Any, Any]:
    # q: (T, Hq, D), k: (T, Hkv, D), cos/sin: (T, 1, D)
    return (q * cos) + (_rotate_half(q) * sin), (k * cos) + (_rotate_half(k) * sin)


def _eager_vision_rope(qkv: Any, cos: Any, sin: Any, num_heads: int, head_dim: int) -> tuple[Any, Any, Any]:
    from transformers.models.qwen3_vl.modeling_qwen3_vl import apply_rotary_pos_emb_vision

    seq_len = qkv.shape[0]
    q, k, v = qkv.reshape(seq_len, 3, num_heads, head_dim).permute(1, 0, 2, 3).unbind(0)
    q, k = apply_rotary_pos_emb_vision(q, k, cos, sin)
    return q.contiguous(), k.contiguous(), v.contiguous()


class VarlenFastPath:
    """Thread-local fast-attention + optional layer-compile controller for Qwen3-VL.

    Active only inside :meth:`pages` while :attr:`enabled` is True. Calling
    :meth:`disable` permanently restores eager behavior for the process lifetime.
    """

    def __init__(
        self,
        model: Any,
        *,
        compile_text_fn: Callable[[Any], Any] | None = None,
        compile_vision_fn: Callable[[Any], Any] | None = None,
        use_triton_vision_rope: bool = True,
    ) -> None:
        self._local = threading.local()
        self._enabled = True
        self._compile_enabled = compile_text_fn is not None or compile_vision_fn is not None
        self._has_text_compile = compile_text_fn is not None
        self._has_vision_compile = compile_vision_fn is not None
        self._use_triton_rope = use_triton_vision_rope
        self._patch_vision(model.vlm.model.visual, compile_vision_fn=compile_vision_fn)
        self._patch_text(model.vlm.model.language_model, compile_text_fn=compile_text_fn)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def compile_enabled(self) -> bool:
        return self._enabled and self._compile_enabled

    def disable(self, reason: str) -> None:
        if self._enabled:
            log.error("fast varlen attention / compile disabled, eager code continues: %s", reason)
        self._enabled = False

    def _active(self) -> bool:
        return self._enabled and getattr(self._local, "on", False)

    @contextmanager
    def pages(self) -> Iterator[None]:
        self._local.on = True
        try:
            yield
        finally:
            self._local.on = False

    # ---- Vision tower patch -------------------------------------------------

    def _patch_vision(self, vis: Any, *, compile_vision_fn: Callable[[Any], Any] | None) -> None:
        import torch
        import torch.nn.functional as F

        orig_vis_fwd = vis.forward
        triton_rope = _get_triton_vision_rope() if self._use_triton_rope else None

        for blk in vis.blocks:
            attn = blk.attn
            orig_attn_fwd = attn.forward
            can_triton = (
                triton_rope is not None
                and compile_vision_fn is None  # compiled vision blocks fuse RoPE themselves
                and _is_power_of_two(attn.num_heads)
                and _is_power_of_two(attn.head_dim)
            )
            rope_fn = triton_rope if can_triton else _eager_vision_rope

            def _make_attn_fwd(a: Any, orig: Any, rfn: Callable[..., Any]) -> Callable[..., Any]:
                def fwd(
                    hidden_states: Any,
                    cu_seqlens: Any,
                    rotary_pos_emb: Any = None,
                    position_embeddings: Any = None,
                    max_seqlen: int | None = None,
                    **kwargs: Any,
                ) -> Any:
                    if not self._active() or max_seqlen is None:
                        return orig(
                            hidden_states,
                            cu_seqlens,
                            rotary_pos_emb=rotary_pos_emb,
                            position_embeddings=position_embeddings,
                            **kwargs,
                        )
                    seq_length = hidden_states.shape[0]
                    qkv_out = a.qkv(hidden_states)
                    cos, sin = position_embeddings
                    q, k, v = rfn(qkv_out, cos, sin, a.num_heads, a.head_dim)
                    out = torch.ops.aten._flash_attention_forward(
                        q, k, v, cu_seqlens, cu_seqlens, max_seqlen, max_seqlen,
                        0.0, False, False, scale=a.scaling,
                    )[0]
                    return a.proj(out.reshape(seq_length, -1))

                return fwd

            attn.forward = _make_attn_fwd(attn, orig_attn_fwd, rope_fn)

            if compile_vision_fn is not None:
                orig_blk_fwd = blk.forward
                comp_blk_fwd = compile_vision_fn(orig_blk_fwd)

                def _make_blk_fwd(eager: Any, comp: Any) -> Callable[..., Any]:
                    def fwd(*args: Any, **kwargs: Any) -> Any:
                        return (comp if self._active() else eager)(*args, **kwargs)

                    return fwd

                blk.forward = _make_blk_fwd(orig_blk_fwd, comp_blk_fwd)

        def vis_fwd(hidden_states: Any, grid_thw: Any, **kwargs: Any) -> Any:
            if not self._active():
                return orig_vis_fwd(hidden_states, grid_thw, **kwargs)
            hidden_states = vis.patch_embed(hidden_states)
            hidden_states = hidden_states + vis.fast_pos_embed_interpolate(grid_thw)
            rotary_pos_emb = vis.rot_pos_emb(grid_thw)
            seq_len, _ = hidden_states.size()
            hidden_states = hidden_states.reshape(seq_len, -1)
            rotary_pos_emb = rotary_pos_emb.reshape(seq_len, -1)
            emb = torch.cat((rotary_pos_emb, rotary_pos_emb), dim=-1)
            position_embeddings = (emb.cos().contiguous(), emb.sin().contiguous())
            cu_seqlens = torch.repeat_interleave(
                grid_thw[:, 1] * grid_thw[:, 2], grid_thw[:, 0]
            ).cumsum(dim=0, dtype=torch.int32)
            cu_seqlens = F.pad(cu_seqlens, (1, 0), value=0)
            max_seqlen = int((cu_seqlens[1:] - cu_seqlens[:-1]).max().item())

            deepstack_feature_lists = []
            for layer_num, blk in enumerate(vis.blocks):
                hidden_states = blk(
                    hidden_states,
                    cu_seqlens=cu_seqlens,
                    position_embeddings=position_embeddings,
                    max_seqlen=max_seqlen,
                    **kwargs,
                )
                if layer_num in vis.deepstack_visual_indexes:
                    ds_idx = vis.deepstack_visual_indexes.index(layer_num)
                    deepstack_feature_lists.append(vis.deepstack_merger_list[ds_idx](hidden_states))
            return vis.merger(hidden_states), deepstack_feature_lists

        vis.forward = vis_fwd

    # ---- Text decoder patch -------------------------------------------------

    def _patch_text(self, lm: Any, *, compile_text_fn: Callable[[Any], Any] | None) -> None:
        import torch
        import torch.nn.functional as F
        from transformers.modeling_outputs import BaseModelOutputWithPast

        orig_lm_fwd = lm.forward

        def _make_packed_layer(layer: Any) -> Callable[..., Any]:
            attn = layer.self_attn

            def run_layer(
                hidden_states: Any, cos: Any, sin: Any, cu_seqlens: Any, max_seqlen: int
            ) -> Any:
                residual = hidden_states
                h = layer.input_layernorm(hidden_states)
                T = h.shape[0]
                q = attn.q_norm(attn.q_proj(h).view(T, -1, attn.head_dim))
                k = attn.k_norm(attn.k_proj(h).view(T, -1, attn.head_dim))
                v = attn.v_proj(h).view(T, -1, attn.head_dim)
                q, k = _apply_rope_packed(q, k, cos, sin)
                attn_out = torch.ops.aten._flash_attention_forward(
                    q, k, v, cu_seqlens, cu_seqlens, max_seqlen, max_seqlen,
                    0.0, True, False, scale=attn.scaling,
                )[0]
                hidden_states = residual + attn.o_proj(attn_out.reshape(T, -1))

                residual = hidden_states
                h = layer.post_attention_layernorm(hidden_states)
                return residual + layer.mlp(h)

            return compile_text_fn(run_layer) if compile_text_fn is not None else run_layer

        packed_layers = [_make_packed_layer(layer) for layer in lm.layers]
        packed_norm = compile_text_fn(lm.norm.forward) if compile_text_fn is not None else lm.norm.forward

        def lm_fwd(
            input_ids: Any = None,
            attention_mask: Any = None,
            position_ids: Any = None,
            past_key_values: Any = None,
            inputs_embeds: Any = None,
            use_cache: Any = None,
            cache_position: Any = None,
            visual_pos_masks: Any = None,
            deepstack_visual_embeds: Any = None,
            **kwargs: Any,
        ) -> Any:
            if (
                not self._active()
                or inputs_embeds is None
                or past_key_values is not None
                or position_ids is None
            ):
                return orig_lm_fwd(
                    input_ids=input_ids,
                    attention_mask=attention_mask,
                    position_ids=position_ids,
                    past_key_values=past_key_values,
                    inputs_embeds=inputs_embeds,
                    use_cache=use_cache,
                    cache_position=cache_position,
                    visual_pos_masks=visual_pos_masks,
                    deepstack_visual_embeds=deepstack_visual_embeds,
                    **kwargs,
                )

            B, S, H = inputs_embeds.shape
            if position_ids.ndim == 3 and position_ids.shape[0] == 4:
                position_ids = position_ids[1:]
            cos, sin = lm.rotary_emb(inputs_embeds, position_ids)

            if attention_mask is not None:
                mask_bool = attention_mask.bool()
                seqlens = attention_mask.sum(dim=1, dtype=torch.int32)
                all_valid = bool(seqlens.min().item() == S)
            else:
                mask_bool = None
                all_valid = True
                seqlens = torch.full((B,), S, dtype=torch.int32, device=inputs_embeds.device)

            cu_seqlens = F.pad(seqlens.cumsum(0, dtype=torch.int32), (1, 0), value=0)
            max_seqlen = int(seqlens.max().item())

            if all_valid:
                h_packed = inputs_embeds.reshape(B * S, H)
                cos_p = cos.reshape(B * S, 1, -1)
                sin_p = sin.reshape(B * S, 1, -1)
                vis_p = visual_pos_masks.reshape(B * S) if visual_pos_masks is not None else None
            else:
                h_packed = inputs_embeds[mask_bool]
                cos_p = cos[mask_bool].unsqueeze(1)
                sin_p = sin[mask_bool].unsqueeze(1)
                vis_p = visual_pos_masks[mask_bool] if visual_pos_masks is not None else None

            n_ds = len(deepstack_visual_embeds) if deepstack_visual_embeds is not None else 0
            for idx, run_layer in enumerate(packed_layers):
                h_packed = run_layer(h_packed, cos_p, sin_p, cu_seqlens, max_seqlen)
                if idx < n_ds and vis_p is not None:
                    h_packed = h_packed.clone()
                    h_packed[vis_p] = h_packed[vis_p] + deepstack_visual_embeds[idx].to(h_packed.dtype)

            h_packed = packed_norm(h_packed)

            if all_valid:
                out = h_packed.reshape(B, S, H)
            else:
                out = inputs_embeds.new_zeros((B, S, H))
                out[mask_bool] = h_packed
            return BaseModelOutputWithPast(last_hidden_state=out, past_key_values=None)

        lm.forward = lm_fwd
