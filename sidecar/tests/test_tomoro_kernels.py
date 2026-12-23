"""Tests for COLPALI_FAST_ATTN settings, /info reporting, and kernel helpers."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from colpali_server.config import Settings
from colpali_server.main import create_app, set_model_for_testing
from colpali_server.tomoro_kernels import _is_power_of_two

from .fakes import FakeModelHandle


def test_fast_attn_setting_defaults_off_and_validates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COLPALI_FAST_ATTN", raising=False)
    assert Settings().fast_attn == "off"
    monkeypatch.setenv("COLPALI_FAST_ATTN", "varlen")
    assert Settings().fast_attn == "varlen"
    monkeypatch.setenv("COLPALI_FAST_ATTN", "bogus")
    with pytest.raises(ValueError):
        Settings()


def test_info_reports_fast_attn_state(client: TestClient) -> None:
    assert client.get("/info").json()["fast_attn"] == "off"
    handle = FakeModelHandle()
    handle.fast_attn_mode = "varlen"
    set_model_for_testing(handle)
    with TestClient(create_app()) as c:
        assert c.get("/info").json()["fast_attn"] == "varlen"


def test_power_of_two_helper() -> None:
    assert _is_power_of_two(16)
    assert _is_power_of_two(64)
    assert not _is_power_of_two(0)
    assert not _is_power_of_two(-4)
    assert not _is_power_of_two(72)


def test_page_embeddings_fallback_and_oom_passthrough(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify TomoroColQwen3Handle._page_embeddings re-raises OOM without disabling,
    and disables fast path + retries eager on non-OOM runtime/compiler errors."""
    import sys
    import threading
    import types
    from contextlib import contextmanager

    from colpali_server.tomoro import TomoroColQwen3Handle

    class _FakeOOM(RuntimeError):
        pass

    class _FakeTensor:
        def __init__(self, val: str) -> None:
            self.val = val
        def detach(self): return self
        def to(self, _): return self
        def float(self): return self

    class _FakeBatch(dict):
        def to(self, _): return self

    class _FakeFast:
        def __init__(self) -> None:
            self.enabled = True
            self.in_pages = False
            self.disabled_reason: str | None = None
        @property
        def compile_enabled(self) -> bool:
            return self.enabled
        def disable(self, reason: str) -> None:
            self.enabled = False
            self.disabled_reason = reason
        @contextmanager
        def pages(self):
            self.in_pages = True
            try:
                yield
            finally:
                self.in_pages = False

    fake_torch = types.SimpleNamespace(
        OutOfMemoryError=_FakeOOM,
        no_grad=contextmanager(lambda: (yield)),
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    handle = object.__new__(TomoroColQwen3Handle)
    handle._device = "cuda:0"
    handle._gpu_lock = threading.Lock()
    handle._compile = None
    handle._active_compile_kind = "text"
    handle._processor = types.SimpleNamespace(process_images=lambda images: _FakeBatch(x=1))

    # Case 1: OOM inside fast path must propagate without disabling fast path
    fast1 = _FakeFast()
    handle._fast_attn = fast1
    def _oom_model(**_):
        raise _FakeOOM("cuda oom")
    handle._model = _oom_model
    with pytest.raises(_FakeOOM):
        handle._page_embeddings(["img"])  # type: ignore[list-item]
    assert fast1.enabled is True
    assert fast1.disabled_reason is None

    # Case 2: Non-OOM fault inside fast path disables fast path and succeeds on eager retry
    fast2 = _FakeFast()
    handle._fast_attn = fast2
    calls: list[bool] = []
    def _flaky_model(**_):
        calls.append(fast2.in_pages)
        if fast2.in_pages:
            raise RuntimeError("inductor boom")
        return _FakeTensor("eager-ok")
    handle._model = _flaky_model
    out = handle._page_embeddings(["img"])  # type: ignore[list-item]
    assert out.val == "eager-ok"
    assert calls == [True, False]
    assert fast2.enabled is False
    assert "inductor boom" in (fast2.disabled_reason or "")
    assert handle.fast_attn_mode == "off"
    assert handle.compile_mode == "off"

