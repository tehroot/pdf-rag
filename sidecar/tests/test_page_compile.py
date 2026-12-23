"""PageCompile: which forward runs, per thread, and the return to eager."""

from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from colpali_server.config import Settings
from colpali_server.main import create_app, set_model_for_testing
from colpali_server.page_compile import PageCompile

from .fakes import FakeModelHandle


class Layer:
    def forward(self, x: int) -> str:
        return f"eager {x}"


def _compile(f):
    return lambda x: f(x).replace("eager", "compiled")


def test_only_the_page_block_uses_the_compiled_layers() -> None:
    layers = [Layer(), Layer()]
    pc = PageCompile(layers, _compile)
    assert [x.forward(1) for x in layers] == ["eager 1", "eager 1"]
    with pc.pages():
        assert [x.forward(2) for x in layers] == ["compiled 2", "compiled 2"]
    assert layers[0].forward(3) == "eager 3"


def test_a_query_thread_stays_eager_during_a_page_batch() -> None:
    layer = Layer()
    pc = PageCompile([layer], _compile)
    seen: list[str] = []
    with pc.pages():
        t = threading.Thread(target=lambda: seen.append(layer.forward(1)))
        t.start()
        t.join()
        assert layer.forward(1) == "compiled 1"
    assert seen == ["eager 1"]


def test_disable_returns_to_eager_for_good() -> None:
    layer = Layer()
    pc = PageCompile([layer], _compile)
    pc.disable("test")
    with pc.pages():
        assert layer.forward(1) == "eager 1"
    assert not pc.enabled


def test_an_error_in_the_block_leaves_the_thread_eager() -> None:
    layer = Layer()
    pc = PageCompile([layer], _compile)
    with pytest.raises(ValueError), pc.pages():
        raise ValueError
    assert layer.forward(1) == "eager 1"


def test_setting_is_off_by_default_and_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COLPALI_COMPILE", raising=False)
    assert Settings().compile == "off"
    monkeypatch.setenv("COLPALI_COMPILE", "text")
    assert Settings().compile == "text"
    monkeypatch.setenv("COLPALI_COMPILE", "all")
    assert Settings().compile == "all"
    monkeypatch.setenv("COLPALI_COMPILE", "invalid")
    with pytest.raises(ValueError):
        Settings()


def test_compile_cache_dir_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COLPALI_COMPILE_CACHE_DIR", raising=False)
    assert Settings().compile_cache_dir == ""
    monkeypatch.setenv("COLPALI_COMPILE_CACHE_DIR", "/cache/inductor")
    assert Settings().compile_cache_dir == "/cache/inductor"


def test_info_reports_the_real_state(client: TestClient) -> None:
    assert client.get("/info").json()["compile"] == "off"
    handle = FakeModelHandle()
    handle.compile_mode = "text"
    set_model_for_testing(handle)
    with TestClient(create_app()) as c:
        assert c.get("/info").json()["compile"] == "text"
