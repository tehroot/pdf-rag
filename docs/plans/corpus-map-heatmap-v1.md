# Corpus map and query heatmap, v1 (design draft)

Status: design discussion, 2026-12-13 to 2026-12-14. Not reviewed, nothing built.
The sections fill in as the decisions are made. The build goes to a separate worker
session after the user's go.

Related: [public-search-v1.md](public-search-v1.md) (broker, query log §4.6),
the Claude Docs doc "Vector-space map and Xeon Phi search strategies" (Strategies D, E, F).

## 1. Decisions so far

| # | Decision | Value | Date |
|---|---|---|---|
| S1 | Which heatmaps | Both. The corpus traffic map first, the per-result page patch overlay second. | 2026-12-13 |
| S2 | Audience | The public sees aggregate cluster heat only, above a minimum count. The owner sees query text, per-query detail, and the replay per map generation. | 2026-12-13 |
| S3 | Scale | Design for 17 M pages (tiles, level of detail). The first build is on `dtic_archive` (935 k pages). | 2026-12-13 |
| H1 | Public display mode | Lift is the default. Absolute heat is a toggle. See §3.3. | 2026-12-14 |
| H | Heat layers in v1 | Demand (hit heat, public), Work (candidate heat, owner, tiering), Gaps (position heat for low-confidence queries, owner only). Probe and engagement heat wait. User accepted the recommendation; to revisit after the first data. See §3.2. | 2026-12-14 |
| H2 | How one query is split over its hits | 1/rank, normalized by the harmonic number, so each query counts 1. See §3.4. | 2026-12-14 |
| B | Map build backends | Both: a CPU path (C240) and a GPU path for sm_80 (CMP 170HX = GA100, the A100 die). One interface, the same inputs and outputs. See §4. | 2026-12-14 |
| W | Public heat window | 7 d by default; 24 h, 30 d and all as options. | 2026-12-14 |
| F | Front end | A real React application in `web/` in this repo (not hand-assembled HTML and scripts). See §5. | 2026-12-14 |
| M1 | Map source vectors | The mean of the 32 `pooled_rows` vectors per page, L2-normalized, read from production Qdrant at a low rate (read only). See §4.1. | 2026-12-15 |
| M2 | Number of clusters | Two levels: about 40 regions and about √N topics (about 1,000 at 935 k, about 4,000 at 17 M). Heat is per topic; regions sum it. | 2026-12-15 |
| M3 | Layout | UMAP (cosine) on the pages. A new generation starts from the previous coordinates. At 17 M: fit on 1 M, transform the rest. | 2026-12-15 |
| M4 | Tile format | A quadtree of small binary tiles + `meta.json`, immutable per generation. Reconsider PMTiles at 17 M. | 2026-12-15 |
| M5 | Page → map lookup | A file per generation (`lookup.bin`, next to the tiles), loaded into `server-search` RAM. Not in the Qdrant payload. See §4.2. | 2026-12-15 |
| L1 | The page of a hit | The best matching page hit from fusion, else `page_start`. `SearchHit` carries the page number (core change). See §4.3. | 2026-12-15 |
| L2 | Coordinates per hit | The public mapper in `server-search` adds `map: {x, y, topic}` per hit, or `null` ("not on map"). | 2026-12-15 |
| L3 | Map generation | A `map_generation` field, separate from the index `generation`. The broker result cache key includes it. | 2026-12-15 |
| L4 | Footprint display | Numbered marks from the response (not from the tiles), fit-to-marks view, hit topics outlined, result list and map linked. | 2026-12-15 |
| O1 | Page patch overlay | Lazy (when the user opens a hit), computed in `server-search` from `original`: max over the query **word tokens** per square (the 10 query augmentation tokens are left out), **ink mask** (blank squares get no color), fixed scale. Only a small uint8 grid goes to the browser. See §4.4. Amended after the P0 visual check. | 2026-12-15 |
| C1 | API contract | Contract-first: `openapi/search-v1.yaml` in the repo is the one source. `web/` generates its TS types from it; a Java contract test checks `server-search` responses against it. `server-search` serves no `/q/openapi`. See §5.1. | 2026-12-15 |
| A1 | Owner sign-in | Cognito (user choice over a home-only owner app). The broker checks the Cognito JWT on `/api/owner/*` and reads owner exports from a private S3 prefix. Owner routes never reach home. See §5.2. | 2026-12-15 |
| U1 | `web/` styling and UI state | CSS modules + a small token file (colors, spacing, light and dark). UI state = React state + URL state (React Router search params); TanStack Query holds server data. No extra state library; rework later if a need appears. | 2026-12-15 |
| P1 | Build phases | P0 checks (benchmark on CMP 170HX, A4500, C240 CPU; overlay check) → P1 map build → P2 `server-search` → P3 `web/` → P4 heat → P5 AWS + owner (after D1). See §6. | 2026-12-15 |

The public threshold k is a setting of the public export (§3.5).

## 2. Components

```mermaid
flowchart LR
  subgraph offline["Offline, home, per map generation g"]
    E[export page summaries<br/>mean of pooled_rows] --> K[k-means<br/>page → cluster, centroids]
    K --> U[2D layout, UMAP]
    U --> T[tiles + meta.json]
    K --> L[cluster labels]
    K --> R[heat replay job]
    Q[(query log, S3)] --> R
  end
  T --> CF[S3 + CloudFront<br/>/map/g/…]
  L --> CF
  R --> H[/heat/g/window.json<br/>public aggregates/]
  H --> CF
  R --> O[owner detail<br/>behind login]
  CF --> B[browser: map pane, deck.gl]
  O --> B
```

The map joins the search path to the heat. The map build gives:

- one cluster id for each page: candidate, hit and engagement heat use it, because they
  produce pages;
- the centroids: probe and position heat use them, because they start from the query
  embedding, not from pages.

## 3. Heat definition

### 3.1 Tap points on the query path

```
 Browser ──► broker (AWS) ──► server-search (home)
                                   │
   ① ColPali sidecar: query text ──► query multivector (≈ 20 rows × 320)
                                   │        └─► [POSITION]  mean of rows → its place on the map
                                   │        └─► [PROBE]     nearest N centroids of the map (replay only)
                                   │
   ② Qdrant stage 1, HNSW on pooled_rows/cols ──► top-100 candidate pages (10 × top_k)
                                   │        └─► [CANDIDATE] cluster of each of the 100 pages
                                   │
   ③ Qdrant stage 2, rerank on original ──► top-k pages ─┐
   ④ text side (bge chunks) + RRF fusion  ───────────────┴► returned hits
                                   │        └─► [HIT]       cluster of each returned page
                                   │
 Browser: user opens a hit / asks for its overlay
                                            └─► [ENGAGEMENT] cluster of the opened page
```

| Heat | Tap point | Exists today? | The query log must record |
|---|---|---|---|
| Position | ① sidecar output | yes | the query embedding (already in public-search-v1 §4.6) |
| Probe | ① + map centroids | no: a calculation in the replay for an IVF search that is not built. Qdrant has no nprobe; nprobe is a setting of the Strategy D prefetch service. | the query embedding |
| Candidate | ② Qdrant stage 1 | yes, in the debug log only (`INGEST_SEARCH_DEBUG_CANDIDATES`) | the 100 candidate page ids (new) |
| Hit | ③ + ④ output | yes | the returned page ids |
| Engagement | browser | no | click events (new) |

### 3.2 Layers (H, decided; to revisit after the first data)

| Layer | Heat | Who sees it | Purpose |
|---|---|---|---|
| Demand | hit | public (above the threshold) | what people search for |
| Work | candidate | owner | memory tiering (Strategy E) |
| Gaps | position, for queries with response confidence "low" | owner only: a query's position shows its topic even without its text | demand with no supply |

Work is useful without Strategy D: today the rerank reads `original` for its 100
candidates, so candidate heat shows which vectors the RAM, L2ARC or NVMe tier should hold.
It needs one new log field, the 100 candidate page ids (about 2–4 KB per query, estimate).

Gaps uses the existing `ConfidenceCalculator` bucket "low" (< 0.4) as its flag. Risk: the
query rows are text tokens and the pages are image patches in the same ColPali space, so
the mean of the query rows may not land near the pages it matches. Test before v1: place
the 50 benchmark queries on the map and check that they land near their ground-truth pages.

Probe and engagement heat wait. Probe heat becomes useful if Strategy D's IVF search
is built; engagement heat needs UI click logging and a line in the privacy notice.

Common rules: a query counts at most once per session per window. Cache hits count
for demand (a user asked), not for work (home did no work). Windows: 24 h, 7 d, 30 d, all.

### 3.3 Display mode: lift (H1, decided)

For each cluster c in the window:

```
 query log (window) ──► hits per cluster ──► query share  q_c = heat_c / total heat ─┐
                                                                                     ├─► lift_c = q_c / p_c
 map build ──────────► pages per cluster ──► corpus share p_c = pages_c / all pages ─┘
```

Example, 3 of 1,000 clusters (the numbers are made up):

| Cluster | Pages (share) | Query heat (share) | Absolute | Lift |
|---|---|---|---|---|
| A: jet engine maintenance | 30,000 (3.2 %) | 320 (3.2 %) | hot | 1.0: asked as often as its size predicts |
| B: radar cross-section | 2,000 (0.2 %) | 100 (1.0 %) | cool | 5.0: asked 5× more than its size predicts |
| C: personnel regulations | 40,000 (4.3 %) | 40 (0.4 %) | warm | 0.1: large but rarely asked |

- Absolute heat shows where the reads go (A is large, so many hits land in it by
  chance). It is the right view for tiering and stays available as a toggle.
- Lift shows interest (B is small, but users go to it on purpose). It is the public default.

Risk: a very small cluster with 1–2 queries gets a large lift by chance. The k-session
threshold stops most of that. A minimum cluster size or a smoothed ratio may also be
necessary; decide after the first real data.

### 3.4 Split of one query over its hits (H2, decided)

```
 one query ──► returned hits, ranked 1..n ──► page of each hit ──► cluster of each page
                       │                                                   │
                       └──► weight w_r for each rank r ────────────────────┴─► heat_c += Σ w_r
                                                                               (all hits in c)
```

The rule, with r the rank of a hit and n the number of hits (distinct pages):

```
Hₙ  = Σ_{i=1..n} 1/i  =  1 + 1/2 + 1/3 + … + 1/n      (the harmonic number)

w_r = (1/r) / Hₙ          so that   Σ_{r=1..n} w_r = 1
```

For n = 10, H₁₀ ≈ 2.929:

| Rank r | 1 | 2 | 3 | 5 | 10 |
|---|---|---|---|---|---|
| w_r | 0.341 | 0.171 | 0.114 | 0.068 | 0.034 |

Example: a query returns 10 hits; ranks 1–2 are in cluster B, ranks 3–10 in cluster A.

| Rule | w_r | Heat for B | Heat for A | Total for the query |
|---|---|---|---|---|
| No split | 1 | 2 | 8 | 10 |
| Equal split | 1/n | 0.20 | 0.80 | 1 |
| 1/rank, normalized (chosen) | (1/r) / Hₙ | 0.51 | 0.49 | 1 |

- Normalized to 1: heat counts queries, not hits. Without it, a user who asks for
  top 20 counts twice as much as a user who asks for top 10.
- 1/rank: the top hits are the best matches and the ones the user sees first. Deep
  hits are often weak matches spread over many clusters; with an equal split they take
  80 % of the query in the example. RRF and DCG use the same kind of discount.
- Reduction to pages first: after RRF fusion, the hits can include several text chunks
  of one page. The replay reduces the hits to distinct pages, each at its best rank,
  then sets n and applies w_r. If 7 distinct pages remain, n = 7 (H₇ ≈ 2.593) and the
  query still counts 1.

### 3.5 Public export and its lossiness settings

Priority: with M2 (public heat), not with the first map (M0, M1). The public heat needs
real traffic first, so these settings have no data to act on before then.

The protection is in the values that leave the replay job, not in the display format:
the browser draws the map, so the public file is readable (DevTools, curl), and an
image with a fine color scale gives the values back through the legend.

```
 replay job ──► exact heat per cluster ──┬──► owner view (exact, behind login)
                                         │
                                         └──► public export ──► /heat/g/<window>.json
```

| Setting | Effect | Start value |
|---|---|---|
| k | a cluster with fewer than k distinct sessions shows no value | 5 |
| bands | publish lift bands, not exact values | edges 0.5, 2, 5 |
| cadence | public update interval; a change cannot be tied to a short time slot | 1 day |
| noise | optional calibrated noise (differential privacy) | off in v1 |

The risk they reduce: with exact counts, a step of +1 between two updates shows that one
session searched that topic in that interval, and an observer who knows who used the site
can tie the topic to a person. An observer can also subtract their own queries.

Start coarse. Make the settings finer when real traffic shows that the public map loses
too much detail. A change to the settings needs no change in the map, the replay, or the UI.

## 4. Map build backends (B, decided)

```
                       page summaries (mean of pooled_rows, 320 f32)
                       935 k ≈ 1.2 GB · 17 M ≈ 22 GB
                                     │
                 ┌───────────────────┴───────────────────┐
                 ▼                                       ▼
        CPU backend (C240, 2 × Gold 6252)       GPU backend (sm_80: CMP 170HX 80 GB, or sm_86: A4500)
        k-means: FAISS CPU                      k-means: FAISS GPU or cuML
        layout:  umap-learn                     layout:  cuML UMAP
                 └───────────────────┬───────────────────┘
                                     ▼
             same outputs: page → cluster, centroids, (x, y) per page, build report
```

- One command line, a `--backend cpu|gpu` switch, the same input and output files.
  The tile, label and heat steps never know which backend ran.
- The two backends do not give identical results: k-means and UMAP depend on the
  random seed and on the library. Each backend is fixed by its seed and is
  repeatable on its own. A cross-check compares quality, not identity: cluster size
  spread, k-means inertia, and the layout's neighbourhood preservation on a sample.
- The CPU path is practical at 935 k (about 30–60 min, estimate), not at 17 M.
- Unverified: the CMP 170HX FP32 rate for cuML and FAISS. A short benchmark (k-means
  on 1 M random 320-dim vectors) on the card comes before the first real build.
- The GPU job takes one card from the ColPali sidecar replicas while it runs; run it
  when no ingest load runs.

### 4.1 Map build pipeline (M1–M5 decided)

```
 Qdrant (prod, READ ONLY)                                     generation g (immutable)
 pooled_rows f32 ──[M1]──► summary per page ──[M2]──► k-means ──► page→cluster, centroids
                           mean of 32 rows,           2 levels          │
                           L2-normalized                                │
                                  └────────────[M3]──► UMAP ──► (x, y) per page
                                                                        │
 chunk text (bge collection) ──► labels per cluster (c-TF-IDF; LLM title optional)
                                                                        ▼
                                                    [M4] /map/g/… tiles (static, S3)
                                                    [M5] /map/g/lookup.bin (server side)

 heat (daily, small) ──► /heat/g/7d.json: cluster → band ──► the browser colors the static tiles
```

- **M1.** `pooled_rows` is about 38 GB to read; `original` is about 1.5 TB (estimate).
  The summary is in the same ColPali space as the queries, so the Gaps layer can
  place a query on the map.
- **M2.** k-means and the layout are independent steps. A topic can show as 2 areas
  on the map. This is acceptable: each point takes the color of its topic.
- **M3.** The warm start keeps the map stable between generations, so a user does not
  see a new map for each rebuild.
- **M4.** About 10–12 B per point (uint16 local x, y, cluster id, page index). Low zoom
  levels hold a sample; deep levels hold all points. The tiles hold geometry and
  cluster ids only. The heat is a separate file of about 1,000 values that the browser
  joins, so a heat update never rebuilds the tiles.
- **M5.** See §4.2.

### 4.2 M5: the page → map lookup for the live footprint (decided)

The live footprint (§4.3) needs (x, y, cluster) for each hit of a search.

```
 map build (generation g) ──writes──► /tank/map/g/lookup.bin  (+ tiles, same generation)
                                              │ read at start, and at each generation switch
                                              ▼
 search ──► Qdrant (hits: page point ids) ──► server-search: lookup in RAM ──► response:
                                                                hit + {gen, x, y, cluster}
                                                                or "not on map"
```

- The lookup is a file per generation, next to the tiles. `server-search` loads it into
  RAM (or maps it) and swaps it in one step when a new generation goes live.
- The rejected alternative: write (x, y, cluster) into the payload of each point in
  `dtic_archive_pages` (`set_payload`). That is a write to production Qdrant (forbidden),
  935 k point updates for each generation, and segment rewrites on `tank`.
- The response carries the generation id. The browser uses the tiles of the same
  generation, so the marks and the tiles always agree.
- A page ingested after the build has no entry. The response marks it "not on map".
  The next generation includes it.
- Size: the key is the 16 B page point UUID. With float16 x, y and a uint16 cluster id,
  one entry is about 22 B: about 21 MB at 935 k and about 370 MB at 17 M. A 64-bit hash
  of the UUID as the key makes it about 14 B per entry (about 13 MB and 240 MB).

### 4.3 Live footprint of one query (L1–L4 decided)

The hits of one search, shown as marks on the map.

```
browser ──POST /api/search──► broker ──WS──► agent ──► server-search
                                │                                          │
                                │ result cache                             ▼
                                │ [L3] key + map_generation      FusionEngine: chunk hits + page hits
                                │                                  [L1] the page of the hit = the best
                                │                                       matching page hit, else page_start
                                │                                          ▼
                                │                                UuidV5.forPage(doc_id, page)
                                │                                          ▼
                                │                                M5 lookup (RAM) → x, y, topic
                                │                                          ▼
                                │                                [L2] public mapper: hit + map{x, y, topic}
                                │                                     or map: null ("not on map");
                                │                                     response + map_generation
                                ◄──────────────────────────────────────────┘
browser [L4]: numbered marks over the tiles of map_generation;
              result list and map linked (hover a hit → its mark; click a mark → its hit)

query log (public-search §4.6) records doc_id + page per hit: no change. The heat stays offline.
```

| # | Concept | Component | Exists today | New |
|---|---|---|---|---|
| L1 | The page of a hit | `RrfFusion.bestMatchingPage` | Fusion finds the matching page but keeps only its score (`pageScore`). | `SearchHit` carries the page number (small `core` change). `page_image` (public-search §3.2) and the H2 page reduction (§3.4) use the same page. |
| L2 | Coordinates per hit | `server-search` public mapper + M5 lookup | The mapper is planned, not built. | `map: {x, y, topic}` per hit, or `null` for a page with no map entry. |
| L3 | Which map | response + broker result cache | `generation` = the **index** generation. | A separate `map_generation`. The cache key includes it, so a cached result never carries coordinates from an old map. |
| L4 | Display | `web/` map view | nothing | Marks from the response, not from the tiles. The view fits the marks; the topics of the hits get an outline. |

- The marks come from the response because a low-zoom tile holds only a sample of the
  points; the point of a hit can be absent from it.
- The footprint writes nothing. A user sees only public page positions for their own
  query, so it shows no query of another user.
- Not in v1: a mark for the query itself. It needs the Gaps work and its open risk
  (§3.2). The outlined topics of the hits show the region.
- A text-only hit with no page match uses `page_start`. That page is on the map only
  if it is in the visual index; else the hit shows "not on map".

### 4.4 Page patch overlay (O1 decided)

The similarity of the query to each 32 × 32 px square of one hit page, drawn over the
page image.

```
 browser: user opens hit #3 ──GET /api/overlay/{request_id}/{doc_id}/{page}──► broker ──► agent
                                                                                           │
 server-search                                                                             ▼
   ┌─ [O1b] query cache: request_id → query multivector (from the search, 10 min LRU) ────┐
   │                                                                                      ▼
   │  Qdrant (READ ONLY): retrieve point UuidV5.forPage(doc, page), vector "original" [O1a]
   │        f32 on disk, about 1,300 × 320 ≈ 1.6 MB per page (tank, cold read)            │
   │                                                                                      ▼
   │  [O1c] keep only the image-token rows (layout below), reshape to h × w              │
   │                                                                                      ▼
   │  [O1d] score per square j = maxᵢ ⟨qᵢ, dⱼ⟩, i = word tokens only; ink mask           │
   │                                                                                      ▼
   └─ response: {h, w, uint8 values, scale}  ≈ 1–2 KB ────────────────────────────────────┘
                                                                                           ▼
 browser [O1e]: page image (GET /v1/page) + canvas layer, bilinear up-scale, opacity slider;
                the owner view adds a selector for one query token at a time
```

| # | Concept | Component | Exists today | New |
|---|---|---|---|---|
| O1a | Square vectors of the page | Qdrant `original` (f32 on disk) | yes, read only | a retrieve by point id; no write |
| O1b | Query vectors | `server-search` | computed in the search; public-search §3.2 already returns them | a short cache keyed by `request_id`, so the overlay does not embed the query again (1.1–1.5 s CPU) |
| O1c | Vector → square | a small function | the layout is verified (below) | skip the empty rows and the prompt rows; h × w from the page size |
| O1d | Score per square | `server-search` | MaxSim exists in Qdrant only, not per square | about 1,300 × 64 × 320 ≈ 27 M MACs, under 10 ms; word tokens only; ink mask from the page image |
| O1e | Display | `web/` overlay | nothing | canvas layer over the page image |

- **Lazy.** The overlay is computed only for a page the user opens. This prevents up to
  5 × 1.6 MB of cold `tank` reads for each search.
- **Server side only.** The browser never gets `original` or the query vectors.
- **Fixed scale.** Two pages are comparable. Per-page normalization is a toggle.
- **Word tokens only (amendment 2026-12-15).** The processor appends 10 `<|endoftext|>`
  augmentation tokens to each query (for example 4 words → 14 rows). They match blank
  paper. The overlay uses the first `rows − 10` query rows; the search score is unchanged.
- **Ink mask (amendment 2026-12-15).** The model also puts page context into blank squares,
  so they match query words. A square with mean ink < 0.02 (from the page image, 8 × 8
  samples per square) gets no color.
- Evidence: P0 run doc `docs/runs/corpus-map-p0/README.md` ("O1 visual check"), with the
  three versions (`_all`, `_words`, `_ink`) of 3 pages.

**Layout of a stored `original` (verified 2026-12-15).** Source: the tomoro code at
revision `bf790bd` (`modeling_colqwen3.py`, `processing_colqwen3.py`, in the big-dumb
HF cache) and 20 production points read from `dtic_archive_pages`.

```
[ empty rows (0–41, some pages) ][ 4 prompt rows ][ h × w squares, row-major ][ 7 prompt rows ]
          skip                        skip                 USED                     skip
```

- Empty rows: batch padding (`padding_side = "left"`), stored as all-zero vectors.
  3 of the 20 pages had them (32–41 rows).
- Prompt rows: `<|im_start|>user\n<|vision_start|>` before, `<|vision_end|>Describe the
  image.<|im_end|><|endoftext|>` after. `mask_non_image_embeddings = False`, so they are
  not zero.
- h × w: Qwen2-VL `smart_resize` on (`page_height`, `page_width`) from the payload,
  factor 32, max 1,310,720 px (1,280 tokens). Example: 1275 × 1649 → 40 × 31 = 1,240;
  1,240 + 11 = 1,251 rows stored. ✓
- Visual check on 3 pages: done 2026-12-15 (P0). The layout is correct on all 3, also on
  a page with 8 padding rows; MaxSim recomputed from the layout equals the Qdrant score.

**Separate finding (not part of O1; production data, no change now).** The empty rows
are also in `pooled_rows`: the first contiguous buckets of those pages are diluted, so
their prefetch vectors depend on the other pages in the ingest batch. They also add
rerank work. Proposed later ticket: strip the padding rows in the sidecar at ingest,
and measure the effect on recall with the 50 benchmark queries. M1 is not affected
(zero rows do not change the direction of the mean).

## 5. Front end (F, decided; the stack is a proposal)

A real React application in `web/`, built, typed, linted and tested like the Java
modules. No hand-assembled HTML and script files.

```
 web/
 ├── src/
 │   ├── api/          typed client for server-search (types generated from openapi/search-v1.yaml)
 │   ├── map/          deck.gl map: TileLayer + OrthographicView, heat layer, query marks
 │   ├── search/       search box, result list, page thumbnails
 │   ├── overlay/      page patch overlay (O1): canvas over the page image
 │   ├── owner/        owner views behind login (exact heat, gaps, replay)
 │   └── app/          routes, layout, theme (light and dark)
 ├── tests/            unit + component tests
 └── e2e/              browser tests against a running stack
```

| Concern | Proposal | Reason |
|---|---|---|
| Language, build | TypeScript (strict), Vite, React 19 | the same as the roman sky map; one toolchain for the user |
| Map renderer | deck.gl, `OrthographicView` + `TileLayer` | WebGL, non-geographic tiles, millions of points |
| Server state | TanStack Query | caching, retries, request cancel when a new query starts |
| Routing | React Router | shareable URLs for a query, a cluster, a page |
| API types | generated from `openapi/search-v1.yaml` at build time (C1, decided) | the UI and the API cannot drift without a build error |
| Lint, format | oxlint (as roman) + Prettier | |
| Tests | Vitest + Testing Library; Playwright for e2e | |
| Auth (owner views) | OIDC (`oidc-client-ts`, as roman) to a Cognito pool (A1, decided; §5.2) | the roman pattern |
| Deploy | static build to S3 + CloudFront, its own distribution | as agreed for pdf-search |
| Dev scripts | `scripts/` wrappers (`test.sh --web`, `build-images.sh`) | the repo's existing dev pipeline |

Styling and UI state (U1, decided 2026-12-15): CSS modules + a small token file (colors,
spacing, light and dark). UI state is React state + URL state (React Router search
params): the query, the selected hit and the map view are in the URL, so a view can be
shared. No extra state library; add one (for example Zustand) only if a real need appears.

### 5.1 API contract (C1 decided: contract-first)

```
 openapi/search-v1.yaml (in the repo, the one source; written by hand)
      │                            │                                 │
      ▼                            ▼                                 ▼
 web/: generated TS types     server-search: a contract test     broker: the same file
 (build fails on a mismatch)  checks real Java responses          for /api/* (pass-through)
                              against the file
```

- The file holds the public routes: search (with L2 `map` and L3 `map_generation`),
  page image, overlay (O1), heat export (§3.5), health. Owner routes go in a separate
  file (`openapi/owner-v1.yaml`), so the public contract shows no owner route.
- `server-search` has no smallrye-openapi dependency and serves no `/q/openapi`
  (public-search-v1 §3.1). The contract test runs in `mvn test` (JUnit + a JSON Schema
  validator on the mapper output), with no running server.
- A change to the API is a change to the YAML first, in the same commit as the code.

| Rejected | Why |
|---|---|
| Code-first (smallrye-openapi) | conflicts with public-search-v1 (no OpenAPI surface on `server-search`); the UI build would depend on a Java build |
| No contract (hand-written TS types) | drift shows only in the browser at run time |

### 5.2 Owner sign-in (A1 decided: Cognito)

The query log is already in AWS (public-search-v1 §4.6: brokers upload JSON lines to
S3). The owner data therefore stays in AWS; the owner routes do not go home.

```
 owner browser ── oidc-client-ts (auth code + PKCE) ──► Cognito user pool (1 user, MFA)
      │  access token (JWT)
      ▼
 CloudFront ──► broker  /api/owner/*  ── checks the JWT (issuer, audience, group "owner")
                   │                                 │
                   │ public routes: as before        ▼
                   ▼                        S3 private prefix owner/  (read only)
                agent ──► home                ▲
                (no owner frames)             │ upload
                                     replay job (home): exact heat, gaps, per-query detail
                                     per map generation, from the query log + the map
```

- Cognito: self sign-up off, one user in group `owner`, TOTP MFA required, short
  access token lifetime (proposal: 15 min), refresh in memory only.
- The broker checks the token on every owner request. No owner route on the agent
  channel: the home side gets no new surface.
- The replay job (home) writes the owner exports (exact heat, gaps, per-query detail)
  to the private S3 prefix. The public export (§3.5) is a separate, lossy file.
- Owner routes are in a separate contract file (`openapi/owner-v1.yaml`, §5.1).
- `web/`: one app. The owner routes load only after login (a lazy route chunk), so
  the public bundle holds no owner code paths beyond the login button.
- Rejected: a home-only owner app on the LAN or VPN. No identity provider, but it
  needs the VPN for access from outside the house.

## 6. Build phases (P1 decided)

Phases P0–P4 run on the LAN. P5 needs the hosting decision (D1).

```
 P0 checks ──► P1 map build ──► P3 web/ (map, search, footprint, overlay) ──► P4 heat ──► P5 AWS + owner
                    │                ▲                                           ▲            (needs D1)
                    ▼                │                                           │
               map files      P2 server-search ───────────────────────────► local query log
               (tank/map/g1)  (L1 core change, mapper, M5, O1, contract test)
```

| Phase | Work | Runs on | Test gate (the phase is done when) |
|---|---|---|---|
| P0 | Map build benchmark on three targets: CMP 170HX (sm_80), A4500 (sm_86), C240 CPU (2 × Gold 6252). The same job on each: k-means (FAISS) and UMAP on 1 M random 320-dim vectors, then on a 100 k real-summary sample. O1 visual check on 3 pages. | big-dumb (all three GPUs are there: 2 × CMP 170HX as "A100 80GB PCIe", A4500 20 GB at 41:00.0), C240 | A run doc with time, memory and quality per target; the result picks the backend for P1. The overlay squares fall on the matching text. |
| P1 | Map build CLI: summaries (read-only, rate-limited Qdrant reads), k-means 2 levels, UMAP, labels, tiles, `lookup.bin`. CPU backend first, then GPU. | C240, the GPU picked in P0 | Build report: cluster size spread, neighbourhood preservation; the CPU and GPU builds compare on quality. |
| P2 | `server-search` module (also public-search phase 1), L1 page field, public mapper with `map`, M5 lookup, overlay route, `search-v1.yaml` + contract test | Mac (tests), C240 (LAN run) | `mvn test` passes; no Qdrant write with a read-only key; a LAN search returns `map` and `map_generation`. |
| P3 | `web/`: map view on the P1 tiles, search view, footprint, overlay | Mac against the LAN `server-search` | Vitest + Playwright pass against the local stack; the user tries it. |
| P4 | Heat: `server-search` writes a local query log (the public-search §4.6 fields it has), replay job, heat export (§3.5), heat layer in `web/`. The 50 benchmark queries also test the Gaps risk (§3.2). | C240 | Heat for the benchmark queries shows on the map; the lift and absolute toggles work. |
| P5 | AWS edge (D1), broker, Cognito (§5.2), owner exports | AWS | Defined after D1. |

Rules for the worker session (the same as for this session): no write to production
Qdrant; show scripts before they run; commit only when asked, on plain branches, no
worktrees; GPU work on big-dumb only when the replicas and the chat LLM are not needed.
