"""Model handle for TomoroAI ColQwen3 embedding models.

Tomoro's colqwen3 checkpoints (e.g. ``TomoroAI/tomoro-colqwen3-embed-4b``) are
ColBERT-style late-interaction retrievers on a Qwen3-VL backbone with a custom
320-dim projection head. They are NOT loadable through colpali-engine — they
ship their own remote code (``modeling_colqwen3.py``) and must go through
``AutoModel``/``AutoProcessor`` with ``trust_remote_code=True``. Forcing them
through ``ColQwen2`` (what the substring registry used to do) executes
Qwen2-VL modeling against Qwen3-VL weights and dies inside the placeholder
mask ("Image features and image tokens do not match").

API differences from colpali-engine handled here:
- the processor takes ``max_num_visual_tokens`` (dynamic-resolution cap;
  without it a dense page can exceed 12k visual tokens and OOM the batch);
- the forward returns an object with an ``.embeddings`` attribute rather
  than a raw tensor;
- text goes through ``process_texts`` (colpali-engine: ``process_queries``).

Pooling: Qwen3-VL pages are not a square 32x32 grid, so this handle reports
``pooling_mode = "sequence"`` and the inference layer bucket-pools the token
sequence instead of grid-pooling (see ``pooling.bucket_pool``).
"""

from __future__ import annotations

import logging
import os
import threading

from typing import TYPE_CHECKING, Any

from .config import Settings
from .page_compile import PageCompile
from .query_fast_path import QueryFastPath
from .tomoro_kernels import VarlenFastPath

log = logging.getLogger("colpali_server")

# One lock per process: the query path of the handle shares one tokenizer.
_TOKENIZER_LOCK = threading.Lock()

if TYPE_CHECKING:
    from PIL.Image import Image


class TomoroColQwen3Handle:
    """``ModelHandle`` implementation for tomoro-colqwen3-embed-* models."""

    #: Tells the inference layer to bucket-pool the token sequence rather
    #: than assume a square patch grid.
    pooling_mode = "sequence"

    def __init__(self, cfg: Settings):
        import torch

        self._cfg = cfg
        self._device = _select_device(cfg.device)
        self._dtype = _select_dtype(cfg.dtype, self._device)
        self._query_only = bool(cfg.query_only)

        from transformers import AutoModel, AutoProcessor  # lazy: needs ml extras

        # revision=None means "main". Passing it explicitly keeps the
        # processor and the model on the SAME revision — a mismatch between
        # them is worse than either being stale.
        revision = cfg.model_revision or None
        self._processor = AutoProcessor.from_pretrained(
            cfg.model,
            revision=revision,
            trust_remote_code=True,
            max_num_visual_tokens=cfg.max_visual_tokens,
        )
        load_on_cpu_first = self._query_only and self._device.startswith("cuda")
        self._model = AutoModel.from_pretrained(
            cfg.model,
            revision=revision,
            dtype=self._dtype,
            attn_implementation=cfg.attn_impl,
            trust_remote_code=True,
            device_map="cpu" if load_on_cpu_first else self._device,
        ).eval()
        # Retrieval never generates text; disabling the KV cache is bit-identical and
        # avoids allocating ~0.9-3.3 GB of transient cache tensors per batch.
        lm = getattr(getattr(getattr(self._model, "vlm", None), "model", None), "language_model", None)
        if lm is not None and hasattr(lm, "config"):
            lm.config.use_cache = False
        self._vector_dim = _detect_dim(self._model)
        # Serializes GPU forward calls across threads (page_concurrency > 1 and
        # concurrent /embed_pages + /embed_query on a shared GPU handle).
        self._gpu_lock = threading.Lock()
        self._fast_attn: VarlenFastPath | None = None
        self._fast_query: QueryFastPath | None = None
        self._compile: PageCompile | None = None
        self._active_compile_kind: str = "off"

        if self._query_only and self._device.startswith("cuda"):
            import gc

            # Strip unused vision tower before touching CUDA VRAM (~0.7 GB saved).
            if getattr(getattr(self._model, "vlm", None), "model", None) is not None:
                self._model.vlm.model.visual = None
            gc.collect()
            if cfg.fast_query == "cudagraph":
                self._enable_fast_query(detach_source_weights=True)
                if self._fast_query is not None and self._fast_query.enabled:
                    # QueryFastPath owns the GPU weights directly; free CPU copy to save RAM.
                    self._model = None
                    gc.collect()
                else:
                    self._model = self._model.to(self._device)
            else:
                self._model = self._model.to(self._device)
        else:
            if cfg.fast_attn == "varlen":
                self._enable_varlen_fast_attn()
            elif cfg.compile != "off":
                self._compile_text_layers()
            if cfg.fast_query == "cudagraph":
                self._enable_fast_query(detach_source_weights=False)

    @property
    def model_name(self) -> str:
        return self._cfg.model

    @property
    def vector_dim(self) -> int:
        return self._vector_dim

    @property
    def device(self) -> str:
        return self._device

    @property
    def compile_mode(self) -> str:
        """What page batches use now: "text", "all", or "off" (not set, or fell back)."""
        if self._fast_attn is not None and self._fast_attn.compile_enabled:
            return self._active_compile_kind
        if self._compile is not None and self._compile.enabled:
            return self._active_compile_kind
        return "off"

    @property
    def fast_attn_mode(self) -> str:
        """Active fast-attention path for page batches: "varlen" or "off"."""
        if self._fast_attn is not None and self._fast_attn.enabled:
            return "varlen"
        return "off"

    @property
    def fast_query_mode(self) -> str:
        """Active fast query path: "cudagraph" or "off"."""
        if self._fast_query is not None and self._fast_query.enabled:
            return "cudagraph"
        return "off"

    @property
    def query_only(self) -> bool:
        return self._query_only

    def _enable_fast_query(self, *, detach_source_weights: bool) -> None:
        import torch

        if not self._device.startswith("cuda"):
            log.warning("COLPALI_FAST_QUERY=cudagraph needs CUDA; device is %s, eager code continues", self._device)
            return
        if self._dtype not in (torch.bfloat16, torch.float16):
            log.warning("COLPALI_FAST_QUERY=cudagraph needs fp16/bf16; dtype is %s, eager code continues", self._dtype)
            return
        if not hasattr(torch.ops.aten, "_flash_attention_forward"):
            log.warning("PyTorch lacks aten._flash_attention_forward; eager code continues")
            return
        tok = getattr(self._processor, "tokenizer", None)
        pad_id = getattr(tok, "pad_token_id", None)
        if pad_id is None:
            pad_id = 151643
        try:
            self._fast_query = QueryFastPath(
                self._model,
                device=self._device,
                dtype=self._dtype,
                pad_token_id=pad_id,
                detach_source_weights=detach_source_weights,
            )
        except Exception as e:
            log.error("query fast path init failed, falling back to eager: %s", e)
            self._fast_query = None

    def _configure_inductor_cache(self) -> None:
        if self._cfg.compile_cache_dir:
            os.environ["TORCHINDUCTOR_FX_GRAPH_CACHE"] = "1"
            os.environ["TORCHINDUCTOR_CACHE_DIR"] = self._cfg.compile_cache_dir

    def _enable_varlen_fast_attn(self) -> None:
        import torch

        if not self._device.startswith("cuda"):
            log.warning("COLPALI_FAST_ATTN=varlen needs CUDA; device is %s, eager code continues", self._device)
            return
        if self._dtype not in (torch.bfloat16, torch.float16):
            log.warning("COLPALI_FAST_ATTN=varlen needs bf16/fp16; dtype is %s, eager code continues", self._dtype)
            return
        if not hasattr(torch.ops.aten, "_flash_attention_forward"):
            log.warning("PyTorch lacks aten._flash_attention_forward; eager code continues")
            return

        compile_text_fn = None
        compile_vision_fn = None
        if self._cfg.compile in ("text", "all"):
            self._configure_inductor_cache()
            torch._dynamo.config.cache_size_limit = max(16, torch._dynamo.config.cache_size_limit)
            compile_text_fn = lambda f: torch.compile(f, dynamic=True)
            if self._cfg.compile == "all":
                compile_vision_fn = lambda f: torch.compile(f, dynamic=True)
            self._active_compile_kind = self._cfg.compile

        self._fast_attn = VarlenFastPath(
            self._model,
            compile_text_fn=compile_text_fn,
            compile_vision_fn=compile_vision_fn,
        )
        self._warm_up(full=compile_text_fn is not None)

    def _compile_text_layers(self) -> None:
        import torch

        if not self._device.startswith("cuda"):
            log.warning("COLPALI_COMPILE=%s needs CUDA; device is %s, eager code continues", self._cfg.compile, self._device)
            return
        if self._cfg.compile == "all":
            log.warning("COLPALI_COMPILE=all without COLPALI_FAST_ATTN=varlen compiles text layers only")
        self._configure_inductor_cache()
        torch._dynamo.config.cache_size_limit = max(16, torch._dynamo.config.cache_size_limit)
        text = self._model.vlm.model.language_model
        # Nothing here generates text. The cache only copies keys and values per layer.
        text.config.use_cache = False
        # dynamic=True: one set of kernels for all page sizes. Without it each new size
        # compiles again, and torch stops compiling after a few sizes.
        self._compile = PageCompile(text.layers, lambda f: torch.compile(f, dynamic=True))
        self._active_compile_kind = "text"
        self._warm_up(full=True)

    def _warm_up(self, *, full: bool = True) -> None:
        """Compile before the sidecar reports ready: one page, equal sizes, mixed sizes."""
        import time

        from PIL import Image

        tall, wide, square = ((1275, 1650), (1650, 1275), (1275, 1275))
        n = max(2, self._cfg.max_batch_size)
        shapes = (
            ([tall], [tall] * n, [tall, wide], [tall, square] * (n // 2), [tall, square])
            if full
            else ([tall, wide],)
        )
        t0 = time.monotonic()
        for sizes in shapes:
            self._page_embeddings([Image.new("RGB", s, "white") for s in sizes])
        log.info(
            "page path ready: fast_attn=%s compile=%s warm-up=%.1f s",
            self.fast_attn_mode,
            self.compile_mode,
            time.monotonic() - t0,
        )

    def _page_embeddings(self, images: list["Image"]) -> Any:
        """Forward of one page batch; compiled when the setting is on."""
        import torch

        # Guard tokenizer access inside process_images when page_concurrency > 1 or
        # /embed_query runs concurrently, while leaving PIL decode and GPU forward unlocked.
        with _TOKENIZER_LOCK:
            batch_cpu = self._processor.process_images(images=images)
        with self._gpu_lock:
            batch = batch_cpu.to(self._device)
            with torch.no_grad():
                fast = self._fast_attn if (self._fast_attn is not None and self._fast_attn.enabled) else self._compile
                if fast is not None and fast.enabled:
                    try:
                        with fast.pages():
                            return _embeddings_of(self._model(**batch)).detach().to("cpu").float()
                    except torch.OutOfMemoryError:
                        raise  # not a kernel/compiler fault; the client retries
                    except Exception as e:  # a kernel/compiler fault must not stop the ingest
                        fast.disable(f"{type(e).__name__}: {str(e)[:300]}")
                return _embeddings_of(self._model(**batch)).detach().to("cpu").float()

    def embed_images(self, images: list["Image"]) -> list[list[list[float]]]:
        if not images:
            return []
        return self._page_embeddings(images).tolist()

    def embed_images_array(self, images: list["Image"]):
        """``(batch, tokens, dim)`` float32 numpy array; ONE device-to-host
        copy, no ``tolist()``. Same values as ``embed_images``."""
        import numpy as np

        if not images:
            return np.zeros((0, 0, 0), dtype=np.float32)
        return self._page_embeddings(images).numpy()

    def embed_query_array(self, query: str) -> Any:
        """``(tokens, dim)`` float32 numpy array for a single query (zero ``tolist()``)."""
        import torch

        # The tokenizer is not safe for parallel use (fast tokenizers: "Already borrowed").
        with _TOKENIZER_LOCK:
            batch = self._processor.process_texts(texts=[query])
        if self._device.startswith("cuda") or self._device == "mps":
            with self._gpu_lock:
                fq = self._fast_query
                if fq is not None and fq.enabled:
                    ids_1d = batch["input_ids"][0]
                    attn_mask = batch.get("attention_mask")
                    if attn_mask is None or bool(attn_mask.all().item()):
                        try:
                            return fq.embed_ids(ids_1d)
                        except torch.OutOfMemoryError:
                            raise
                        except Exception as e:
                            if self._model is None:
                                raise
                            fq.disable(f"{type(e).__name__}: {str(e)[:300]}")
                if self._model is None:
                    raise RuntimeError("Eager fallback model unavailable in query_only fast_query mode")
                batch = batch.to(self._device)
                with torch.no_grad():
                    out = self._model(**batch)
                return _embeddings_of(out).detach().to("cpu").float().numpy()[0]
        batch = batch.to(self._device)
        with torch.no_grad():
            out = self._model(**batch)
        return _embeddings_of(out).detach().to("cpu").float().numpy()[0]

    def embed_query(self, query: str) -> list[list[float]]:
        return self.embed_query_array(query).tolist()


def _embeddings_of(out: Any) -> Any:
    """The tomoro forward returns an object carrying ``.embeddings``; fall
    back to the raw value if a future revision returns the tensor directly."""
    return getattr(out, "embeddings", out)


def _detect_dim(model: Any) -> int:
    cfg = getattr(model, "config", None)
    for key in ("projection_dim", "embedding_dim", "dim", "vector_dim"):
        v = getattr(cfg, key, None) if cfg is not None else None
        if isinstance(v, int) and v > 0:
            return v
    # tomoro-colqwen3's documented projection head; used when the remote-code
    # config doesn't expose the dim under a known key.
    return 320


# Device/dtype selection mirrors model.py; re-declared here (not imported)
# so each handle module stays independently lazy-importable.
def _select_device(requested: str) -> str:
    if requested != "auto":
        return requested
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda:0"
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return "mps"
    except ImportError:
        pass
    return "cpu"


def _select_dtype(requested: str, device: str) -> Any:
    import torch

    if device.startswith("cpu") and requested in ("bfloat16", "float16"):
        return torch.float32
    mapping = {
        "float32": torch.float32,
        "float16": torch.float16,
        "bfloat16": torch.bfloat16,
    }
    if requested not in mapping:
        raise ValueError(f"Unknown dtype '{requested}' (use float32/float16/bfloat16)")
    return mapping[requested]
