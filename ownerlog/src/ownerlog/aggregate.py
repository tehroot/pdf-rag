"""T5, T6: window aggregates and the owner export files (plan §4.4, §5.6).

Demand heat follows corpus-map §3.4 (H2): the hits of one query are reduced to distinct pages
at their best rank, page r gets w_r = (1/r) / H_n, so each query counts 1. Lift follows §3.3:
the topic's share of the heat over its share of the pages. A query counts at most once per
session per window (§3.2): the first record of each (session, query_norm) pair.
"""
from __future__ import annotations

import collections
import statistics

import numpy as np

from .mapdata import MapData
from .records import UNKNOWN

WINDOWS = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "all": None}
TERMS_SHOWN = 5


def h2_weights(hits) -> list[tuple[tuple[str, int], float]]:
    pages, seen = [], set()
    for doc, page, _score in hits:
        if doc is None or page is None:
            continue
        k = (doc, int(page))
        if k not in seen:
            seen.add(k)
            pages.append(k)
    n = len(pages)
    if n == 0:
        return []
    hn = sum(1.0 / i for i in range(1, n + 1))
    return [(k, (1.0 / r) / hn) for r, k in enumerate(pages, 1)]


def in_window(rows, asof: float, span: float | None, include_owner: bool):
    return [q for q in rows
            if (include_owner or q["tier"] != "owner") and q["ts"] <= asof and (span is None or q["ts"] > asof - span)]


def dedupe(rows):
    first: dict[tuple[str, str], dict] = {}
    for q in sorted(rows, key=lambda q: q["ts"]):
        first.setdefault((q["session"], q["query_norm"]), q)
    return list(first.values())


def _pct(vals, p):
    vals = sorted(v for v in vals if isinstance(v, (int, float)))
    if not vals:
        return None
    return vals[min(len(vals) - 1, int(round(p / 100 * (len(vals) - 1))))]


def heat(rows, m: MapData):
    """Per topic: heat (sum of weights), the set of sessions; plus the weight of hits not on the map."""
    t = len(m.topics)
    h = np.zeros(t)
    sessions = [set() for _ in range(t)]
    not_on_map = 0.0
    weights: dict[str, list] = {}
    for q in rows:
        out = []
        for (doc, page), w in h2_weights(q["hits"]):
            loc = m.locate(doc, page)
            out.append((doc, page, w, loc))
            if loc is None:
                not_on_map += w
            else:
                h[loc[2]] += w
                sessions[loc[2]].add(q["session"])
        weights[q["request_id"]] = out
    return h, sessions, not_on_map, weights


def lift(h: np.ndarray, sizes: np.ndarray) -> np.ndarray:
    total = h.sum()
    if total <= 0:
        return np.zeros_like(h)
    return (h / total) / (sizes / sizes.sum())


def topics_export(m: MapData, h, sessions):
    lf = lift(h, m.sizes)
    total = h.sum() or 1.0
    return [{"id": t["id"], "region": t.get("region"), "size": t["size"], "terms": t.get("terms", [])[:TERMS_SHOWN],
             "center": t.get("center"), "heat": round(float(h[i]), 6), "share": round(float(h[i] / total), 6),
             "lift": round(float(lf[i]), 4), "sessions": len(sessions[i])}
            for i, t in enumerate(m.topics)]


def regions_export(m: MapData, h, sessions):
    out = []
    total_h = h.sum() or 1.0
    total_p = m.sizes.sum()
    for r in m.regions:
        ids = [i for i in r.get("topics", []) if 0 <= i < len(h)]
        rh = float(h[ids].sum()) if ids else 0.0
        rp = float(m.sizes[ids].sum()) if ids else 0.0
        ss = set().union(*(sessions[i] for i in ids)) if ids else set()
        out.append({"id": r["id"], "terms": r.get("terms", [])[:TERMS_SHOWN], "size": int(rp), "heat": round(rh, 6),
                    "share": round(rh / total_h, 6),
                    "lift": round((rh / total_h) / (rp / total_p), 4) if rp and h.sum() > 0 else 0.0,
                    "sessions": len(ss)})
    return out


def queries_export(rows, weights, top: int):
    groups: dict[str, list] = collections.defaultdict(list)
    for q in rows:
        groups[q["query_norm"]].append(q)
    out = []
    for norm, qs in groups.items():
        topic_w: collections.Counter = collections.Counter()
        for q in qs:
            for _doc, _page, w, loc in weights.get(q["request_id"], []):
                if loc is not None:
                    topic_w[loc[2]] += w
        scores = [q["hits"][0][2] for q in qs if q["hits"] and isinstance(q["hits"][0][2], (int, float))]
        qs.sort(key=lambda q: q["ts"])
        out.append({
            "text": collections.Counter(q["query_raw"] for q in qs).most_common(1)[0][0],
            "norm": norm, "count": len(qs),
            "sessions": len({q["session"] for q in qs}), "clients": len({q["client_key"] for q in qs}),
            "first": qs[0]["ts"], "last": qs[-1]["ts"],
            "tiers": dict(collections.Counter(q["tier"] for q in qs)),
            "mean_top_score": round(statistics.fmean(scores), 6) if scores else None,
            "topics": [[t, round(w / len(qs), 4)] for t, w in topic_w.most_common(3)],
            "request_ids": [q["request_id"] for q in qs[-5:]],
        })
    out.sort(key=lambda r: (-r["count"], -r["sessions"], r["norm"]))
    return out[:top]


def country_key(q) -> str:
    return q["country"] or UNKNOWN


def countries_export(rows, counted):
    """Searches by country: `searches` and `sessions` follow the heat rules (once per session and
    query; the owner's searches left out unless included); `records` counts every search."""
    by: dict[str, dict] = {}
    for q in rows:
        by.setdefault(country_key(q), {"records": 0, "searches": 0, "sessions": set()})["records"] += 1
    for q in counted:
        c = by[country_key(q)]
        c["searches"] += 1
        c["sessions"].add(q["session"])
    out = [{"country": k, "searches": v["searches"], "sessions": len(v["sessions"]), "records": v["records"]}
           for k, v in by.items()]
    out.sort(key=lambda r: (-r["searches"], r["country"] == UNKNOWN, r["country"]))
    return out


def footprint(q, weights):
    return {"request_id": q["request_id"], "ts": q["ts"], "map_generation": q["map_generation"],
            "hits": [{"rank": r, "doc_id": doc, "page": page, "weight": round(w, 6),
                      "x": None if loc is None else round(loc[0], 6), "y": None if loc is None else round(loc[1], 6),
                      "topic": None if loc is None else loc[2]}
                     for r, (doc, page, w, loc) in enumerate(weights.get(q["request_id"], []), 1)]}


def build_window(rows_all, m: MapData, name: str, asof: float, include_owner: bool, top: int,
                 country: str | None = None):
    """country: None = all countries; else one country code or UNKNOWN (the country filter)."""
    span = WINDOWS[name]
    if country is not None:
        rows_all = [q for q in rows_all if country_key(q) == country]
    rows = [q for q in in_window(rows_all, asof, span, include_owner) if q["map_generation"] == m.generation]
    owner_left_out = 0 if include_owner else sum(
        1 for q in in_window(rows_all, asof, span, True) if q["tier"] == "owner" and q["map_generation"] == m.generation)
    counted = dedupe(rows)
    h, sessions, not_on_map, weights_counted = heat(counted, m)
    # Weights for every record (the query table and footprints show repeats too).
    _, _, _, weights = heat(rows, m)
    weights.update(weights_counted)
    per_day = collections.Counter(q["ts"] // 86400 for q in rows)
    total_w = float(h.sum()) + not_on_map
    summary = {
        "window": name, "asof": asof, "map_generation": m.generation, "include_owner": include_owner,
        "country": country, "country_not_recorded": sum(1 for q in rows if not q["country_recorded"]),
        "records": len(rows), "counted": len(counted), "owner_left_out": owner_left_out,
        "sessions": len({q["session"] for q in rows}), "clients": len({q["client_key"] for q in rows}),
        "distinct_queries": len({q["query_norm"] for q in rows}),
        "tiers": dict(collections.Counter(q["tier"] for q in rows)),
        "not_on_map_share": round(not_on_map / total_w, 6) if total_w else 0.0,
        "no_hits": sum(1 for q in rows if not q["hits"]),
        "total_ms_p50": _pct([q["total_ms"] for q in rows], 50),
        "total_ms_p95": _pct([q["total_ms"] for q in rows], 95),
        "per_day": [[int(d) * 86400, n] for d, n in sorted(per_day.items())],
    }
    return {
        "summary": summary,
        "topics": topics_export(m, h, sessions),
        "regions": regions_export(m, h, sessions),
        "queries": queries_export(rows, weights, top),
        "countries": countries_export(rows, counted),
        "footprints": [footprint(q, weights) for q in rows],
    }
