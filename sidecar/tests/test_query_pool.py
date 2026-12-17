"""/embed_query in a bounded thread pool (limits v3 E1, 2026-12-17).

Before: ``async def embed_query`` ran the blocking inference on the event loop, so the process
embedded one query at a time and every other request (``/healthz`` too) waited behind it.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from colpali_server import config as cfg_module
from colpali_server.main import create_app, set_model_for_testing

from .fakes import FakeModelHandle

SLOW_S = 0.3


class SlowFake(FakeModelHandle):
    """A fake whose query embedding blocks like a CPU inference and counts parallel calls."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self.now = 0
        self.peak = 0

    def embed_query(self, query: str) -> list[list[float]]:
        with self._lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
        time.sleep(SLOW_S)
        with self._lock:
            self.now -= 1
        return super().embed_query(query)


def _client(monkeypatch: pytest.MonkeyPatch, concurrency: int | None) -> tuple[TestClient, SlowFake]:
    if concurrency is None:
        monkeypatch.delenv("COLPALI_QUERY_CONCURRENCY", raising=False)
    else:
        monkeypatch.setenv("COLPALI_QUERY_CONCURRENCY", str(concurrency))
    cfg_module.reset_settings_for_testing()
    fake = SlowFake()
    set_model_for_testing(fake)
    return TestClient(create_app()), fake


def _parallel_queries(c: TestClient, n: int) -> float:
    t0 = time.monotonic()
    with ThreadPoolExecutor(n) as ex:
        codes = list(ex.map(lambda i: c.post("/embed_query", json={"query": f"radar {i}"}).status_code, range(n)))
    assert codes == [200] * n
    return time.monotonic() - t0


def test_default_is_one_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    c, fake = _client(monkeypatch, None)
    with c:
        took = _parallel_queries(c, 3)
    assert fake.peak == 1
    assert took >= 3 * SLOW_S * 0.9


def test_concurrency_runs_queries_in_parallel(monkeypatch: pytest.MonkeyPatch) -> None:
    c, fake = _client(monkeypatch, 3)
    with c:
        took = _parallel_queries(c, 3)
    assert fake.peak == 3
    assert took < 2 * SLOW_S


def test_the_pool_bounds_the_parallel_queries(monkeypatch: pytest.MonkeyPatch) -> None:
    c, fake = _client(monkeypatch, 2)
    with c:
        _parallel_queries(c, 6)
    assert fake.peak == 2


def test_healthz_answers_while_a_query_embeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """The event loop stays free: a health probe does not wait for the inference."""
    c, _ = _client(monkeypatch, 1)
    with c:
        t = threading.Thread(target=lambda: c.post("/embed_query", json={"query": "radar"}))
        t.start()
        time.sleep(0.05)
        t0 = time.monotonic()
        assert c.get("/healthz").status_code == 200
        assert time.monotonic() - t0 < SLOW_S / 2
        t.join()


def test_query_result_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    c, _ = _client(monkeypatch, 2)
    with c:
        r = c.post("/embed_query", json={"query": "radar cross section"})
    assert r.status_code == 200
    assert r.json()["vectors"] == FakeModelHandle().embed_query("radar cross section")
