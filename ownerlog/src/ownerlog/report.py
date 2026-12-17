"""V0: one local HTML file from the owner exports (plan §5.1). No external resource, no script.

The file holds query text: it stays in the data folder (mode 600) and is never published.
"""
from __future__ import annotations

import datetime as dt
import html
import math

BANDS = [(0.5, "#9aa5b1", "lift < 0.5"), (2.0, "#4c78a8", "0.5 to 2"), (5.0, "#e0a030", "2 to 5"),
         (math.inf, "#c8423b", "5 or more")]
ROWS = 40


def e(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def when(ts) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d %H:%M") if ts else ""


def band(lift: float) -> str:
    return next(c for edge, c, _ in BANDS if lift < edge)


def svg_map(topics, size=560) -> str:
    hot = [t for t in topics if t["heat"] > 0]
    top = max((t["share"] for t in hot), default=1.0) or 1.0
    parts = [f'<svg viewBox="0 0 {size} {size}" width="{size}" height="{size}" role="img" '
             f'aria-label="Topic centers; circle area = share of the heat, color = lift">',
             f'<rect width="{size}" height="{size}" class="bg"/>']
    for t in topics:
        if t["heat"] > 0 or not t.get("center"):
            continue
        x, y = t["center"]
        parts.append(f'<circle cx="{x * size:.1f}" cy="{y * size:.1f}" r="1.2" class="cold"/>')
    for t in sorted(hot, key=lambda t: -t["share"]):
        if not t.get("center"):
            continue
        x, y = t["center"]
        r = 2.5 + 16 * math.sqrt(t["share"] / top)
        tip = f'topic {t["id"]}: {", ".join(t["terms"])}; heat {t["heat"]:.2f}, lift {t["lift"]:.2f}, sessions {t["sessions"]}'
        parts.append(f'<circle cx="{x * size:.1f}" cy="{y * size:.1f}" r="{r:.1f}" fill="{band(t["lift"])}" '
                     f'fill-opacity="0.75"><title>{e(tip)}</title></circle>')
    parts.append("</svg>")
    return "".join(parts)


def legend() -> str:
    items = "".join(f'<span><i style="background:{c}"></i>{e(label)}</span>' for _, c, label in BANDS)
    return f'<p class="legend">Circle area: share of the demand heat. Color: lift. {items}</p>'


def topic_table(topics) -> str:
    rows = sorted((t for t in topics if t["heat"] > 0), key=lambda t: -t["heat"])[:ROWS]
    body = "".join(
        f'<tr><td>{t["id"]}</td><td>{e(", ".join(t["terms"]))}</td><td>{t["region"]}</td><td class="n">{t["size"]:,}</td>'
        f'<td class="n">{t["heat"]:.2f}</td><td class="n">{100 * t["share"]:.1f} %</td><td class="n">{t["lift"]:.2f}</td>'
        f'<td class="n">{t["sessions"]}</td></tr>' for t in rows)
    return ('<table><thead><tr><th>Topic</th><th>Terms</th><th>Region</th><th>Pages</th><th>Heat</th><th>Share</th>'
            f'<th>Lift</th><th>Sessions</th></tr></thead><tbody>{body}</tbody></table>')


def region_table(regions) -> str:
    rows = sorted((r for r in regions if r["heat"] > 0), key=lambda r: -r["heat"])
    body = "".join(
        f'<tr><td>{r["id"]}</td><td>{e(", ".join(r["terms"]))}</td><td class="n">{r["size"]:,}</td>'
        f'<td class="n">{r["heat"]:.2f}</td><td class="n">{100 * r["share"]:.1f} %</td><td class="n">{r["lift"]:.2f}</td>'
        f'<td class="n">{r["sessions"]}</td></tr>' for r in rows)
    return ('<table><thead><tr><th>Region</th><th>Terms</th><th>Pages</th><th>Heat</th><th>Share</th><th>Lift</th>'
            f'<th>Sessions</th></tr></thead><tbody>{body}</tbody></table>')


def query_table(queries, topics) -> str:
    terms = {t["id"]: ", ".join(t["terms"][:3]) for t in topics}

    def row(q) -> str:
        score = "" if q["mean_top_score"] is None else f'{q["mean_top_score"]:.3f}'
        main = "; ".join(f'{t} ({terms.get(t, "?")})' for t, _w in q["topics"])
        return (f'<tr><td class="q">{e(q["text"])}</td><td class="n">{q["count"]}</td><td class="n">{q["sessions"]}</td>'
                f'<td>{e(when(q["first"]))}</td><td>{e(when(q["last"]))}</td><td class="n">{score}</td>'
                f'<td>{e(main)}</td></tr>')

    body = "".join(row(q) for q in queries[:ROWS])
    return ('<table><thead><tr><th>Query</th><th>Count</th><th>Sessions</th><th>First (UTC)</th><th>Last (UTC)</th>'
            f'<th>Top-1 score</th><th>Main topics</th></tr></thead><tbody>{body}</tbody></table>')


def country_table(countries) -> str:
    body = "".join(
        f'<tr><td>{e(c["country"])}</td><td class="n">{c["searches"]}</td><td class="n">{c["sessions"]}</td>'
        f'<td class="n">{c["records"]}</td></tr>' for c in countries[:ROWS])
    return ('<table><thead><tr><th>Country</th><th>Searches (counted)</th><th>Sessions</th><th>All searches</th>'
            f'</tr></thead><tbody>{body}</tbody></table>')


def summary_line(s) -> str:
    p50, p95 = s["total_ms_p50"], s["total_ms_p95"]
    owner = f', {s["owner_left_out"]} owner searches left out' if s["owner_left_out"] else ""
    return (f'<p>{s["records"]} searches ({s["counted"]} counted for heat), {s["distinct_queries"]} distinct queries, '
            f'{s["sessions"]} sessions{e(owner)}. Not on the map: {100 * s["not_on_map_share"]:.1f} % of the heat. '
            f'No hits: {s["no_hits"]}. Latency p50 {e(p50)} ms, p95 {e(p95)} ms.</p>')


CSS = """
:root{color-scheme:light dark;--fg:#1d232a;--bg:#fff;--muted:#5b6672;--line:#d8dde3;--cold:#c4cad1}
@media (prefers-color-scheme:dark){:root{--fg:#e3e7eb;--bg:#15191d;--muted:#9aa5b1;--line:#2c333a;--cold:#3a424a}}
body{font:14px/1.45 system-ui,sans-serif;color:var(--fg);background:var(--bg);margin:24px;max-width:1200px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:24px 0 8px}h3{font-size:14px;margin:16px 0 6px}
p.meta{color:var(--muted);margin:0 0 16px}summary{font-size:16px;font-weight:600;cursor:pointer;margin:16px 0 8px}
table{border-collapse:collapse;width:100%;margin-bottom:12px}th,td{border-bottom:1px solid var(--line);padding:4px 6px;text-align:left;vertical-align:top}
td.n{text-align:right;font-variant-numeric:tabular-nums}td.q{max-width:420px;overflow-wrap:anywhere}
.grid{display:flex;gap:24px;flex-wrap:wrap;align-items:flex-start}.grid>div{flex:1 1 480px}
svg .bg{fill:none;stroke:var(--line)}svg .cold{fill:var(--cold)}
.legend span{margin-left:12px;white-space:nowrap}.legend i{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:4px}
"""


def render(windows: dict, generated_at: float) -> str:
    """windows: name → the build_window result (all for one map generation)."""
    first = next(iter(windows.values()))["summary"]
    parts = [f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Owner query log</title>'
             f'<meta name="robots" content="noindex"><style>{CSS}</style></head><body>',
             '<h1>Owner query log</h1>',
             f'<p class="meta">Map {e(first["map_generation"])}. As of {e(when(first["asof"]))} UTC. '
             f'Made {e(when(generated_at))} UTC. Owner data: do not publish.</p>']
    for name, w in windows.items():
        s = w["summary"]
        parts.append(f'<details{" open" if name == "7d" else ""}><summary>Window {e(name)}</summary>')
        parts.append(summary_line(s))
        if not s["records"]:
            parts.append("<p>No searches in this window.</p></details>")
            continue
        parts.append(f'<div class="grid"><div><h3>Demand heat on the map</h3>{svg_map(w["topics"])}{legend()}</div>'
                     f'<div><h3>Regions</h3>{region_table(w["regions"])}</div></div>')
        parts.append(f'<h3>Topics (top {ROWS} by heat)</h3>{topic_table(w["topics"])}')
        parts.append(f'<h3>Queries (top {ROWS} by count)</h3>{query_table(w["queries"], w["topics"])}')
        if w.get("countries"):
            nr = s.get("country_not_recorded") or 0
            note = f'<p>{nr} searches are from before the country field (unknown).</p>' if nr else ""
            parts.append(f'<h3>Searches by country</h3>{note}{country_table(w["countries"])}')
        parts.append("</details>")
    parts.append("</body></html>")
    return "".join(parts)
