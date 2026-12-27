"""Tests for COLPALI_FAST_QUERY, COLPALI_QUERY_ONLY, embed_query_bytes, and query fallback behavior."""

from __future__ import annotations

import json
import sys
import threading
import types
from contextlib import contextmanager

import numpy as np
import pytest
from fastapi.testclient import TestClient

from colpali_server.config import Settings
from colpali_server.inference import embed_query_bytes, embed_query_inference
from colpali_server.main import create_app, set_model_for_testing
from colpali_server.query_fast_path import DEFAULT_BUCKETS
from colpali_server.schemas import EmbedQueryRequest

from .fakes import FakeModelHandle, make_b64_png


def test_fast_query_and_query_only_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COLPALI_FAST_QUERY", raising=False)
    monkeypatch.delenv("COLPALI_QUERY_ONLY", raising=False)
    cfg = Settings()
    assert cfg.fast_query == "off"
    assert cfg.query_only is False

    monkeypatch.setenv("COLPALI_FAST_QUERY", "cudagraph")
    monkeypatch.setenv("COLPALI_QUERY_ONLY", "true")
    cfg = Settings()
    assert cfg.fast_query == "cudagraph"
    assert cfg.query_only is True

    monkeypatch.setenv("COLPALI_FAST_QUERY", "bogus")
    with pytest.raises(ValueError):
        Settings()


def test_default_buckets_monotonic() -> None:
    assert list(DEFAULT_BUCKETS) == sorted(DEFAULT_BUCKETS)
    assert DEFAULT_BUCKETS[0] <= 16
    assert DEFAULT_BUCKETS[-1] >= 256


def test_info_reports_fast_query_and_query_only(client: TestClient) -> None:
    info = client.get("/info").json()
    assert info["fast_query"] == "off"
    assert info["query_only"] is False

    handle = FakeModelHandle()
    handle.fast_query_mode = "cudagraph"
    handle.query_only = True
    set_model_for_testing(handle)
    with TestClient(create_app()) as c:
        info = c.get("/info").json()
        assert info["fast_query"] == "cudagraph"
        assert info["query_only"] is True


def test_embed_pages_rejected_when_query_only() -> None:
    handle = FakeModelHandle()
    handle.query_only = True
    set_model_for_testing(handle)
    with TestClient(create_app()) as c:
        resp = c.post(
            "/embed_pages",
            json={"pages": [{"page_id": "doc:1", "image_b64": make_b64_png()}]},
        )
        assert resp.status_code == 501
        assert "COLPALI_QUERY_ONLY" in resp.json()["detail"]


def test_embed_query_bytes_matches_pydantic_and_prefers_array_path() -> None:
    class ArrayHandle(FakeModelHandle):
        def __init__(self) -> None:
            super().__init__(vector_dim=8)
            self.array_calls = 0

        def embed_query_array(self, query: str) -> np.ndarray:
            self.array_calls += 1
            return np.array(self.embed_query(query), dtype=np.float32)

    h = ArrayHandle()
    req = EmbedQueryRequest(query="naval mine countermeasures sonar")
    raw = embed_query_bytes(h, req)
    assert h.array_calls == 1

    parsed = json.loads(raw)
    ref = embed_query_inference(h, req)
    np.testing.assert_allclose(
        np.asarray(parsed["vectors"], dtype=np.float32),
        np.asarray(ref.vectors, dtype=np.float32),
        rtol=0.0,
        atol=1e-6,
    )

    # Fallback handle without embed_query_array still serializes cleanly.
    plain = FakeModelHandle(vector_dim=8)
    raw_plain = embed_query_bytes(plain, req)
    assert json.loads(raw_plain)["vectors"] == plain.embed_query(req.query)


def test_embed_query_http_roundtrip_via_orjson() -> None:
    class ArrayHandle(FakeModelHandle):
        def embed_query_array(self, query: str) -> np.ndarray:
            return np.full((3, 4), 0.25, dtype=np.float32)

    set_model_for_testing(ArrayHandle(vector_dim=4))
    with TestClient(create_app()) as c:
        r = c.post("/embed_query", json={"query": "kalman filter"})
        assert r.status_code == 200
        body = r.json()
        assert len(body["vectors"]) == 3
        assert len(body["vectors"][0]) == 4
        assert body["vectors"][0] == [0.25, 0.25, 0.25, 0.25]


def test_tomoro_embed_query_array_fallback_and_oom(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify OOM re-raises without disabling fast_query, while runtime faults disable and fall back to eager."""
    from colpali_server.tomoro import TomoroColQwen3Handle

    class _FakeOOM(RuntimeError):
        pass

    class _FakeTensor:
        def __init__(self, arr: np.ndarray) -> None:
            self._arr = arr

        def detach(self):
            return self

        def to(self, _):
            return self

        def float(self):
            return self

        def numpy(self) -> np.ndarray:
            return self._arr

    class _FakeMask:
        def all(self):
            return types.SimpleNamespace(item=lambda: True)

    class _FakeBatch(dict):
        def to(self, _):
            return self

    class _FakeFastQuery:
        def __init__(self) -> None:
            self.enabled = True
            self.disabled_reason: str | None = None
            self.mode = "ok"

        def disable(self, reason: str) -> None:
            self.enabled = False
            self.disabled_reason = reason

        def embed_ids(self, ids):
            if self.mode == "oom":
                raise _FakeOOM("cuda oom")
            if self.mode == "boom":
                raise FloatingPointError("non-finite")
            return np.full((2, 4), 1.0, dtype=np.float32)

    fake_torch = types.SimpleNamespace(
        OutOfMemoryError=_FakeOOM,
        no_grad=contextmanager(lambda: (yield)),
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    handle = object.__new__(TomoroColQwen3Handle)
    handle._device = "cuda"
    handle._gpu_lock = threading.Lock()
    handle._fast_query = _FakeFastQuery()
    handle._processor = types.SimpleNamespace(
        process_texts=lambda texts: _FakeBatch(
            {"input_ids": [[1, 2]], "attention_mask": _FakeMask()}
        )
    )
    eager_arr = np.full((1, 2, 4), 2.0, dtype=np.float32)
    handle._model = lambda **kw: types.SimpleNamespace(embeddings=_FakeTensor(eager_arr))

    # Happy path uses fast_query
    out = handle.embed_query_array("hello")
    assert float(out[0, 0]) == 1.0
    assert handle.fast_query_mode == "cudagraph"

    # OOM propagates without disabling fast_query
    handle._fast_query.mode = "oom"
    with pytest.raises(_FakeOOM):
        handle.embed_query_array("hello")
    assert handle._fast_query.enabled is True

    # Non-OOM fault disables fast_query and falls back to eager model
    handle._fast_query.mode = "boom"
    out2 = handle.embed_query_array("hello")
    assert float(out2[0, 0]) == 2.0
    assert handle._fast_query.enabled is False
    assert handle.fast_query_mode == "off"
    assert "FloatingPointError" in (handle._fast_query.disabled_reason or "")
