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
