"""/embed_pages in a bounded thread pool (throughput plan step 2).

Before: ``async def embed_pages`` ran PNG decode, image preprocessing, model forward,
pooling and encoding synchronously on the event loop, so ``/healthz`` blocked for the
whole batch and the GPU idled during CPU work.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from colpali_server import config as cfg_module
from colpali_server.main import create_app, set_model_for_testing

from .fakes import FakeModelHandle, make_b64_png

PREP_S = 0.15
GPU_S = 0.25


class PipelinedFake(FakeModelHandle):
    """Simulates unlocked CPU preprocessing + locked GPU forward."""

    def __init__(self) -> None:
        super().__init__()
        self._gpu_lock = threading.Lock()
        self._track = threading.Lock()
        self.in_prep = 0
        self.peak_prep = 0
        self.in_gpu = 0
        self.peak_gpu = 0
        self.overlapped = False

    def embed_images(self, images):
        with self._track:
            self.in_prep += 1
            self.peak_prep = max(self.peak_prep, self.in_prep)
            if self.in_gpu > 0:
                self.overlapped = True
        time.sleep(PREP_S)
        with self._track:
            self.in_prep -= 1
        with self._gpu_lock:
            with self._track:
                self.in_gpu += 1
                self.peak_gpu = max(self.peak_gpu, self.in_gpu)
                if self.in_prep > 0:
                    self.overlapped = True
            time.sleep(GPU_S)
            with self._track:
                self.in_gpu -= 1
        return super().embed_images(images)


def _client(monkeypatch: pytest.MonkeyPatch, concurrency: int | None) -> tuple[TestClient, PipelinedFake]:
    if concurrency is None:
        monkeypatch.delenv("COLPALI_PAGE_CONCURRENCY", raising=False)
    else:
        monkeypatch.setenv("COLPALI_PAGE_CONCURRENCY", str(concurrency))
    cfg_module.reset_settings_for_testing()
    fake = PipelinedFake()
    set_model_for_testing(fake)
    return TestClient(create_app()), fake


def _post_page(c: TestClient) -> int:
    payload = {
        "pages": [{"page_id": "p:1", "image_b64": make_b64_png()}],
        "encoding": "f32b64",
    }
    return c.post("/embed_pages", json=payload).status_code


def test_healthz_answers_during_embed_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Even at default page_concurrency=1, /healthz must not block behind /embed_pages."""
    c, _ = _client(monkeypatch, None)
    with c:
        t = threading.Thread(target=_post_page, args=(c,))
        t.start()
        time.sleep(0.05)
        t0 = time.monotonic()
        r = c.get("/healthz")
        elapsed = time.monotonic() - t0
        t.join()
    assert r.status_code == 200
    assert elapsed < (PREP_S + GPU_S) / 2


def test_default_page_concurrency_is_serial(monkeypatch: pytest.MonkeyPatch) -> None:
    c, fake = _client(monkeypatch, None)
    with c:
        with ThreadPoolExecutor(2) as ex:
            codes = list(ex.map(lambda _: _post_page(c), range(2)))
    assert codes == [200, 200]
    assert fake.peak_prep == 1
    assert fake.peak_gpu == 1
    assert not fake.overlapped


def test_page_concurrency_2_overlaps_cpu_with_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    c, fake = _client(monkeypatch, 2)
    with c:
        t0 = time.monotonic()
        with ThreadPoolExecutor(3) as ex:
            codes = list(ex.map(lambda _: _post_page(c), range(3)))
        took = time.monotonic() - t0
    assert codes == [200, 200, 200]
    assert fake.peak_gpu == 1
    assert fake.overlapped
    # 3 serial batches would take 3 * (0.15 + 0.25) = 1.20 s; overlapped is ~0.15 + 3*0.25 = 0.90 s.
    assert took < 3 * (PREP_S + GPU_S) * 0.9
