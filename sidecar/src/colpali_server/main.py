"""FastAPI entry point for the ColPali sidecar.

The lifespan loads the configured model (via :func:`colpali_server.loader.load_model`)
once at startup. Tests pre-inject a fake ``ModelHandle`` via
:func:`set_model_for_testing` and the lifespan skips the heavy load.
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Response

from .config import Settings, settings
from .model import ModelHandle
from .schemas import (
    ENCODINGS,
    EmbedPagesRequest,
    EmbedPagesResponse,
    EmbedQueryRequest,
    EmbedQueryResponse,
    HealthResponse,
    InfoResponse,
)

log = logging.getLogger("colpali_server")


# Module-level state. The lifespan populates ``handle`` from the loader (or
# tests pre-populate it via set_model_for_testing). ``ready`` flips to True
# once a handle is present.
_state: dict[str, Any] = {"handle": None, "ready": False, "query_pool": None, "page_pool": None}


def _query_pool(cfg: Settings) -> ThreadPoolExecutor:
    """The bounded pool for /embed_query (size COLPALI_QUERY_CONCURRENCY, at least 1)."""
    pool = _state.get("query_pool")
    if pool is None:
        pool = ThreadPoolExecutor(max_workers=max(1, cfg.query_concurrency),
                                  thread_name_prefix="embed-query")
        _state["query_pool"] = pool
    return pool


def _page_pool(cfg: Settings) -> ThreadPoolExecutor:
    """The bounded pool for /embed_pages (size COLPALI_PAGE_CONCURRENCY, at least 1)."""
    pool = _state.get("page_pool")
    if pool is None:
        pool = ThreadPoolExecutor(max_workers=max(1, cfg.page_concurrency),
                                  thread_name_prefix="embed-page")
        _state["page_pool"] = pool
    return pool


def set_model_for_testing(handle: ModelHandle | None) -> None:
    """Test-only helper: inject (or clear) the model handle.

    When set before the FastAPI lifespan starts, the lifespan skips the
    heavy ``load_model`` call and uses the injected handle directly.
    """
    _state["handle"] = handle
    _state["ready"] = handle is not None


def get_model_handle() -> ModelHandle:
    """Return the loaded model handle. Raises 503 if not ready."""
    handle = _state.get("handle")
    if handle is None:
        raise HTTPException(status_code=503, detail="Model not ready")
    return handle


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan hook — load the model on startup."""
    cfg = settings()
    if _state["handle"] is None:
        log.info(
            "colpali-server loading model=%s device=%s dtype=%s",
            cfg.model, cfg.device, cfg.dtype,
        )
        if cfg.torch_threads > 0:
            import torch

            torch.set_num_threads(cfg.torch_threads)
        from .loader import load_model  # lazy import to avoid torch at module load

        _state["handle"] = load_model(cfg)
        log.info("model loaded; ready")
    else:
        log.info("colpali-server using pre-injected model handle (test mode)")
    _query_pool(cfg)
    _page_pool(cfg)
    log.info("page concurrency %d, query concurrency %d, torch threads %s",
             max(1, cfg.page_concurrency), max(1, cfg.query_concurrency),
             cfg.torch_threads or "default")
    _state["ready"] = True
    yield
    for key in ("query_pool", "page_pool"):
        pool = _state.pop(key, None)
        _state[key] = None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
    log.info("colpali-server shutting down")


def create_app(cfg: Settings | None = None) -> FastAPI:
    """Factory used by uvicorn and the pytest test client."""
    if cfg is None:
        cfg = settings()

    app = FastAPI(
        title="colpali-server",
        version="0.1.0",
        lifespan=lifespan,
    )

    @app.get("/healthz", response_model=HealthResponse)
    async def healthz() -> HealthResponse:
        return HealthResponse(
            status="ok" if _state["ready"] else "loading",
            ready=bool(_state["ready"]),
        )

    @app.get("/info", response_model=InfoResponse)
    async def info() -> InfoResponse:
        handle = _state.get("handle")
        if handle is not None:
            return InfoResponse(
                model_name=handle.model_name,
                vector_dim=handle.vector_dim,
                supports_pooled=cfg.enable_pooled,
                pooled_methods=["rows", "cols"] if cfg.enable_pooled else [],
                max_batch_size=cfg.max_batch_size,
                device=handle.device,
                encodings=list(ENCODINGS),
                compile=getattr(handle, "compile_mode", "off"),
                fast_attn=getattr(handle, "fast_attn_mode", "off"),
                fast_query=getattr(handle, "fast_query_mode", "off"),
                query_only=bool(getattr(handle, "query_only", False)),
            )
        # Pre-load fallback: report configured values; vector_dim is a guess.
        return InfoResponse(
            model_name=cfg.model,
            vector_dim=128,
            supports_pooled=cfg.enable_pooled,
            pooled_methods=["rows", "cols"] if cfg.enable_pooled else [],
            max_batch_size=cfg.max_batch_size,
            device="not-yet-loaded",
        )

    @app.post("/embed_pages", responses={200: {"model": EmbedPagesResponse}})
    async def embed_pages(req: EmbedPagesRequest) -> Response:
        handle = get_model_handle()
        if getattr(handle, "query_only", False):
            raise HTTPException(
                status_code=501,
                detail="This sidecar is running with COLPALI_QUERY_ONLY=true and does not serve /embed_pages",
            )
        if len(req.pages) > cfg.max_batch_size:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Batch size {len(req.pages)} exceeds max_batch_size={cfg.max_batch_size}"
                ),
            )
        # Local import keeps the inference module's torch-touching code out of
        # the module-load path for environments without ML deps.
        from .inference import embed_pages_bytes

        # Bytes straight from numpy via orjson; the pydantic response model
        # is documentation only here (see inference.embed_pages_bytes).
        # Run off the event loop so /healthz stays responsive and CPU image prep
        # overlaps with the GPU forward when page_concurrency > 1.
        loop = asyncio.get_running_loop()
        body = await loop.run_in_executor(_page_pool(cfg), embed_pages_bytes, handle, req, cfg)
        return Response(content=body, media_type="application/json")

    @app.post("/embed_query", responses={200: {"model": EmbedQueryResponse}})
    async def embed_query(req: EmbedQueryRequest) -> Response:
        handle = get_model_handle()
        if not req.query or not req.query.strip():
            raise HTTPException(status_code=400, detail="query must be non-empty")

        from .inference import embed_query_bytes

        # Run off the event loop in the bounded pool; serialize float32 numpy directly via orjson.
        loop = asyncio.get_running_loop()
        body = await loop.run_in_executor(_query_pool(cfg), embed_query_bytes, handle, req)
        return Response(content=body, media_type="application/json")

    return app


# Module-level app instance for `uvicorn colpali_server.main:app`.
app = create_app()


def run() -> None:
    """Console-script entry point: ``colpali-server``."""
    import uvicorn

    cfg = settings()
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(
        "colpali_server.main:app",
        host=cfg.host,
        port=cfg.port,
        log_level="info",
    )


if __name__ == "__main__":
    run()
