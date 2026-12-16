# web/: public search front end (corpus map P3)

React 19 + TypeScript (strict) + Vite. The search view, the result list with page
thumbnails, and the page view with the page patch overlay (O1e). The map view joins
after worker A publishes the `g1` map files (plan §4.1). Plan:
[../docs/plans/corpus-map-heatmap-v1.md](../docs/plans/corpus-map-heatmap-v1.md) §5.

```mermaid
flowchart LR
  B["browser"] -- "/api/search, /api/page, /api/overlay" --> P["dev/brokerProxy.ts<br/>(vite dev only; imitates the broker)"]
  P -- "/v1/* + request_id, deadline_ms;<br/>removes `internal`" --> T["ssh tunnel 127.0.0.1:8085"] --> S["server-search (C240)"]
  Y["../openapi/search-v1.yaml"] -- "npm run gen:api" --> G["src/api/schema.gen.ts (git-ignored)"] --> B
```

## Commands

Node ≥ 22.22 (`.nvmrc`). On the user's Mac the nvm default is older; the Homebrew Node
(`/opt/homebrew/bin`, 26.x) meets the floor.

| Command                                       | What                                                                    |
| --------------------------------------------- | ----------------------------------------------------------------------- |
| `npm ci`                                      | install                                                                 |
| `npm run dev`                                 | dev server at http://127.0.0.1:5175 (needs the tunnel below for data)   |
| `npm run build`                               | `gen:api` → `tsc -b` → `vite build`                                     |
| `npm run typecheck` / `lint` / `format:check` | `tsc -b` / oxlint / Prettier                                            |
| `npm test`                                    | Vitest: overlay decode, components, the dev proxy, fixtures vs the YAML |
| `npm run e2e`                                 | Playwright against the built app with a **mocked** API (CI)             |
| `npm run e2e:live`                            | Playwright against the **real** stack (local only)                      |

`gen:api` runs before `dev`, `build`, `typecheck` and `test`. The generated types come
from the contract, so a contract change that breaks the app breaks the build (C1).

## Why TypeScript 5.9, not 7

The roman sky map app uses TypeScript 7.0. `openapi-typescript` 7.13 needs the
TypeScript 5 compiler API (peer `typescript ^5.x`); TypeScript 7 is the native port
without that API. The generated contract types are the drift check, so they decide.
Move to 7 when the generator supports it (decision Q2, 2026-12-15).

## Dev against the real stack

The browser uses the broker paths `/api/*`. In dev, `dev/brokerProxy.ts` stands in for
the broker:

- `POST /api/search` accepts only `PublicSearchRequest` (`query`, `kb`, `top_k`, `mode`),
  adds `request_id` (UUIDv7) and `deadline_ms`, and removes `internal` (the query
  vectors) from every response. The browser never gets them, also not in dev.
- `GET /api/page/…` and `GET /api/overlay/…` pass through; any other `/api` path is a
  404 with no body.
- It serves only this machine (loopback) and this app (Origin / Sec-Fetch-Site check).

The target is `SEARCH_API_PROXY` (default `http://127.0.0.1:8085`). server-search runs
on the C240 in a temporary unit under the user's LAN-run go (127.0.0.1:8085, 2 GB
heap, Qdrant read only); see
[../docs/runs/corpus-map-p3/README.md](../docs/runs/corpus-map-p3/README.md). The
tunnel from the Mac:

```bash
ssh -N -o BatchMode=yes -o HostKeyAlias=192.168.1.166 -o ExitOnForwardFailure=yes \
  -L 8085:127.0.0.1:8085 -J root@10.30.0.1 markcardish@10.40.0.167
```

## Map files

Same origin, the production layout (plan §4.1, M6): `/map/current.json` =
`{"generation": "g1"}` (no-cache) and `/map/<generation>/` with `meta.json`,
`tiles/index.json`, `tiles/{z}/{x}/{y}.bin`, `pages/{shard}.bin`, `docs.bin`.

- Which generation is drawn (L3): before a search, the one in `current.json`; after a
  search, the response's `map_generation` (its `meta.json` loads when it differs). Marks
  are drawn only when the response's generation is the drawn one, so marks and tiles agree.
- The map fetches whole files with plain GETs (tiles through deck.gl `TileLayer`
  `getTileData` → `fetch`, page shards, `meta.json`, `tiles/index.json`), never HTTP Range:
  in production the `.bin` files are stored pre-gzipped (`Content-Encoding: gzip`), and a
  range would address the compressed bytes.
- Only tiles listed in `tiles/index.json` are requested.
- Dev and preview serve `/map/*` from `MAP_DATA_DIR` (default `web/public-data/map`, a copy
  of a real publish set: never `lookup.bin`; git-ignored). Without it, they serve the
  SYNTHETIC generation `t0` of `e2e/fixtures/map` (600 pages, made with worker A's encoders:
  `docs/runs/corpus-map-p3/scripts/make_map_generation.py`).
- The map view (deck.gl `OrthographicView` + `TileLayer`) loads lazily, after the search
  page (deck.gl is about 1 MB of the bundle).

## Map selection (M7 step 1)

- A click on a dot SELECTS its page: an orange ring, and a card at the bottom left with
  "ACCESSION, page N" (page shard + `docs.bin`) and the topic terms ("no text" for a topic
  without terms). **Open page**, Enter on the focused map, or a double click opens the page
  (without `rid`). A click on a search mark selects its hit (its row stays marked); **Open**
  opens it with `rid`.
- Hover on a dot shows its topic terms.
- Escape clears the selection, then leaves the full map; a click on the empty map clears it.
- URL (U1): `sel=<page index>_<x>_<y>_<topic>` for a dot, `hit=<rank>` for a search mark.
- **Document path (kind 2):** with `docpaths` listed in the generation's `relations.json`,
  the selected page's (or hit's) document is drawn in page order as an orange line with end
  marks; the card says "Document: N pages on the map". One `docpaths/{xx}.bin` GET per
  document shard. `relations.json` 404 (or an unknown format version) = no relations.
- **Topics filter (step 1b):** the **Topics** button opens a panel over the map. Words match
  topics by term prefix (any word, or all words with the switch); a region adds its topics;
  a checkbox each drops a wrong match. The chosen topics keep their color with the hit topics
  of a search; the rest fade. A topic without terms ("no text") never matches a word but a
  region can choose it. URL: `tq`, `tand=1`, `treg`, `topics=<ids>`.
- **Relations (step 3):** the **Relations** button opens a panel over the map with the kinds
  that the generation's `relations.json` lists: Similar pages (CMEG, teal lines from the
  selected page to its 10 neighbors; 2 hops adds theirs, at most 200 lines), Same document
  (the path), Related documents (CMDG: their pages and centers in violet, crimson when they
  share identical pages), Topic links (the topic graph, only when the map is zoomed out;
  off by default). Minimum strength (similarity for kind 1, strength for D and 3), scope
  (all, the selected topic or region, the search hits). The card shows "N identical pages
  elsewhere" (CMDU) with **Show identical pages**, the top related documents, and **Focus
  this document** (its pages and its related documents' pages keep their color). URL: `rel`,
  `rmin`, `hops`, `scope`, `doc`, `dups`. Never all edges at once.
- Page positions by page index come from `positions/` (CMPO) when `relations.json` lists it,
  else from the chain page shard → `docpaths` shard. `relations.json` is a mutable manifest:
  fetched with revalidation, and new kinds can appear (unknown kinds are ignored).

## Content-Security-Policy

`csp.txt` (one line) is the CSP the built app needs; it is the source for the production
security headers. `vite preview` sends it, so the mocked e2e runs the built app under it
and fails on any violation (a test also proves that the policy is active):

```
default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self' https://cognito-idp.us-east-1.amazonaws.com https://auth.dtic.vampirevampirevampire.com; worker-src 'self'; font-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'
```

No inline script, no `eval`, no worker, no `blob:` or `data:` URL is needed (deck.gl draws
with WebGL on the page thread). The Cognito origins in `connect-src` are for the owner
sign-in (P5). `vite dev` cannot run under this CSP (its client uses inline scripts).

The Cognito dev callback is `http://localhost:5175/`; the dev server listens on
127.0.0.1:5175, which `localhost` reaches.

## Tests and fixtures

- `e2e/fixtures/*.json` are the mocked API bodies. `e2e/fixtures.test.ts` validates them
  against `../openapi/search-v1.yaml` (ajv, JSON Schema 2020-12).
- `e2e/mocked.spec.ts` (CI, under the production CSP): search → list → page → overlay pixels
  → opacity; error and expiry messages; no overlay call without a request id; unknown routes;
  the map before a search, numbered marks, list ↔ map hover, a mark opens its hit, a dot
  opens its page (M6), the generation follows the response (L3); the CSP is active.
- `tests/mapFormats.test.ts`: the map readers against fixtures that WORKER A's encoders
  (`mapbuild/formats.py`) wrote, so the byte layout is proven on both sides of P1/P3.
- `e2e/live.spec.ts` (local): one benchmark query end to end; checks that no search
  response in the browser has `internal`.

## Layout

```
dev/        brokerProxy.ts (+ test)       the dev stand-in for the broker
src/app/    App (routes), Layout, tokens.css (light + dark from the system setting)
src/api/    schema.gen.ts (generated), types, client (fetch + errors), queries (TanStack)
src/search/ SearchPage, SearchBox, HitRow, URL state (?q, ?mode)
src/overlay PageView (/page/:docId/:page?rid=&q=), OverlayCanvas, decode
src/map/    formats.ts (CMTL / CMPG / CMDC readers), m7formats.ts (CMEG / CMDU / CMDG / CMDP,
            topic graph), data.ts (fetches, generation rule, relations.json), selection.ts,
            topicFilter.ts, TopicsPanel, SelectionCard,
            MapPane, MapView (deck.gl), marks.ts, view.ts, colors.ts
dev/        mapStatic.ts (+ test): /map/* for dev and preview
tests/      Vitest (jsdom for components)
e2e/        Playwright specs + fixtures
```

Routes: `/` (search list + map pane side by side; view in the URL as `?mx&my&mz`), `/page/:docId/:page`, and a
plain "Page not found." for anything else. No owner routes (P5).
