"""The bundled request schemas follow the contract; the validator is strict."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from pdfrag_cloud import jobs, schema

ROOT = Path(__file__).resolve().parents[2]


def test_bundle_matches_the_contract():
    r = subprocess.run([sys.executable, str(ROOT / "cloud" / "tools" / "build_schemas.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_page_widths_match_the_contract():
    import json

    d = json.loads((ROOT / "cloud" / "src" / "pdfrag_cloud" / "request_schemas.json").read_text())
    assert tuple(d["page_widths"]) == jobs.PAGE_WIDTHS


@pytest.mark.parametrize("body, code", [
    ({"query": ""}, "query_empty"),
    ({}, "query_empty"),
    ({"query": "x" * 1201}, "query_too_long"),
    ({"query": "x", "top_k": 0}, "top_k_out_of_range"),
    ({"query": "x", "top_k": 101}, "top_k_out_of_range"),        # draft 6: 1-100
    ({"query": "x", "top_k": 10_000}, "top_k_out_of_range"),
    ({"query": "x", "top_k": "5"}, "top_k_out_of_range"),
    ({"query": "x", "top_k": True}, "top_k_out_of_range"),
    ({"query": "x", "kb": "../etc"}, "kb_not_allowed"),
    ({"query": "x", "mode": "fusion"}, "mode_not_allowed"),
    ({"query": "x", "request_id": "0190a0b0-0000-7000-8000-000000000000"}, "bad_request"),
    ({"query": "x", "deadline_ms": 1}, "bad_request"),
    ({"query": 5}, "bad_request"),
])
def test_search_refusals(body, code):
    with pytest.raises(schema.Invalid) as e:
        schema.bundled().validate("PublicSearchRequest", body)
    assert schema.search_error_code(e.value) == code


def test_valid_search_bodies():
    for b in ({"query": "radar"}, {"query": "radar", "top_k": 5, "kb": "dtic_archive", "mode": "text_only"},
              {"query": "radar", "top_k": 25}, {"query": "radar", "top_k": 100}):   # depth 5b (draft 6)
        schema.bundled().validate("PublicSearchRequest", b)


def test_unknown_keyword_is_refused_at_load():
    with pytest.raises(schema.SchemaError):
        schema.Schemas({"components": {"schemas": {"X": {"type": "string", "unevaluatedProperties": False}}}})
