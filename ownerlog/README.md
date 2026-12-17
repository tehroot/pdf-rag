# ownerlog: the owner query-log view (V0, V1)

Plan: [docs/plans/owner-query-log-v1.md](../docs/plans/owner-query-log-v1.md). V0 = a local
HTML report of the S3 query log: demand heat per topic and region on the corpus map (H2
weights, lift), top queries, latency, for the windows 24 h, 7 d, 30 d and all.

```mermaid
flowchart LR
  LOG[("S3 log/ (site bucket)")] -- "LIST, GET (SSO)" --> RAW[("data/raw/")]
  MAP[("S3 map/&lt;gen&gt;/ meta.json, relations.json, docpaths/")] -- "GET once" --> MC[("data/map/&lt;gen&gt;/")]
  RAW --> B["build: normalize, H2 heat, lift, windows"]
  MC --> B
  B --> EX[("data/exports/&lt;gen&gt;/&lt;window&gt;/<br/>summary, topics, regions, queries; footprints/")]
  EX --> R["report: data/reports/&lt;gen&gt;.html"]
```

## Owner data rules

- The data folder (default `~/pdf-rag-owner`, or `--data`, or `OWNERLOG_DATA`) holds query
  text, client keys and request ids. The tool refuses a folder inside a git work tree. Folders
  are mode 700, files mode 600.
- S3 access is read only: `ListObjectsV2` and `GetObject` on `log/` and `map/<gen>/`.
- The commands print counts only. Open the report in a browser; never publish it or copy it
  into a repo.
- Tests use synthetic records only.

## Use

```bash
cd ownerlog
python3 -m venv .venv
.venv/bin/pip install -e ../mapbuild -e '.[dev]'
.venv/bin/pytest -q

aws sso login --profile pdf-rag          # when the SSO session has expired
.venv/bin/ownerlog run                   # sync + build + report
open ~/pdf-rag-owner/reports/g1.html
```

| Command | What it does |
|---|---|
| `sync` | Lists the new day folders of `log/anonymous/` and `log/account/` and copies the new records to `raw/`. The first run lists everything; later runs list from the day before the previous run up to today (late records). Copies the map files of each new map generation once and checks the doc paths against `relations.json`. |
| `build` | Reads `raw/`, joins each hit to (x, y, topic) through the doc paths, and writes the exports. `--include-owner` counts the owner's own searches in the heat (default: left out). `--asof` sets the end of the windows. |
| `report` | One HTML file per map generation from the exports. No script, no external resource. |
| `run` | All three. |
| `serve` | V1: serves `exports/` (JSON, GET only) on 127.0.0.1:8766 for the `web/` dev server. No raw record, no CORS header. |

## V1: the owner map view (dev build only)

```bash
.venv/bin/ownerlog serve                 # terminal 1 (loopback only)
cd ../web && npm run dev                 # terminal 2; then open http://127.0.0.1:5175/owner
```

The dev server proxies `/owner-data/*` to `ownerlog serve` (`OWNERLOG_URL` changes the target).
The map needs the public map files in `web/public-data/map` (web/README.md). The page shows
the window (24 h, 7 d, 30 d, all), the color mode (lift or absolute share), a minimum of sessions
per topic, a country filter (and a Countries tab), the query list (a click shows the footprint of the query's latest search on the map),
the topics (a click moves the map to the topic) and the regions. The production build has no
owner route: `import.meta.env.DEV` removes it at build time, and an e2e test checks that `/owner`
is "Page not found" there.

## Rules in the numbers

- A query counts once per session per window: session = client key + UTC day (the anonymous
  key changes each day).
- H2: the hits of a query are reduced to distinct pages at their best rank; page r gets
  (1/r) / H_n, so each query counts 1. Weight on a page that is not on the map counts as "not
  on the map".
- Lift = the topic's share of the heat / its share of the pages.
- Country (`country` in the log record since 2026-12-17 18:55 UTC, ISO 3166-1 alpha-2):
  `<window>/countries.json` gives per country the searches and sessions under the same rules
  (once per session and query, the owner's searches left out) and all searches. Null, absent
  (older records) or a bad value is `unknown`. `<window>/country/<CC>/` holds the summary,
  topics, regions and queries of one country: the country filter of the `/owner` view.

## Not in V0

Vectors, query clusters and gaps (V2), the site route (V3). The
build reads all of `raw/` each time; at about 100× today's volume it needs a per-day cache
(plan §7).
