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

## Tests and fixtures

- `e2e/fixtures/*.json` are the mocked API bodies. `e2e/fixtures.test.ts` validates them
  against `../openapi/search-v1.yaml` (ajv, JSON Schema 2020-12).
- `e2e/mocked.spec.ts` (CI): search → list → page → overlay pixels → opacity; error and
  expiry messages; no overlay call without a request id; unknown routes.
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
src/map/    formats.ts: readers of the CMTL tiles, CMPG page shards, CMDC docs.bin (plan §4.1)
tests/      Vitest (jsdom for components)
e2e/        Playwright specs + fixtures
```

Routes: `/` (search; the map pane joins here after `g1`), `/page/:docId/:page`, and a
plain "Page not found." for anything else. No owner routes (P5).
