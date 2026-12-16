# server-search (search-only home service)

The public search service at home: public-search v1 §3 and corpus map P2.
It is a separate Maven module. It has the search path of `core`, with no
MCP transport, no ingest route and no OpenAPI UI. The contract is
[`openapi/search-v1.yaml`](../../openapi/search-v1.yaml) (C1: the one source).

## 1. Components

```mermaid
flowchart TD
  subgraph SS["server-search (core + quarkus-rest-jackson)"]
    SR["POST /v1/search<br/>SearchResource"] --> LIM["RequestLimits + StrictJson<br/>(§3.3 caps, unknown fields refused)"]
    LIM --> SL1["search slots (SEARCH_SLOTS)"]
    SL1 --> FE["core FusionEngine.searchTraced<br/>[tap: row cap ≤ 64 after the visual embed]"]
    FE --> MAP["PublicHitMapper<br/>[L1 page, L2 map, allowlist]"]
    ML["MapLookupHolder [M5]<br/>/tank/map/current → g/lookup.bin"] --> MAP
    MAP --> OUT["SearchResponseInternal<br/>[L3 map_generation, internal.embedding]"]
    FE --> QC["QueryVectorCache [O1b]<br/>request_id → visual vectors + hit pages, 10 min"]
    OR["GET /v1/overlay/{rid}/{doc}/{page}"] --> QC
    QC --> SCOPE{"page = page of a hit?<br/>[change A]"}
    SCOPE -- no --> NF["404 not_found"]
    SCOPE -- yes --> SL2["page slots (SEARCH_PAGE_SLOTS)"]
    SL2 --> RV["core QdrantClient.retrieveMultivector<br/>[O1a, read only: POST /points with ids]"]
    RV --> PO["PatchOverlay + SmartResize + InkMask [O1c, O1d]"]
    PR["GET /v1/page/{doc}/{page}?w="] --> SL2
    SL2 --> IMG["ColPaliPipeline.getRenderedPage → scale → PNG, ETag SHA-256"]
    HR["GET /healthz"] --> HS["sidecar /healthz + Qdrant GET collection"]
  end
  BR["broker (P5)"] --> SR
  BR --> OR
  BR --> PR
  OUT -- "broker removes internal" --> PUB["public SearchResponse"]
```

## 2. Concept → component

| Concept | Component | Notes |
|---|---|---|
| Route list (T1) | `rest/*Resource` | 4 routes; any other path → 404, no body. `RouteListTest` checks the JAX-RS routes = the YAML operations. |
| Excluded beans | `application.properties` `quarkus.arc.exclude-types` | `IngestWorker`, `IngestTools`, `IngestService`, `QdrantBackend`, `FileFetcher`, directory/upload services and store, Open WebUI. A search bean that injects one fails the build. |
| Limits (§3.3) | `RequestLimits`, `StrictJson`, `PublicSearchService` | NFKC + whitespace collapse, 1–300 code points, `top_k` 1–100 (draft 6, P5 5b), `kb` allowlist, `mode` auto/text_only, no `filter`, ColPali rows ≤ 64, deadline, body 64 KB (HTTP layer 128 KB). |
| Query vectors (§11) | core `FusionEngine.searchTraced` → `SearchTrace` | `internal.embedding` (f16le base64) for the broker log. |
| Depth (P5 5b, v2 §2a) | core `ColPaliPipeline.searchPagesDetailed`, `SearchTrace.visualDepth` | the visual side ranks `min(2 × top_k, cap)` pages: cap 200 on the split path, 20 on the single-instance path, the split fallback and the open breaker; the prefetch takes at most 400 per pooled vector. `top_k` 5 and 10 do not change. `visual_depth` in the response = the pages ranked. Core defaults are 0 (no cap), so the MCP tools do not change. |
| L1 | core `SearchHit.page` | set by `RrfFusion`, `WeightedScoreFusion`, `colpali_only`. |
| L2, L3, M5 | `PublicHitMapper`, `map/MapLookup`, `map/MapLookupHolder` | lookup.bin v1 (plan §4.2), golden vector in `MapLookupTest`. A bad file or pointer keeps the old map live. |
| `page_image` | `PublicHitMapper`, `SearchState.visualIndex` | `{doc_id, page}` when the KB has a visual index (`<kb>_pages` exists, cached 60 s), also for a text hit with no page match (page = `page_start`). Not tied to the map, so pages ingested after a map build keep it. A missing file is the page route's 404. |
| O1 | `OverlayService`, `overlay/*` | layout skip, word rows only (last 10 rows out), ink mask < 0.02, fixed scale 0.45–0.88 (calibrated on the LAN run; provisional until the P3 visual check). |
| Page image | `PageService` | PNG (Q3), w ∈ {256, 512, 1024}, no up-scale, `ETag` = SHA-256 of the sent bytes (Q2). |
| Errors | `api/ErrorCode`, `rest/ErrorMappers` | fixed code + fixed message; no exception text, host or path goes out. |
| No Qdrant write | `ServiceTest.assertReadOnly` | after every service test: only GETs and the read POSTs (`/points/search`, `/points/query`, `/points` with `ids`). |

## 3. Configuration

| Env var | Key | Default |
|---|---|---|
| `SEARCH_BIND` | `quarkus.http.host` | `127.0.0.1` (LAN run: the LAB address, never `0.0.0.0`) |
| `SEARCH_PORT` | `quarkus.http.port` | `8085` |
| `SEARCH_PUBLIC_KBS` | `search.public.kbs` | `dtic_archive` (the first is the page-route KB) |
| `SEARCH_SLOTS` / `SEARCH_PAGE_SLOTS` | `search.limits.*-slots` | `2` / `2` |
| `SEARCH_PAGE_SLOT_WAIT_MS` | `search.page.slot-wait-ms` | `2500`: a page request waits this long for a free page slot, then 503 busy + `Retry-After` (a deadline, if given, shortens the wait) |
| `SEARCH_INDEX_GENERATION` | `search.index.generation` | `dev` (Q1) |
| `SEARCH_COLPALI_REVISION` | `search.models.visual.revision` | `bf790bd…` (the sidecar `/info` has no revision) |
| `SEARCH_MAP_ROOT` | `search.map.root` | `/tank/map` |
| `SEARCH_OVERLAY_SCALE_MIN` / `_MAX` | `search.overlay.scale-*` | `0.45` / `0.88` (LAN calibration, [run doc](../runs/corpus-map-p2/README.md); provisional until P3) |
| `SEARCH_QDRANT_API_KEY` | `ingest.qdrant.api-key` | falls back to `QDRANT_API_KEY` (D12: read-only JWT, after the user's go) |
| `INGEST_SEARCH_VISUAL_MAX_PAGES` / `_SINGLE` | `ingest.search.visual-max-pages`, `ingest.search.visual-max-pages-single` | `200` / `20` (depth, P5 5b; core default 0 = no cap) |
| `COLPALI_PREFETCH_MAX` | `ingest.colpali.prefetch-max` | `400` (core default 0 = no cap) |

The core variables (`QDRANT_URL`, `COLPALI_SIDECAR_URL`, `EMBED_BASE_URL`,
`EMBED_MODEL`, `INGEST_PAGE_STORE_ROOT`) keep their meaning. Like the compose
file, set `QDRANT_API_KEY`, `EMBED_API_KEY` and `OPEN_WEBUI_API_KEY` to one
space when they are empty: SmallRye refuses an empty value at start.

## 4. Tests

`mvn -pl server-search -am test`: plain JUnit 5 + WireMock, no `@QuarkusTest`.
`ContractTest` validates real bodies against the YAML (networknt
json-schema-validator, JSON Schema 2020-12). No test needs a running Qdrant.

## 5. Deployment requirement

The page PNGs under `/tank/page-images/dtic_archive` are `root` mode 0600 on the
C240. A non-root `server-search` cannot read them. Before a deployment: a group-read
ACL on `/tank/page-images`, or a container that runs as root with a read-only mount.
A host permission change needs the user's go.

**Chosen (P5 5b, 2026-12-16): the container.** `server-search/Dockerfile` (the same
two-stage layout as `server-http`, all four module POMs) and the compose overlay
`docker-compose.public.yml`:

```mermaid
flowchart LR
  W["search-worker (5c, systemd)"] -- "127.0.0.1:8085" --> SS["pdf-rag-server-search<br/>(container, root, 2 GB heap, 4 GB limit)"]
  SS -- "read-only key" --> Q[("qdrant :6333")]
  SS -- "read-only key, split, ef from .env" --> PQ[("qdrant-pooled :6333")]
  SS --> SC["colpali-server :8090"]
  SS --> LL["llama-server :8081"]
  SS -- "ro mount" --> PI[("page PNGs (PAGE_IMAGES_DIR)")]
  SS -- "ro mount, follows current" --> MAP[("/tank/map")]
```

| Setting | Value | Why |
|---|---|---|
| port | `127.0.0.1:8085` on the host (inside: `0.0.0.0:8085`) | only the local search-worker and ssh tunnels reach it |
| Qdrant key | `SEARCH_QDRANT_API_KEY` = the read-only key; `QDRANT_API_KEY` = a single space | a write gets 403; the full key never reaches the service |
| visual settings | `QDRANT_POOLED_URL`, `INGEST_COLPALI_SPLIT_QUERY`, `INGEST_COLPALI_PREFETCH_HNSW_EF` (from `COLPALI_PREFETCH_HNSW_EF`), oversampling, rescore | the same visual query as `pdf-rag-http`; the property is named directly |
| map | `/tank/map` read-only, `SEARCH_MAP_ROOT=/tank/map` | the service reads the `current` pointer itself (30 s poll) |
| index generation | `SEARCH_INDEX_GENERATION`, default `dtic_archive-2026-12-16` | change it when the index content changes |
| slots | `SEARCH_SLOTS` 2, `SEARCH_PAGE_SLOTS` 2 | the documented defaults (the P3 dev unit used 1) |
| ingest | none: ingest beans excluded, `ingest.queue.worker_threads=0`, queue path in the container's tmp | read-only service |

Recreate it alone: `docker compose up -d --no-deps --no-build server-search`.

## 6. Known limits

- `/healthz` takes about 2 s when the sidecar is down: core `ColPaliClient`
  retries `/healthz` once after 2 s.
- `/healthz` field `split_query` (P5 5f): `off`, `on`, or `fallback` (a split
  query fell back in the last 60 s). A fallback search carries the warning
  code `visual_split_fallback`; results stay correct, latency is higher.
  Config: `QDRANT_POOLED_URL`, `INGEST_COLPALI_SPLIT_QUERY` (the pooled
  instance gets the read-only key, as the main one).
- `lookup.bin` is read fully into the heap: 21 MB at 935 k pages, about 370 MB
  at 17 M pages (S3). Memory-map it before 17 M.
- The overlay scale is calibrated on 50 queries and 127 pages; the P3 visual
  check confirms it or changes it.
