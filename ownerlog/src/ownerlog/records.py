"""T3: one raw log record (cloud worker.log_record) → one query row (plan §4.2).

The hits stay in the row, in rank order (rank = position + 1). The query vectors
(`internal`) are not read in V0; V2 (clusters, gaps) adds them.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

_WS = re.compile(r"\s+")
_CC = re.compile(r"^[A-Z]{2}$")
UNKNOWN = "unknown"     # country null, absent (records before the field), or not 2 upper-case letters


def country_of(rec: dict) -> str | None:
    c = rec.get("country")
    return c if isinstance(c, str) and _CC.match(c) else None


def query_norm(q: str | None) -> str:
    return _WS.sub(" ", (q or "").strip().lower())


def utc_day(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


def normalize(rec: dict, tier_dir: str) -> dict:
    hits = rec.get("hits") or []
    tim = rec.get("timings_ms") or {}
    ts = float(rec["ts_received"])
    key = rec.get("client_key") or ""
    return {
        "request_id": rec["request_id"],
        "ts": ts,
        "ts_done": rec.get("ts_done"),
        "tier": rec.get("tier") or tier_dir,
        "client_key": key,
        # The anonymous key changes each day; a session = one key on one UTC day (corpus-map §3.2).
        "session": f"{key}/{utc_day(ts)}",
        "query_raw": rec.get("query_raw") or "",
        "query_norm": query_norm(rec.get("query_raw")),
        "kb": rec.get("kb"),
        "top_k": rec.get("top_k"),
        "mode": rec.get("mode") or "auto",
        "generation": rec.get("generation"),
        "map_generation": rec.get("map_generation"),
        "terms_source": rec.get("terms_source"),
        "total_ms": tim.get("total_ms"),
        "confidence": rec.get("confidence"),          # log change L1; absent in older records
        # the viewer country (ISO 3166-1 alpha-2) or None; records before 2026-12-17 18:55 UTC have
        # no field ("country_recorded" False)
        "country": country_of(rec),
        "country_recorded": "country" in rec,
        "hits": [(h.get("doc_id"), h.get("page"), h.get("score")) for h in hits],
    }


def load_raw(data: Path) -> tuple[list[dict], int]:
    """All mirrored records as query rows; and the count of files that did not parse."""
    rows, bad = [], 0
    for p in sorted((data / "raw").glob("*/*/*/*/*.json")):
        try:
            rows.append(normalize(json.loads(p.read_bytes()), p.parts[-5]))
        except (ValueError, KeyError, TypeError):
            bad += 1
    return rows, bad
