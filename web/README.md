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

## Page-type add-on (plan page-type-v1 §6)

Three kinds in a generation's `relations.json` (written by `mapbuild pagetype-relations`):
`pagetypes` (CMPT v1, a `u16` field per page index), `pagescores` (CMPS v1, 12 score bytes
per page index) and `names` (`names.json`, cmnames v1). Without them the map works as before.

- **Version.** The entries' `type_version` and `names.json` `page_type_version` must be 1.
  Another value turns the whole add-on off (no names, filter or scores) and logs one warning.
- **Shard size.** Each sharded entry has `pages_per_shard` (g1: CMPT 65,536, CMPS 4,096; t0:
  256 and 128). The web reads it from the manifest; it is not fixed in the code.
- **Lazy loading (gate G2).** `names.json` loads with `relations.json`. The first view loads
  no CMPT and no CMPS shard.
  - All CMPT shards load only when `pt=` is set or the **Page type** section of the Topics
    panel is open.
  - A selected page loads one CMPT shard and one CMPS shard for its card.
  - The names layer is added only after the first view's tiles have loaded (deck.gl
    `onViewportLoad`). Its first draw builds the font atlas and the text shaders on the main
    thread; before the tiles, that work delayed them by about 0.5 s on g1 (software WebGL).
- **Names.** Region names at the region centers of `names.json` when zoomed out (zoom < 2);
  topic names at the topic centers of `meta.json` when zoomed in.
  - A name is subject terms only. A dot in the colour of the page type (`types[].color`)
    comes before the name of an area with a `type`: the first type of "code / tables"; the
    figure kinds (plots, circuits / diagrams, photos / figures) take the colour of figure.
    A subject area (type null) has no dot. The chips of the Page type section show the same
    colours.
  - The names grow with the zoom (the size doubles per zoom step): regions 12 px at zoom 0,
    10–20 px; topics 12 px at zoom 2, 12–18 px.
  - Only the names in the view are placed. An identical name shows once, on the largest
    area in the view. A name that overlaps a larger one is left out (measured text width at
    the current size, with a gap of half the size).
  - Colours follow the system scheme, as `tokens.css`: `--text` with a `--bg-sunk` halo.
  - The hover label and the card's "Topic:" line give the name and the type in words.
- **Filter.** One chip per primary type (1-7, with its page count) and the flags "equations"
  and "bad text layer". Any chosen type (OR) and any chosen flag (OR); when both groups have
  a choice, both must pass. With the topic filter, both filters must pass. A page that fails
  is drawn faint, never removed. Nothing fades until the CMPT shards are loaded. URL:
  `pt=<codes>`, a comma list of type codes and `f<bit>` flags (`pt=4,5,f11`).
- **Card.** "Page type: … · flags: …". **Show scores** opens a table of the 12 scores
  (byte / 255) in the `names.json` `score_order`, with the primary type and the flags marked
  in text. The table is tall (it covers the selected dot on a small map), so it shows on
  request; the choice stays for the next selection. The CMPS shard loads at selection.
- **t0.** `dev/make_t0_pagetype.py` wrote the t0 add-on files with the mapbuild encoders
  (synthetic data; page 489 is code with the flags tables and bad text layer).
  `names.json` is in `.prettierignore`: its entry in `relations.json` holds its sha256.

## The live broker (P5 step 5d)

```mermaid
flowchart LR
  UI["SearchPage, PageView"] --> Q["queries.ts (TanStack)"]
  Q --> C["client.ts: Authorization header,<br/>ApiFailure (code, limit, reset_at, Retry-After)"]
  C --> J["jobs.ts settle(): 200 → body;<br/>202 → GET /api/jobs/{id} every 1 s, 120 s cap"]
  A["auth/AuthProvider + oidc.ts (lazy chunk)"] -- "access token (token.ts)" --> C
  IMG["RetryImage"] -- "&lt;img&gt; /api/page → 302; on error pageProbe()" --> C
```

- **Jobs.** `POST /api/search` and `GET /api/overlay/...` answer 200, or 202 `JobAccepted`
  after 12 s; the client polls `GET /api/jobs/{job_id}` every second (a larger Retry-After
  wins). A new query aborts the old poll (TanStack Query's signal). The client stops after
  120 s ("The search takes longer than usual"). The broker has **no cancel route**: a job
  that the client leaves still runs and still counts; the worker drops jobs older than 120 s.
  "Waiting in the queue…" shows while the job is `queued`.
- **Errors** (`search/messages.ts`): `unauthorized` → "Your sign-in has expired" (never a
  silent anonymous retry); `quota_exceeded` → the limit and the reset time in local time;
  `home_offline` → "Search is offline right now. The map still works."; `busy` → try again
  (no automatic retry: only network faults are retried, a refused or failed job is not).
- **Sign-in** (`src/auth/`): oidc-client-ts, authorization code + PKCE, public client.
  `VITE_AUTH_ISSUER`, `VITE_AUTH_CLIENT_ID`, `VITE_AUTH_LOGIN_URL` at build time; empty =
  no sign-in. The callback is `/` (the query page): the provider finishes the sign-in and
  returns to the saved path. The broker accepts the **access** token only. The user (with
  the refresh token, 12 h) is in this tab's sessionStorage; access tokens (15 min) renew
  from the refresh token. Sign-out revokes the refresh token and goes through Cognito's
  `/logout`. Dev sign-in works only on **http://localhost:5175/** (the registered dev
  callback), not on 127.0.0.1.
- **Status line** from `GET /api/health`: tier, searches used of the limit, the reset time;
  page views only above 80 % of their limit; "offline". Nothing when the route does not
  answer (the dev server has no `/api/health`).
- **Depth (P5 step 5b):** `Results` 5 / 10 / 25 / 50 / 100 (`top_k`, URL `k`; contract
  draft 6). The map numbers marks 1–10; deeper hits get a small plain mark (hover and click
  still work), and the active hit always shows its number. The response gives
  `visual_depth`, the pages that the visual side ranked (server-search: at most 200 on the
  split path, 20 on the single-instance path). When a fusion search has more hits than
  that, one line above the list says that the text match ranks the other results.
- **Page images** load through `src/api/pageSlots.ts`: at most **6 page requests at once**
  per tab (the page view's large image first), and at most **one start every 500 ms**. The
  page route allows 4 requests/s site-wide (burst 8; API limits v2, plan api-limits-v2 §6):
  one tab uses half, so two people at once still fit, and a faster start only collects 429s
  (v1 live check 2026-12-16: 166 refused against 56 served, at the same speed). A new page
  holds its request for up to 2 s (the broker's `PAGE_WAIT_S`), so about 5 are in flight at
  2 starts/s. Each such request holds one broker Lambda execution (release check of
  web-v0.3.0: a depth-100 grid throttled the API). An image waits for a slot, loads with
  `fetch` (302 → the immutable `/pages/...` copy), and frees the slot when the request ends,
  also when the thumbnail scrolled away first. The `<img>` then shows the final URL from the
  browser cache. A failed load shows the reason with a **Retry** button, never a broken
  image; a 503 with Retry-After or API Gateway's 429 is tried again after a delay. The fetch
  sends no token (as the `<img>` before), so a signed-in person's page views still count on
  the anonymous key (10,000 a day).
- **Cached copies first** (plan page-direct-v1): the first try of each image loads the
  immutable copy `/pages/<doc>/<page>/<w>.png` straight from CloudFront, with no slot, no
  pacing and no broker call (`pageCopyUrl`, `pageCopyFetch` in `src/api/client.ts`). Only when
  there is no copy yet (403 from S3 behind CloudFront, 404, any other status, a network fault
  or a non-image body) does the image take a slot and use `/api/page/...` as above. Cached
  views do not count against the daily page quota. Retries use the broker path.
- **API Gateway's 429** (`{"message":"Too Many Requests"}`, no `error.code`) is the client
  code `throttled`. The route limits are site-wide (search 1 per 10 s, page and job polls
  about 1/s, health 1 per 5 s), so the client waits instead of failing: a search retries
  after about 4 s and 8 s (past the 10 s window; it used no quota), then shows "The search
  service is busy. Try again in a few seconds." in the status style; a job poll waits 1–2 s
  until the 120 s job cap; a page image retries a busy answer (429, or 503 while the copy is
  made) for up to 60 s; the status line keeps its last value. Never shown as "daily limit
  used": the broker's `429 quota_exceeded` is unchanged.
- **The WAF's 429 `rate_limited`** (plan waf-rate-limit-v1; contract draft 8, `x-edge-only`):
  the site's per-IP rate rules on `/api/*` answer `{"error":{"code":"rate_limited",...}}`
  with `Retry-After: 310` (the Pro plan allows only a 5-minute window). The block lasts while
  the address's requests of the last 5 minutes,
  the blocked ones too, are over the limit, so the tab then sends **no** `/api/` request
  until Retry-After has passed (`pauseApi`, `apiPauseLeft` in `src/api/client.ts`): a call
  in that time gets the same answer locally. A search is not retried and shows "You sent
  many requests in a short time. Try again in about N min." (seconds below 90 s), in the
  status style; a search waiting on a job stops with that text (the pause is longer than the
  120 s job cap); page images wait for the pause; the status line keeps its
  last value. `/pages/` and `/map/` are not covered, so cached page copies and the map
  still load; a 429 on a page copy never falls back to `/api/page`. Different from
  `throttled` (API Gateway, no code) and `quota_exceeded` (the broker's daily quota).
- The broker schemas (`JobAccepted`, `JobView`, `PageCopy`, `BrokerHealth`, the broker
  error codes) are `x-broker-only` in `openapi/search-v1.yaml` (draft 5).

## Link preview

Chat apps and social sites show a preview card for the site URL. They read the `og:` and
`twitter:` tags in `index.html` and fetch the image without sign-in.

- `public/og-1200x630.png`: a picture of the corpus map (one zoom level of the public
  tiles, the app's topic colours, a transparent background, no text). A picture holds no
  map data, so the dist scan passes. Some previews draw transparent pixels as black, some
  as white: the mid-lightness dots stay visible on both. Palette PNG, about 200 KB (some
  chat apps refuse a preview image above about 300 KB).
- Make it again when a new generation goes live (the shape of the map changes):

  ```
  uv run --python 3.12 --with pillow python -B dev/make_og_image.py --site https://<site domain>
  ```

- The tags need absolute URLs, so `index.html` names the site host.
  `tests/indexMeta.test.ts` fails if it differs from `pdf-rag:siteDomain` in
  `infra/cdk.json`. It also fails on a digit in the description, title or alt text: a count
  would go stale at the next generation.
- `public/favicon.svg`: five dots in topic colours (`img-src 'self'` allows it).
- The site sends `X-Robots-Tag: noindex, nofollow` (cdk.json `pdf-rag:noindex`). It keeps
  the site out of search indexes. It does not stop a crawler from fetching the page; the
  check after each deploy confirms the preview in each chat app.
- `public/robots.txt`: allows all paths except `/api/` (a crawler has no reason to call
  the search API, and its calls would count against the anonymous limits). Without the file,
  `/robots.txt` gave 403.

## Search terms (plan search-terms-v1)

No search is sent until the person accepts the search terms (`src/terms/`).

```mermaid
flowchart LR
  G["Gate panel<br/>(in place of the search form)"] -->|Accept| LS[("localStorage<br/>pdf-rag.terms = terms-v1")]
  H["GET /api/health<br/>terms_accepted"] -->|signed-in account accepted| F
  LS --> F[Search form]
  F -->|"POST /api/search<br/>{..., terms: terms-v1}"| API[Broker]
  API -.->|403 terms_required| G
```

- `terms.ts`: `TERMS_VERSION` and the store. If `localStorage` refuses, the acceptance holds
  for the tab only. `useTermsGate`: `accepted` when this browser stored the current version,
  or the signed-in account accepted it (`terms_accepted` in the health answer); `pending` while
  the health answer of a signed-in caller loads (no gate flash); else `gate`.
- `TermsText.tsx`: the reviewed text (short form on the gate, full form at `/terms`). A change
  of meaning needs a new version here and in the API's `TERMS_VERSIONS`.
- The search body carries `terms` when this browser accepted. A signed-in account that accepted
  in another browser sends none; the broker reads the account's record.
- A `?q=` link shows the gate first and runs after Accept. The map works before Accept.
- 403 `terms_required`: the web clears the stored version and shows the gate again.
- The notice under the search box: "All searches are logged and kept with no fixed deletion
  date." with a link to `/terms`.
- Tests: `tests/terms.test.tsx` (store, gate rules, signed-in cases, no counts in the text, no
  "90 days" in any web text); the "search terms gate" e2e (no search before Accept, keyboard,
  `/terms`, an older version, 403). The other e2e tests start with the terms accepted.

## Saved list (plan saved-list-v1)

People save pages so that they can find them again with no new search (`src/saved/`).

```mermaid
flowchart LR
  R["Result row · grid card ·<br/>page view · map card"] -->|Save / Saved| ST[("localStorage<br/>pdf-rag.saved")]
  PV["Page view"] -->|each view| ST
  ST --> SP["/saved"]
  SP -->|"Open: /page/doc/page<br/>(no search, no overlay)"| PV
  SP -->|Blob download| X["CSV · JSON · Markdown · RIS · BibTeX"]
  I["Import (JSON)"] --> ST
```

- `store.ts`: one localStorage value with the saved pages (at most 1,000) and the recently
  viewed pages (the last 50). Each edit sets `changed_at`; a removed page stays 30 days as a
  tombstone (`deleted: true`), so an import takes the newest change per page and a removed page
  does not come back. If localStorage refuses the write, the list holds for the tab only and
  `/saved` says so.
- `SaveToggle.tsx`: "Save" / "Save page", then "Saved" (`aria-pressed`). The map card uses the
  same state through its actions.
- `format.ts`: the exports, built in the browser. Links are `<origin>/page/<doc_id>/<page>`.
  A document is named by its title and its accession (from the PDF file name); there are no
  outside links. CSV cells that start with `= + - @` get a leading `'`.
- `importFile.ts`: the JSON export only (≤ 2 MB); each item is checked, a bad item is skipped.
- `/saved` fills a missing accession from the map's `docs.bin` (static, cached), only when one is
  missing. Thumbnails mount near the viewport (`LazyMount`) and use the normal page-image path.
- Tests: `tests/saved.test.ts` (store, merge, import checks, each export format); the "saved
  list" e2e (save in 4 places, open a saved page with no `/api/search` and no `/api/overlay`,
  export and import, a refused write).

## Return to the results

A return from a page view shows the same results at the same place, with no new search
(`src/search/returnTo.ts`).

```mermaid
flowchart LR
  R["Result row · grid card ·<br/>map card Open"] -->|"router state: back = full search URL"| PV["Page view"]
  R -->|"click: scrollY"| SS[("sessionStorage<br/>pdf-rag.return")]
  PV -->|"Back to results: back<br/>(a pasted link: /?q= only)"| S["Search page"]
  PV -->|browser Back| S
  S -->|"same query key"| C[("react-query cache<br/>9 min")]
  SS -->|"initialOffset, once"| L["Results virtualizer"]
```

- `back` keeps the depth, mode, view, selection and map view. The page view uses it only if it
  is a local search path (`/?…`).
- The scroll position goes to the virtualizer as its `initialOffset`: the virtualizer scrolls
  the window to that offset when it mounts, after the browser's own restore, so a `scrollTo`
  before it is undone. The browser's own restore stays on (`scrollRestoration` is not
  `manual`), so the browser Back keeps the place on the other pages too. The slot is
  for one search URL (without `mx`/`my`/`mz`) and is used once. Without storage there is no
  restore. The rows mount with estimated heights, so the position can move by up to one row.
- A return to cached results sends no `/api/health`: the status line refetches only after a
  search that ends on the open page, and its answer is fresh for 60 s.
- Tests: `tests/returnTo.test.ts`; the "return to the results" e2e (both ways back, list and
  grid: 0 `/api/search`, 0 `/api/health`, the clicked result in view; a pasted link; the
  browser Back on `/saved` after a return).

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
- 5d in `e2e/mocked.spec.ts`: 202 polling, a new query stops the old polls, a failed job,
  quota / offline messages, the status line and the logging notice (with the link to `/terms`), an overlay job, the
  depth control, the image placeholder with Retry, and the sign-in against a mocked Cognito
  (discovery, authorize with PKCE, token, the Bearer header, a 401, revoke and logout).
  The e2e build has test `VITE_AUTH_*` values (`playwright.config.ts`).
- `e2e/live.spec.ts` (local): one benchmark query end to end; checks that no search
  response in the browser has `internal`.

## Layout

```
dev/        brokerProxy.ts (+ test)       the dev stand-in for the broker
src/app/    App (routes), Layout, tokens.css (light + dark from the system setting)
src/api/    schema.gen.ts (generated), types, client (fetch + errors), jobs (202 + poll),
            queries (TanStack)
src/auth/   config (VITE_AUTH_*), token holder, AuthProvider, AccountMenu, oidc.ts (lazy)
src/search/ SearchPage, SearchBox, HitRow, StatusLine, depth, messages,
            URL state (?q, ?mode, ?k)
src/terms/  terms (version, store), useTermsGate, TermsGate, TermsPage (/terms), TermsText
src/overlay PageView (/page/:docId/:page?rid=&q=), OverlayCanvas, decode
src/map/    formats.ts (CMTL / CMPG / CMDC readers), m7formats.ts (CMEG / CMDU / CMDG / CMDP,
            topic graph, CMPT / CMPS), data.ts (fetches, generation rule, relations.json,
            names.json), selection.ts, topicFilter.ts, pageTypeFilter.ts, labels.ts,
            TopicsPanel, SelectionCard,
            MapPane, MapView (deck.gl), marks.ts, view.ts, colors.ts
dev/        mapStatic.ts (+ test): /map/* for dev and preview; make_t0_pagetype.py (t0 add-on)
            make_og_image.py (public/og-1200x630.png from the public tiles)
public/     og-1200x630.png (link preview), favicon.svg, robots.txt: copied to the dist root
tests/      Vitest (jsdom for components)
e2e/        Playwright specs + fixtures
```

Routes: `/` (search list + map pane side by side; view in the URL as `?mx&my&mz`), `/page/:docId/:page`, `/terms`, and a
plain "Page not found." for anything else. Dev builds only: `/owner`, the owner query-log view
(plan owner-query-log-v1 V1, `src/owner/`); its data comes from `ownerlog serve` through the dev
proxy `/owner-data/*` (`ownerlog/README.md`). The production build has no owner route
(`import.meta.env.DEV` is false at build time; an e2e test checks it). The site owner route is V3 (P5).
