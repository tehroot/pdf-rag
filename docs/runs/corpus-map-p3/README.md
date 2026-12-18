# Corpus map P3: web/ (run doc, in progress)

Worker B, branch `corpus-map/p3-web` (from d492c87). Plan: corpus map §5, §6 (P3).
App doc: [../../../web/README.md](../../../web/README.md).

| Gate item (§6) | State |
|---|---|
| Vitest passes | PASS (Mac): 45 tests: overlay decode, components, dev proxy, fixtures vs the YAML, map readers, map logic, map file server |
| Playwright passes, mocked API (CI) | PASS (Mac, Chromium): 10 tests, under the production CSP |
| Playwright passes against the local stack | PASS (2026-12-15): `npm run e2e:live`, 1/1 (section 2) |
| The user tries it | DONE for search + page + overlay (2026-12-15); the map view again with `g1` |
| Map view, L4 marks, M6 click | PASS on the synthetic generation `t0` (§1c); OPEN on the real `g1` |

## 1. What exists

- Search view (`/`, URL state `?q`, `?mode`), result list with page thumbnails
  (`GET /api/page?w=256`), weak-match note, fallback note for `visual_unavailable`.
- Page view (`/page/:docId/:page?rid=&q=`): the page at 1024 px, the overlay from
  `GET /api/overlay` as a canvas (one pixel per square, bilinear up-scale by the browser),
  opacity slider, messages for an expired or missing highlight, previous / next page.
  Without `rid` (for example a page opened from the map later), no overlay call.
- Dev proxy `web/dev/brokerProxy.ts`: the broker stand-in (`PublicSearchRequest` in,
  `request_id` + `deadline_ms` added, `internal` removed from every response).
- Contract: `PublicSearchRequest` added to `openapi/search-v1.yaml` (draft 3, Q1);
  the Java `ContractTest` checks it too.

## 1b. Map format readers (before g1)

`web/src/map/formats.ts` reads the CMTL tiles, the CMPG page shards and `docs.bin` (plan
§4.1, worker A). The fixtures in `web/tests/fixtures/map/` were written by worker A's own
encoders (`mapbuild/formats.py`, run read only with `python -B` from its venv; script in
[scripts/make_map_fixtures.py](scripts/make_map_fixtures.py)); `expected.json` holds the
INPUTS (six pages with real `UuidV5.forPage` keys). The readers decode them back to the
inputs: positions within one tile cell, topics, page indices, the page table (shard size
4,096 and 4), the accessions (also "no accession"). So the byte layout is proven on both
sides. The map view itself waits for the `g1` publish set.

## 1c. Map view on a synthetic generation (before g1)

- `t0`: 600 pages of 40 documents in 8 topics, written with worker A's encoders
  ([scripts/make_map_generation.py](scripts/make_map_generation.py)); zmax 3, 54 tiles.
  The three fixture hit pages have fixed places, so the e2e can check the marks.
- Map pane beside the list in `/`: dots by topic (hit topics stay, others fade), numbered
  marks from the response, fit to the marks, list ↔ map hover, a mark opens its hit with
  `rid`, a dot opens its page through the page table without `rid` (M6), the view in the URL.
- Generation rule (coordinator, from the site design): `/map/current.json` before a search,
  the response's `map_generation` after it; marks only when they agree (L3). Plain GETs
  only (pre-gzipped `.bin` files in production; no Range).
- CSP: `web/csp.txt` is strict (`script-src 'self'`, `style-src 'self'`, no `blob:`, no
  workers); the mocked e2e runs the build under it with 0 violations and proves the policy
  is active. Topic outlines for the hit topics (L4) are a fade of the other topics in this
  version, not drawn outlines.
- The map pane loads lazily: the search page is 302 KB of JS, the map chunk 969 KB.

## 2. Live run against the local stack

**What.** server-search from this branch in one temporary unit `p3-search-dev` on the
C240 (root because the page PNGs are root 0600; `MemoryMax=4G`, `-Xmx2g`, bind
127.0.0.1:8085, Qdrant read only), an ssh tunnel from the Mac, `npm run e2e:live`, then
the user tries the app at http://127.0.0.1:5175. The unit stops at the end of the work
block.

**Commands.** [scripts/dev-server.sh](scripts/dev-server.sh) and `web/README.md`.

**State.** The first start was refused by this session's permission check: the go came
through the coordinator session. The user then gave the go in this session, and the run
took place on 2026-12-15.

**Results.**

- Unit `p3-search-dev` active; healthz 200 on the host and through the tunnel (`ready`,
  tomoro @ bf790bd, bge-small-en-v1.5, `map_generation` null: no `/tank/map` yet).
- `npm run e2e:live`: 1/1 pass. One benchmark query; the search response in the browser
  has no `internal` and has a `request_id`; a hit with a thumbnail opens its page; the
  overlay canvas draws.
- Through the dev proxy (`/api/search`, "Kalman filter for inertial navigation error
  estimation"): `fusion`, 5 hits, accessions `AD0851052`, `ADA117090`, `AD0851052`,
  `ADA462963`, `AD0674526`; `total_ms` 923; no `internal`.
- Effect on the host: reads only. At the end of the work block (after the user tried the
  app): unit stopped, no java process and no `p3-*` unit left, port 8085 closed, the four
  containers have the same ids as before.

## 2b. UI feedback round 1 (2026-12-16, branch web/ui-feedback-1)

From the user after trying the app; reviewed by the coordinator.

| Item | Change |
|---|---|
| Highlight too weak | Overlay ramp orange → red → dark crimson (darker = stronger), alpha 120–235 (was 40–210), `mix-blend-mode: multiply` (the paper takes the color, the text stays black), default opacity 85 %. Outline of the top squares tried and dropped (single boxes looked like render errors). Map: hit-topic dots 3.5 px at full alpha, other topics alpha 35; solid blue marks with white numbers. Before/after screenshots went to the coordinator. |
| Grid and list views | `?view=list\|grid` (list default), native radio control (arrow keys), grid cards (thumbnail, name, page, match label from `confidence`; no raw RRF score), virtualized with a window virtualizer (grid by rows), lazy thumbnails, `aria-setsize` / `aria-posinset`. Depth-100 test fixture `web/e2e/fixtures/search-100.json` (in the contract check since draft 6, P5 5b). |
| Map width fixed | Drag handle between the results and the map (keys, double click to reset; ratio in localStorage), "Expand map" to the full width (`?map=full`, Escape returns). |
| Content used only part of a wide window | The 1,600 px limit on `main` is removed; the search page uses the full width. |
| Empty thumbnails | The dev unit has 2 page slots; a result list asks for 5 thumbnails at once, so 3 got 503 busy. Images now retry after 1, 2, 4, 8 s (P5 page fills answer 503 + Retry-After too). Server side: `server-search/page-slot-wait` (separate branch) waits up to 2.5 s for a slot. |

Dev view on the real `g1` (user's go): the publish set copied read only to
`web/public-data/map/` (git-ignored; never `lookup.bin`), and the dev unit restarted with a
PRIVATE map root `~/p3-dev/map` (symlink `g1` → `/tank/map/g1` + its own `current`);
`/tank/map/current` untouched. `server-search` loaded the real `lookup.bin` (934,834
entries, 41 ms); real searches return `map` for every hit (closes the P2 gate item with
real data).

Checks: Vitest 51, mocked e2e 13 (all under the production CSP), tsc, oxlint, Prettier.

## 2c. M7 step 1: map selection (2026-12-16, branch web/m7-selection)

Design accepted by the coordinator (plan §4.5; the kind-2 data gap → a `docpaths/` file
from worker A). Step 1 needs no new data: a click on a dot selects (ring + card with the
accession from `docs.bin` and the topic terms, "no text" when empty), Enter / double click /
**Open page** opens; a search mark selects its hit; hover shows the topic; Escape clears.
This changes M6 ("click opens"). Checks: Vitest 55, mocked e2e 14 (under the CSP).

## 2d. M7 step 2 (document paths) and step 1b (topics filter), 2026-12-16

- Readers for worker A's final M7 formats (plan §4.5.1): CMEG, CMDU, CMDG, CMDP and the
  topic graph JSON; all four golden vectors decode exactly. The synthetic `t0` got all M7
  files from worker A's encoders ([scripts/make_map_generation.py](scripts/make_map_generation.py));
  the old `t0` files stay byte-identical. `relations.json` follows the real cmrelations v1
  shape; a kind counts only for a known format and version.
- Step 2: the selected document's path (one shard GET). Dev view: the real g1 M7 files
  copied read only into `web/public-data/map/g1/` (not `lookup.bin`, `m7.json`, reports).
- Step 1b: the topics filter (words, all-words switch, region, checkboxes; URL `tq`, `tand`,
  `treg`, `topics`). A bug found by the e2e and fixed: an empty `topics=` was read as topic 0.
- Also fixed: a second Escape right after the first read stale URL params (the handler now
  reads the URL at key time); two e2e timing races (lazy map chunk and software WebGL under
  5 workers).
- Key switch S4/S5 (worker D, 22:17–22:22): the dev unit restarted with the read-only key;
  check after: healthz ready, `map_generation` g1, search, page image and overlay all OK.
- Checks: Vitest 76, mocked e2e 17 (3 runs in a row green), tsc, oxlint.

## 2e. M7 step 3: relations (2026-12-16)

- Kinds 1 (page edges), D (related documents), 3 (topic graph), the CMDU identical pages and
  the Relations panel; document focus. Lines only for the selection, among the hits, or (kind
  3) at low zoom; kind 1 at most 200 lines.
- Data gap 2 found: no public page index → position map; CMPO `positions/` accepted and built
  by worker A (229 shards, 7.48 MB for g1). The reader passes the golden vector of plan §4.5.1.
  Without `positions` in relations.json, `positionOf` uses the chain page shard → `docpaths`.
- Real g1, hit 1 of a Kalman query (10 edges, 10 related documents, a 160-page path), time from
  the search response to all relation layers:

  | Build | positions/ | Map requests | MB | Time |
  |---|---|---|---|---|
  | dev | no (chain) | 36 | 1.2–3.0 | about 10 s |
  | dev | yes | 32 | 1.2–2.7 | 7.4–9.2 s |
  | production build, after the parallel loads | yes | 32 | 0.6–1.5 | 5.7–8.9 s |

  The bytes are small; the time is in the request queue, with the tile requests on the same
  HTTP/1.1 local server (6 connections per host). This is not measured on CloudFront (HTTP/2).
- The four relation blocks and the related documents' shards now load in parallel, not one
  after the other.
- The long path was drawn on top and hid the other lines; it is now a thin line under them.
- The dev map server sends relations.json with `no-cache` (a mutable manifest), like
  current.json.
- Found by the e2e: one docpaths shard was fetched twice (two caches); now one shared loader.
- e2e: 3 workers (2 on CI) and a 10 s expect timeout: the map tests render WebGL in software.
- Checks: Vitest 81, mocked e2e 21 (repeated runs green), tsc, oxlint, Prettier.

## 2f. P5 step 5d: the UI for the live broker (2026-12-16, branch web/p5-live-api)

- Design accepted by the coordinator and the user (scratchpad design, Q1–Q6). Contract:
  draft 5 from `origin/infra/p5-api` (PR #8; worker C's `JobAccepted`, `JobView`,
  `PageCopy`, `BrokerHealth`), copied byte for byte, so the merge of #8 is clean. Also
  #8's `server-search` `ContractTest` (it skips the `x-broker-only` error codes); without it
  the Java contract test fails on draft 5. server-search tests: 54 run, 0 failed.
- Seen once: `core` `ColPaliPipelineSplitTest.pooledWriteOff_ingestNeverCallsPooled` got a
  WireMock 404 in a full `-am` run; 3 reruns pass. Not related to this change (no core code).
- Built: 202 + job polling (1 s, 120 s cap, abort on a new query), one message per broker
  error, Cognito sign-in (oidc-client-ts 3.5.0, lazy chunk 17 KB gzip; one dependency,
  jwt-decode), the status line from `/api/health`, the logging notice, the depth control
  (max 10 until 5b), an image placeholder with the reason and Retry.
- Decisions for v1: page images stay `<img>` (Option A; signed-in page views count on the
  anonymous key); Option B (fetch with the token, cacheable `/pages/*`) is a later
  improvement. No cancel route: a job the client leaves still runs and counts.
- Notice text (plan v2 §8 Q5 default): "Searches are logged. Anonymous searches are kept
  for 90 days; signed-in searches are kept with the account."
- Checks: Vitest 105, mocked e2e 30 (three runs green, under the CSP), tsc, oxlint,
  Prettier, the dist scan. Dev stack: `top_k` 10 sent, 10 marks, no failed image.
- Not tested: a sign-in against the real Cognito (needs a person; dev callback
  `http://localhost:5175/`) and the live broker (home worker offline at the time).

## 3. Notes for P5 (no P3 change)

- **Bind a request_id to its client.** The broker should accept an overlay request only
  from the client (session or key) that made the search. Otherwise a shared
  `/page/…?rid=` URL lets another person fetch overlays for someone else's query for
  10 minutes. server-search cannot check this; the broker can.
- The dev proxy's 20 s deadline imitates the broker's low-capacity deadline
  (public-search §4.4); production takes the broker's value.

## 4. Decisions in this phase

| # | Decision | Source |
|---|---|---|
| Q1 | `PublicSearchRequest` in the contract; the broker and the dev proxy add `request_id` + `deadline_ms` | coordinator, 2026-12-15 |
| Q2 | TypeScript 5.9.3 (openapi-typescript needs the TS 5 API); reason in `web/README.md` | coordinator, 2026-12-15 |
| — | Node ≥ 22.22: react-router 8.5, jsdom 31 and undici need it; the user's nvm default (22.17) is older, so local work uses the Homebrew Node 26 | worker B |
| — | The map pane goes into `/`, beside the list (L4) | coordinator, 2026-12-15 |
