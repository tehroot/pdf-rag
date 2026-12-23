"""``torch.compile`` for the decoder layers of the page path only.

The text layers of a Qwen3-VL model run many small elementwise kernels (RMS norm,
rotary positions, residual adds). Compiling the layers fuses them, which is worth about
17 % on an A100 (docs/improvements/colpali-compiled-text-layers.md).

A compiled kernel rounds less often than eager bf16 code, so its vectors differ slightly.
Queries therefore keep the eager path: page vectors move within the noise that the batch
size already causes, and query vectors do not move at all. The choice is thread-local,
because ``/embed_query`` runs in a thread pool next to ``/embed_pages``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

log = logging.getLogger("colpali_server")


class PageCompile:
    """Gives each layer two forwards: eager, and compiled inside :meth:`pages`."""

    def __init__(self, layers: Iterable[Any], compile_fn: Callable[[Any], Any]) -> None:
        self._local = threading.local()
        self._enabled = True
        for layer in layers:
            layer.forward = self._dispatch(layer.forward, compile_fn(layer.forward))

    @property
    def enabled(self) -> bool:
        return self._enabled

    def disable(self, reason: str) -> None:
        """Go back to eager for the life of the process."""
        if self._enabled:
            log.error("compiled text layers are off, eager code continues: %s", reason)
        self._enabled = False

    @contextmanager
    def pages(self) -> Iterator[None]:
        """Forwards of this thread use the compiled layers inside this block."""
        self._local.on = True
        try:
            yield
        finally:
            self._local.on = False

    def _dispatch(self, eager: Any, compiled: Any) -> Any:
        def forward(*args: Any, **kwargs: Any) -> Any:
            use = self._enabled and getattr(self._local, "on", False)
            return (compiled if use else eager)(*args, **kwargs)

        return forward
