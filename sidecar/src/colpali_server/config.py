"""Environment-driven configuration for the ColPali sidecar."""

from __future__ import annotations

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All sidecar config in one place.

    Loaded from process environment with the ``COLPALI_`` prefix. See the
    project README for the canonical list of variables.
    """

    model_config = SettingsConfigDict(
        env_prefix="COLPALI_",
        env_file=None,
        extra="ignore",
        case_sensitive=False,
    )

    # Model selection
    model: str = "vidore/colqwen2-v1.0"
    # Pin the checkpoint to one git revision on the Hub. Empty = whatever
    # "main" is today, which is NOT stable for trust_remote_code models: the
    # repo ships executable modeling code, so an upstream push changes what
    # this process runs with no change on our side. That is exactly how
    # tomoro-colqwen3 broke — see the README and .env.example for the
    # known-good hash. Pin it in any deployment you care about.
    model_revision: str = ""
    device: str = "auto"  # "cuda" | "cpu" | "mps" | "auto"
    dtype: str = "bfloat16"  # "float32" | "float16" | "bfloat16"

    # Inference parameters
    max_batch_size: int = 8
    pool_grid: int = 32  # the patch grid side used for row/col pooling
    # Dynamic-resolution cap for Qwen3-VL-class processors (tomoro handle).
    # Bounds visual tokens per page — without it a dense page can exceed
    # 12k tokens and OOM the batch. Ignored by grid-based (colpali-engine)
    # models, which cap resolution in their own presets.
    max_visual_tokens: int = 1280
    # Attention implementation for trust_remote_code models: "sdpa" works
    # everywhere; "flash_attention_2" is faster but needs flash-attn installed.
    attn_impl: str = "sdpa"
    # "varlen": zero-dependency packed varlen FlashAttention-2 (via PyTorch's built-in
    # aten._flash_attention_forward) + bit-exact non-FMA Triton vision QKV/RoPE for
    # tomoro models on CUDA. Eliminates mixed-batch fmha_cutlassF fallback and per-image
    # vision loops without installing flash-attn or gcc. "off": standard transformers path.
    fast_attn: Literal["off", "varlen"] = "off"
    # "text": run page batches through torch.compile'd text layers (tomoro handle on CUDA
    # only; needs a C compiler in the image). With COLPALI_FAST_ATTN=varlen, compiles the
    # packed 2D text decoder layers alongside bit-exact Triton vision RoPE (+40% GPU speed,
    # 1.000 mixed-index top-10 agreement). "all": also compiles vision blocks (for new
    # indexes; slightly higher vector drift). "off": eager code.
    compile: Literal["off", "text", "all"] = "off"
    # Optional persistent disk cache for torch.compile Inductor artifacts so replica
    # restarts skip recompilation (sets TORCHINDUCTOR_CACHE_DIR + FX_GRAPH_CACHE=1).
    compile_cache_dir: str = ""
    # "cudagraph": fused Triton + FlashAttention-2 + right-padded static CUDA Graphs for
    # /embed_query on tomoro models on CUDA (~2.1x faster on RTX A4500, 90% of GDDR6 BW).
    fast_query: Literal["off", "cudagraph"] = "off"
    # True on dedicated query-only hosts: skips moving the vision tower to GPU (~0.7 GB
    # VRAM saved) and disables /embed_pages.
    query_only: bool = False

    # HTTP server bind
    host: str = "0.0.0.0"
    port: int = 8090

    # Operational
    enable_pooled: bool = True
    enable_original: bool = True

    # Query embedding concurrency (limits v3 E1, 2026-12-17). /embed_query runs the blocking
    # inference in a thread pool of this size, off the event loop, so /healthz stays responsive
    # and N queries embed at once. 1 = one at a time (the old behaviour, still off the loop).
    # Measure before a raise: N CPU inferences share the cores.
    query_concurrency: int = 1
    # Page embedding concurrency (throughput plan step 2). /embed_pages runs in a bounded
    # thread pool of this size off the event loop so /healthz stays responsive. With >= 2 on
    # CUDA, the next batch's PNG decode and image preprocessing overlap with the active GPU
    # forward pass (which is serialized per handle under a GPU lock).
    page_concurrency: int = 1
    # torch intra-op threads for the whole process (torch.set_num_threads at model load).
    # 0 = the torch default (all cores). With query_concurrency N, keep N x torch_threads
    # within the CPUs the sidecar may use.
    torch_threads: int = 0


_settings: Settings | None = None


def settings() -> Settings:
    """Return the process-wide settings singleton.

    Built lazily on first call so import of this module remains cheap and
    pytest fixtures can override env vars before settings materialize.
    """
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings_for_testing() -> None:
    """Drop the cached settings singleton (test-only helper)."""
    global _settings
    _settings = None
