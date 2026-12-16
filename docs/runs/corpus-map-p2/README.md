# Corpus map P2: server-search gate runs (2026-12-15)

Worker B, branch `corpus-map/p2-server-search`. Plan: corpus map §6 (P2 gate),
public-search §10 phase 1. Component doc:
[../../components/server-search.md](../../components/server-search.md).

| Gate item | Run | Result |
|---|---|---|
| `mvn test` passes | Mac, `mvn test` | PASS: core 335, server-search 44, 0 failures |
| No Qdrant write with a read-only key | (a) local Qdrant 1.19.2 on the Mac | PASS |
| A LAN search returns `map` and `map_generation` | (b) C240, 50 benchmark queries | PASS with a synthetic lookup `t0` (no real `g1` yet) |

## (a) Read-only key, local Qdrant (Mac)

**What.** A throwaway `qdrant/qdrant:v1.19.2` container on 127.0.0.1:16333 with a
random admin key (`QDRANT__SERVICE__API_KEY`) and a random read-only key
(`QDRANT__SERVICE__READ_ONLY_API_KEY`). The test `ReadOnlyQdrantIT` seeds two tiny
collections with the admin key, then runs every service with the read-only key.

**Why.** Gate item 2, before D12 (the key in production) is decided.

**Effect on data.** None outside the container. Production was not contacted. The
container and its anonymous volume were removed at exit; the image stays in the
Mac cache (coordinator decision).

**Commands.** [scripts/p2_ro_local.sh](scripts/p2_ro_local.sh).

**Results.** Tests run 2, failures 0, skipped 0.

- The read-only key gets HTTP 403 for upsert, delete by `doc_id` and create collection.
- With the read-only key: search (fusion, hit page 4), overlay (square 9 = 170 from
  the real stored rows: zero rows + 4 + 64 + 7 survive Cosine storage) and healthz
  (ready) work. The point count is unchanged.

## (b) LAN run on the C240

**What.** `server-search` from this branch, run next to the production stack in one
temporary unit `p2-search-lan` (root, `MemoryMax=4G`, Java `-Xmx2g`, bind
127.0.0.1:8085). One client, sequential: the route list, the 50 benchmark queries
(`/srv/pdf-corpus/ingest/recall/queries.txt`, `top_k` 5), overlays on the top 3 hit
pages with a page image per query, the page route, and a map swap test.

**Why.** Gate item 3, the live route list, and the overlay scale calibration (Q5).

**Effect on data and services.** Qdrant: reads only (`/points/search`,
`/points/query`, `/points` retrieve, `GET /collections`); about 127 cold reads of
`original` (about 1.6 MB each). Sidecar and llama-server: 50 query embeds each, plus
5 for the map test. The containers were not touched: names and ids before and after
are equal. Root is needed only because the page PNGs are root 0600. Files: only
under `~/p2-lan`; `app/` and the synthetic map were deleted after the run.

**Commands.** [scripts/run.sh](scripts/run.sh) (the unit), [scripts/bench.py](scripts/bench.py)
(the client). Start:
`sudo systemd-run --unit=p2-search-lan --collect -p MemoryMax=4G sh /home/markcardish/p2-lan/run.sh`.

**Settings.** As production (`COLPALI_PREFETCH_HNSW_EF` 128, oversampling 2.0, rerank
rescore false, `bge-small-en-v1.5`), plus `SEARCH_OVERLAY_SCALE_MIN` 0.0 and `_MAX`
1.2 for the calibration: an overlay value $u > 0$ decodes to
$s = 1.2\,(u - 1)/254$.

### Results

Logs: [logs/lan-bench-2026-12-15.log](logs/lan-bench-2026-12-15.log),
[logs/lan-results-2026-12-15.json](logs/lan-results-2026-12-15.json).

| Check | Result |
|---|---|
| healthz | 200, ready, models `TomoroAI/tomoro-colqwen3-embed-4b` @ bf790bd, `bge-small-en-v1.5` |
| Route list | 13 foreign paths (`/q/*`, `/mcp`, `/ingest/*`, `/kb`) → 404, 0 bytes; `GET /v1/search` → 405 |
| Searches | 50 / 50 → 200, all `fusion`, 5 hits each; query rows 14–20 (cap 64) |
| L1 page | 17 of 250 hits have `page` ≠ `page_start` |
| `page_image` | set on 149 of 250 hits; the 101 others are text hits with no page match and no map entry (see finding 1) |
| Change A on real data | a page that is not a hit page → 404 `not_found` |
| Overlays | 127 / 127 → 200; all passed the layout check (grids 30–41 × 30–41) |
| Page route | 200, PNG 512 px wide, `ETag` = SHA-256 of the bytes, `If-None-Match` → 304 with no body |
| Map (synthetic `t0`) | swap seen in healthz; `map_generation` = `t0`; 23 hits on the map, 2 "not on map" as planned, 0 mismatches |

Timings in `server-search` (ms):

| Stage | p50 | p95 |
|---|---|---|
| visual embed (CPU sidecar) | 558 | 607 |
| text embed | 25 | 38 |
| text search | 368 | 488 |
| visual search (Qdrant multistage) | 7,706 | 12,717 |
| total | 8,824 | 13,949 |
| overlay (client view) | 300 | 370 |

The visual Qdrant stage dominates (cold data). This is the public-search phase 0
capacity question, not a server-search cost.

### Overlay scale calibration (Q5)

Per overlay page, the word-token scores of the colored (inked) squares:

| Statistic over 127 pages | Value |
|---|---|
| median of the per-page p50 | 0.170 |
| median of the per-page p90 | 0.435 |
| per-page max: p05 / p50 / p95 / max | 0.680 / 0.789 / 0.874 / 0.931 |
| inked share of squares (median) | 0.47 |

Decision (coordinator, 2026-12-15): **`scale.min` = 0.45, `scale.max` = 0.88**,
now the config defaults. Provisional until the P3 visual check. Reason: With min at about the typical
page p90, a typical page colors about its top 10 % of inked squares, and context
bleed into the body text stays uncolored (the P0 check found it). With max at about
the p95 of the page maximum, most pages show their best square near full color, and
only about 5 % of pages clip. The provisional 0.30 / 0.90 colors between 10 % and
50 % of the inked squares of a typical page (0.30 is between its p50, 0.170, and its
p90, 0.435); the run stored only per-page percentiles, so the exact share is not
known. A visual check of the new values belongs in
P3 (`web/` overlay).

## Findings and decisions

1. **`page_image` was null for text hits without a map** (101 of 250 hits in this
   run): the mapper then set it only for a matched page or a map entry, although all
   of `dtic_archive` has a visual index. **Fixed after the run (coordinator
   decision):** `page_image` = `{doc_id, page}` whenever the KB has a visual index
   (`<kb>_pages` exists, cached 60 s); for a text hit, page = `page_start`. Not tied
   to the map: the map covers only the pages present at build time. No `stat` per
   hit; a missing file is the page route's 404. Tests: `PublicHitMapperTest`,
   `ServiceTest`; the read-only run (a) was repeated after the change: PASS.
2. **Deployment requirement: page PNGs are root 0600** (`/tank/page-images/dtic_archive`).
   A non-root `server-search` cannot read them. Before a deployment: a group-read
   ACL on `/tank/page-images`, or a container that runs as root with a read-only
   mount. No change now; a host permission change needs the user's go.
3. **`/healthz` is about 2 s with the sidecar down** (core `ColPaliClient` retry);
   with the sidecar up it is fast. No change.
4. **Host memory:** "free" fell from 16 GB to 3 GB during the window. Coordinator
   check at 18:44: no OOM in the kernel log, 146 GB available (the low "free" figure
   is page cache + ARC 24 GB), worker A's export unit at 268 MB. Qdrant swap: 0 kB.
   No action.
5. **Timings:** the cold visual multistage stage (p50 7.7 s, p95 12.7 s) is the
   public-search phase 0 capacity question (table above). No P2 change.

The read-only script (a) first used `curl --retry-connrefused`; a later run failed
its start probe because Docker Desktop's port proxy answers before Qdrant listens
(an empty reply, which that option does not repeat). It now uses
`--retry-all-errors`.
