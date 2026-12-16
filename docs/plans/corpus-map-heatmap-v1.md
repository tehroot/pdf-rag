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
| M2 | Number of clusters | Two levels: about 40 regions and about $\sqrt{N}$ topics (about 1,000 at 935 k, about 4,000 at 17 M). Heat is per topic; regions sum it. | 2026-12-15 |
| M3 | Layout | UMAP (cosine) on the pages. A new generation starts from the previous coordinates. At 17 M: fit on 1 M, transform the rest. | 2026-12-15 |
| M4 | Tile format | A quadtree of small binary tiles + `meta.json`, immutable per generation. Reconsider PMTiles at 17 M. | 2026-12-15 |
| M5 | Page → map lookup | A file per generation (`lookup.bin`, next to the tiles), loaded into `server-search` RAM. Not in the Qdrant payload. See §4.2. | 2026-12-15 |
| M6 | Dot → page (map browse) | The page table of a generation (page index → point id, doc_id, page number) is public, published with the tiles. A click on any dot opens its page through `GET /v1/page`; no new `server-search` route. Possible because all documents are public (D10 closed). | 2026-12-15 |
| M7 | Relationships on the map | Three edge kinds per generation: page similarity (k nearest in the 320-dim space), document paths (page order), topic graph; plus document-level relations derived from them, and a filter panel. Citations (from text) and co-search (from traffic) wait. See §4.5. | 2026-12-16 |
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

```mermaid
flowchart TD
  B[browser] --> BR["broker (AWS)"] --> S["server-search (home)"]
  S --> Q1["① ColPali sidecar: query text → query multivector (≈ 20 rows × 320)"]
  Q1 -.- POS(["[POSITION] mean of rows → its place on the map"])
  Q1 -.- PRB(["[PROBE] nearest N centroids of the map (replay only)"])
  Q1 --> Q2["② Qdrant stage 1, HNSW on pooled_rows/cols → top-100 candidate pages (10 × top_k)"]
  Q2 -.- CAN(["[CANDIDATE] cluster of each of the 100 pages"])
  Q2 --> Q3["③ Qdrant stage 2, rerank on original → top-k pages"]
  S --> T4["④ text side (bge chunks)"]
  Q3 --> RRF["RRF fusion → returned hits"]
  T4 --> RRF
  RRF -.- HIT(["[HIT] cluster of each returned page"])
  RRF --> OPEN["browser: user opens a hit / asks for its overlay"]
  OPEN -.- ENG(["[ENGAGEMENT] cluster of the opened page"])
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

```mermaid
flowchart LR
  QL["query log (window)"] --> HC[hits per cluster] --> QS["query share"]
  MB[map build] --> PC[pages per cluster] --> PS["corpus share"]
  QS --> LIFT["lift"]
  PS --> LIFT
```

```math
q_c = \frac{\mathrm{heat}_c}{\sum_{c'} \mathrm{heat}_{c'}}, \qquad
p_c = \frac{\mathrm{pages}_c}{\sum_{c'} \mathrm{pages}_{c'}}, \qquad
\mathrm{lift}_c = \frac{q_c}{p_c}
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

```mermaid
flowchart LR
  Q[one query] --> H["returned hits, ranked 1..n"] --> P[page of each hit] --> C[cluster of each page]
  H --> W["weight for each rank"]
  W --> SUM["heat of each cluster"]
  C --> SUM
```

The rule, with $r$ the rank of a hit and $n$ the number of hits (distinct pages):

```math
\begin{aligned}
H_n &= \sum_{i=1}^{n} \frac{1}{i} = 1 + \frac{1}{2} + \frac{1}{3} + \dots + \frac{1}{n} && \text{(the harmonic number)} \\
w_r &= \frac{1/r}{H_n}, \qquad \sum_{r=1}^{n} w_r = 1 \\
\mathrm{heat}_c &\mathrel{+}= \sum_{r \,:\, \text{hit } r \in c} w_r && \text{(for each query)}
\end{aligned}
```

For $n = 10$, $H_{10} \approx 2.929$:

| Rank r | 1 | 2 | 3 | 5 | 10 |
|---|---|---|---|---|---|
| $w_r$ | 0.341 | 0.171 | 0.114 | 0.068 | 0.034 |

Example: a query returns 10 hits; ranks 1–2 are in cluster B, ranks 3–10 in cluster A.

| Rule | $w_r$ | Heat for B | Heat for A | Total for the query |
|---|---|---|---|---|
| No split | 1 | 2 | 8 | 10 |
| Equal split | $1/n$ | 0.20 | 0.80 | 1 |
| 1/rank, normalized (chosen) | $\frac{1/r}{H_n}$ | 0.51 | 0.49 | 1 |

- Normalized to 1: heat counts queries, not hits. Without it, a user who asks for
  top 20 counts twice as much as a user who asks for top 10.
- 1/rank: the top hits are the best matches and the ones the user sees first. Deep
  hits are often weak matches spread over many clusters; with an equal split they take
  80 % of the query in the example. RRF and DCG use the same kind of discount.
- Reduction to pages first: after RRF fusion, the hits can include several text chunks
  of one page. The replay reduces the hits to distinct pages, each at its best rank,
  then sets $n$ and applies $w_r$. If 7 distinct pages remain, $n = 7$ ($H_7 \approx 2.593$) and the
  query still counts 1.

### 3.5 Public export and its lossiness settings

Priority: with M2 (public heat), not with the first map (M0, M1). The public heat needs
real traffic first, so these settings have no data to act on before then.

The protection is in the values that leave the replay job, not in the display format:
the browser draws the map, so the public file is readable (DevTools, curl), and an
image with a fine color scale gives the values back through the legend.

```mermaid
flowchart LR
  R[replay job] --> E[exact heat per cluster]
  E --> OV["owner view (exact, behind login)"]
  E --> PE[public export] --> J["/heat/g/{window}.json"]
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

```mermaid
flowchart TD
  S["page summaries (mean of pooled_rows, 320 f32)<br/>935 k ≈ 1.2 GB · 17 M ≈ 22 GB"]
  S --> CPU["CPU backend (C240, 2 × Gold 6252)<br/>k-means: FAISS CPU<br/>layout: umap-learn"]
  S --> GPU["GPU backend (sm_80: CMP 170HX 80 GB, or sm_86: A4500)<br/>k-means: FAISS GPU or cuML<br/>layout: cuML UMAP"]
  CPU --> OUT["same outputs: page → cluster, centroids, (x, y) per page, build report"]
  GPU --> OUT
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

```mermaid
flowchart LR
  subgraph prod["Qdrant (prod, READ ONLY)"]
    PR[pooled_rows f32]
    CT["chunk text (bge collection)"]
  end
  subgraph gen["generation g (immutable)"]
    KM["page → cluster, centroids"]
    XY["(x, y) per page"]
    LB[labels per cluster]
    M4["[M4] /map/g/… tiles (static, S3)"]
    M5["[M5] /map/g/lookup.bin (server side)"]
  end
  PR -- "[M1] mean of 32 rows, L2-normalized" --> SUM[summary per page]
  SUM -- "[M2] k-means, 2 levels" --> KM
  SUM -- "[M3] UMAP" --> XY
  CT -- "c-TF-IDF; LLM title optional" --> LB
  KM --> LB
  KM --> M4
  XY --> M4
  LB --> M4
  KM --> M5
  XY --> M5
  HEAT["heat (daily, small)"] --> HJ["/heat/g/7d.json: cluster → band"] --> BRW[the browser colors the static tiles]
  M4 --> BRW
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

**Implementation (P1, worker A, 2026-12-15):** `mapbuild/` at the repo root (its own
venv, like `sidecar/`), CLI `mapbuild <step>`. Steps: `export-pages`, `export-chunks`
(Qdrant read only), `cluster`, `layout` (`--backend cpu|gpu`), `labels`, `report`,
`assemble`, `compare`. Labels: c-TF-IDF of the chunk text; a chunk counts for the topic of
its (`doc_id`, `page_start`). The CPU layout (umap-learn) is not bit-repeatable: a fixed
`random_state` forces 1 thread, which is too slow at 935 k, so it runs unseeded with
`init="pca"` (the spectral init failed in P0). The saved layout keeps the generation
immutable. cuML UMAP gets the seed.

**Map space.** The UMAP output is scaled uniformly (aspect kept) into $[0, 1]^2$,
centered, with a 1 % margin on the long axis, and y is flipped so that y is down. This is
the space of `lookup.bin` and of the tiles.

**Folder of one generation** (`/tank/map/<generation>/`, immutable; the build writes it
under a `.tmp` name, then renames it):

| Path | Public | Content |
|---|---|---|
| `meta.json` | yes | generation, source counts, build (backend, versions, seed, k1, k2, UMAP params), tiles, pages, docs, topics, regions, lookup hash, `publish_set`, report summary |
| `tiles/{z}/{x}/{y}.bin`, `tiles/index.json` | yes | M4 tiles; the index lists the non-empty tiles per z as `[tx, ty, count, total]` |
| `pages/{shard}.bin` | yes | M6 page table |
| `docs.bin` | yes | doc_id → accession |
| `lookup.bin` | no (server side) | M5, §4.2 |
| `build_report.json`, `.md` | no | the P1 gate report |

`meta.json` `publish_set` = `meta.json`, `tiles/`, `pages/`, `docs.bin`. The build does not
write `/tank/map/current`.

**Tile format CMTL, version 1 (M4; P1 writes it, P3 `web/` reads it).** All numbers are
little-endian. Tile $(z, t_x, t_y)$ covers $x \in [t_x / 2^z, (t_x + 1) / 2^z)$ and the
same for y. Empty tiles are not written.

| Offset | Size | Header field (24 B) |
|---|---|---|
| 0 | 4 | magic, ASCII `CMTL` |
| 4 | 2 | format version, u16 = 1 |
| 6 | 2 | record size in bytes, u16 = 12 |
| 8 | 2 | z, u16 |
| 10 | 2 | $t_x$, u16 |
| 12 | 2 | $t_y$, u16 |
| 14 | 2 | reserved = 0 |
| 16 | 4 | count, u32: records in this file |
| 20 | 4 | total, u32: pages in the area of the tile (count < total: the tile is a sample) |

| Offset | Size | Record field (12 B) |
|---|---|---|
| 0 | 2 | x local, u16: $\lfloor (x \cdot 2^z - t_x) \cdot 65536 \rfloor$, clamped to 65535 |
| 2 | 2 | y local, u16: the same for y |
| 4 | 2 | topic id, u16 (the same id as `lookup.bin` and `meta.json`) |
| 6 | 2 | reserved = 0 |
| 8 | 4 | page index, u32 (the M6 page table) |

- Level of detail: each page has a fixed priority, the first 8 bytes of
  SHA-256(point UUID bytes) as a big-endian u64; larger is drawn first. A tile holds the
  `cap` (8,192) pages of its area with the highest priority, in priority order, so a client
  can draw a prefix. A child tile is a subset of its parent, so a page shown at z also shows
  at z + 1 (no popping). `zmax` = the smallest z where no tile has more than `cap` pages:
  level `zmax` holds all pages. Back to map space: $x = (t_x + (u + 0.5)/65536) / 2^z$.
- Serve the tiles with gzip content encoding.

**Page table CMPG, version 1 (M6, public).** Page index = the rank of the page in
Hilbert-curve order (order 16) of its (u16 x, u16 y) of `lookup.bin`, ties by key, so
pages that are near on the map have near indices. Shard $s$ = `pages/{s}.bin` holds page
indices $4096 s$ to $4096 s + 4095$.

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic, ASCII `CMPG` |
| 4 | 2 | format version, u16 = 1 |
| 6 | 2 | entry size, u16 = 36 |
| 8 | 4 | first page index of the shard, u32 |
| 12 | 4 | entry count, u32 |
| 16 | 36 n | entries in page index order: point UUID 16 B (byte order as `lookup.bin`), `doc_id` UUID 16 B, page number u32 |

A click on a dot: page index → shard → `doc_id` + page number → `GET /v1/page` (M6).

**Doc table CMDC, version 1 (public).** One file, `docs.bin`, about 390 KB at g1.

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic, ASCII `CMDC` |
| 4 | 2 | format version, u16 = 1 |
| 6 | 2 | entry size, u16 = 32 |
| 8 | 4 | entry count, u32 |
| 12 | 4 | reserved = 0 |
| 16 | 32 n | entries sorted by `doc_id` bytes (binary search): `doc_id` UUID 16 B, accession ASCII 16 B, zero-padded |

Accession rule (the same as `PublicHitMapper.accession` in `server-search`): the basename of
the payload `filename`, upper-case, without a trailing `.PDF` and a leading `DTIC_`; it
must match `^[A-Z]{2,4}[0-9]{4,8}$`, else 16 zero bytes (no accession). Never other
filename text. The build report counts the documents without an accession.

### 4.2 M5: the page → map lookup for the live footprint (decided)

The live footprint (§4.3) needs (x, y, cluster) for each hit of a search.

```mermaid
flowchart LR
  MB["map build (generation g)"] -- writes --> LK["/tank/map/g/lookup.bin<br/>(+ tiles, same generation)"]
  LK -- "read at start, and at each generation switch" --> SS["server-search: lookup in RAM"]
  S[search] --> Q["Qdrant (hits: page point ids)"] --> SS
  SS --> R["response: hit + {gen, x, y, cluster}<br/>or 'not on map'"]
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

**File format of `lookup.bin`, version 1 (the interface between P1 and P2, set
2026-12-15).** P1 writes it; P2 reads it. A change needs a new version number and a
note to both workers through the coordinator session.

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic, ASCII `CMLK` |
| 4 | 2 | format version, u16 = 1 |
| 6 | 2 | entry size in bytes, u16 = 22 |
| 8 | 16 | map generation id, ASCII, zero-padded (for example `g1`) |
| 24 | 8 | entry count $N$, u64 |
| 32 | $22N$ | entries, sorted by key in unsigned byte order (binary search, no index) |

One entry (22 B):

| Offset | Size | Field |
|---|---|---|
| 0 | 16 | key: the page point UUID (`UuidV5.forPage`), the 16 bytes in the order of its canonical hex string |
| 16 | 2 | x, u16 fixed point: $x = u / 65535$, map space $[0, 1]$, x to the right |
| 18 | 2 | y, u16 fixed point: $y = u / 65535$, map space $[0, 1]$, y down (the tile space of M4) |
| 20 | 2 | topic id, u16 (region and label of a topic: `meta.json` of the same generation) |

- All numbers are little-endian. Writer: $u = \mathrm{round}(65535 \cdot x)$.
- Amendment 2026-12-15 (before any file or reader existed, so still version 1): x and y
  were binary16. binary16 has a step of $2^{-11}$ on $[0.5, 1]$, so at zoom 8 (map
  65,536 px wide) a footprint mark could sit about 16 px from its own tile dot. u16 fixed
  point has a step of about $1.5 \times 10^{-5}$ (about 1 px at zoom 8). Found by worker A.
- No entry for a page means "not on map".
- The file is immutable. A new generation is a new folder: `/tank/map/<generation>/`.
- The live generation: the one-line file `/tank/map/current` (for example `g1`), written
  by the operator with an atomic rename. `server-search` reads it every 30 s, loads the
  new `lookup.bin` fully, then swaps it in one step.

Golden test vector (both the P1 writer and the P2 reader test against it): generation
`g0`, 2 entries, 76 bytes.

| Key (UUID) | x | y | u_x | u_y | topic |
|---|---|---|---|---|---|
| `0123abcd-0000-5000-8000-00000000000a` | 0.25 | 0.75 | 16384 | 49151 | 7 |
| `f0e1d2c3-b4a5-5968-8776-655443322110` | 1.0 | 0.0 | 65535 | 0 | 65535 |

```text
434d4c4b01001600673000000000000000000000000000000200000000000000
0123abcd00005000800000000000000a0040ffbf0700f0e1d2c3b4a559688776
655443322110ffff0000ffff
```

### 4.3 Live footprint of one query (L1–L4 decided)

The hits of one search, shown as marks on the map.

```mermaid
flowchart TD
  B[browser] -- "POST /api/search" --> BR["broker<br/>[L3] result cache: key + map_generation"]
  BR -- WS --> AG[agent] --> SS[server-search]
  SS --> FE["FusionEngine: chunk hits + page hits<br/>[L1] the page of the hit = the best matching page hit, else page_start"]
  FE --> U["UuidV5.forPage(doc_id, page)"]
  U --> M5["M5 lookup (RAM) → x, y, topic"]
  M5 --> L2["[L2] public mapper: hit + map{x, y, topic}<br/>or map: null ('not on map'); response + map_generation"]
  L2 --> BR
  BR --> B4["browser [L4]: numbered marks over the tiles of map_generation;<br/>result list and map linked (hover a hit → its mark; click a mark → its hit)"]
```

The query log (public-search §4.6) records doc_id + page per hit: no change. The heat stays offline.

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

```mermaid
flowchart TD
  B["browser: user opens a hit"] -- "GET /api/overlay/{request_id}/{doc_id}/{page}" --> BR[broker] --> AG[agent]
  subgraph SS[server-search]
    QC["[O1b] query cache: request_id → query multivector<br/>(from the search, 10 min LRU)"]
    RT["[O1a] Qdrant (READ ONLY): retrieve point UuidV5.forPage(doc, page), vector 'original'<br/>f32 on disk, about 1,300 × 320 ≈ 1.6 MB per page (tank, cold read)"]
    KR["[O1c] keep only the image-token rows (layout below), reshape to h × w"]
    SC["[O1d] score per square (formula below), word tokens only; ink mask"]
    RS["response: {h, w, uint8 values, scale} ≈ 1–2 KB"]
    RT --> KR --> SC --> RS
    QC --> SC
  end
  AG --> QC
  AG --> RT
  RS --> BV["browser [O1e]: page image (GET /v1/page) + canvas layer, bilinear up-scale, opacity slider;<br/>the owner view adds a selector for one query token at a time"]
```

Score of square $j$, with $q_i$ the query rows and $d_j$ the vector of square $j$:

```math
s_j = \max_{i \,\in\, \text{word tokens}} \langle q_i, d_j \rangle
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

```mermaid
flowchart LR
  A["empty rows (0–41, some pages)<br/>skip"] --> P4["4 prompt rows<br/>skip"] --> SQ["h × w squares, row-major<br/>USED"] --> P7["7 prompt rows<br/>skip"]
  style SQ stroke-width:3px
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

### 4.5 Relationships between pages and documents (M7, decided 2026-12-16)

The user wants lines between the dots, and a way to filter the map view by the
relationships between documents. Kinds 1–3 now; 4 and 5 later.

```mermaid
flowchart LR
  S["page summaries g1 (935k × 320)"] -- "FAISS GPU kNN, k = 10 (A4500)" --> E1["1 page edges<br/>page → 10 nearest pages + similarity"]
  PT["page table (public, M6)"] --> E2["2 document paths<br/>page order inside a document"]
  E1 -- "aggregate per topic pair" --> E3["3 topic graph<br/>967 nodes, weighted links"]
  E1 -- "aggregate per document pair" --> ED["document relations<br/>doc → top related docs + strength"]
  E1 & E2 & E3 & ED --> UI["web/: edge layers + filter panel"]
  TX["chunk text"] -. "later: kind 4, citations (text extraction, no user data)" .-> UI
  QL["query log"] -. "later: kind 5, co-search (needs traffic, P4)" .-> UI
```

| # | A line means | Built by | Public file (immutable per generation) | Size at g1 (estimate) |
|---|---|---|---|---|
| 1 | the two pages are near in the real 320-dim space (cosine), not only on the 2-D map | `mapbuild edges` (FAISS GPU, exact or IVF with recall ≥ 0.99, measured) | `edges/{shard}.bin`, by page index like `pages/` | k = 10: 9.3 M edges, about 47 MB (u32 page index + u8 similarity) |
| 2 | next page of the same document | `mapbuild docpaths`: the page table maps page → document only, and the page positions are spread over the tiles, so the browser cannot build a document's path from the existing files (found by worker B, 2026-12-16) | `docpaths/{00..ff}.bin` (CMDP), sharded by the first byte of `doc_id`: a document index (doc_id, first record, page count) + 16 B page records in page order (page number, page index, x, y, topic) | about 15 MB, about 58 KB per shard: one GET per selected document |
| 3 | two topics are related: the share of kind-1 edges between them | `mapbuild topic-graph` | `topic_graph.json` | 967 nodes, a few thousand weighted links, < 1 MB |
| D | two documents are related: the number of kind-1 edges between their pages, normalized by their page counts | `mapbuild doc-graph` | `doc_graph.bin` (per document: the top 20 related documents + strength) | 12,163 × 20, about 1.5 MB |

Interaction (accepted 2026-12-16): a click on a dot **selects** it (a ring and a card:
"page N of ACCESSION", the topic terms or "no text", Open page / Clear); Enter, a double
click or the card's button opens the page. This changes M6 ("a click opens"). A hover
shows the topic terms. The relations panel is an overlay inside the map, toggled from the
map bar, and shows only the kinds whose files exist in `meta.json`.

Display rules (all edges at once are an unreadable blot of 9 M lines):

- On selection: a selected dot shows its 10 page edges; a selected document shows its page
  path and its related documents (their pages highlighted, their centers linked).
- At low zoom: the topic graph between topic centers (line width = strength).
- For a search: the edges among the current hits only.
- A page edge that crosses the map shows where the 2-D layout misleads (the layout keeps
  only about 19.5 % of the true 15 nearest neighbours).

Filter panel (web/, URL state as U1):

| Filter | Effect |
|---|---|
| relation kinds | show or hide: similar pages, same document, related documents, topic links |
| minimum strength | a slider on the similarity (kind 1) or the relation strength (D, 3) |
| hops | 1 or 2 hops from the selection (2 hops = neighbors of neighbors, capped) |
| scope | all, the selected topic, the selected region, the current search hits |
| document focus | a selected document: its pages, its path, its related documents; others fade |

Formats: worker A writes the byte layouts into this section before the code, as for
CMTL/CMPG/CMDC; the build runs on the A4500 for g1 (a g1 extension, no new layout or
topics). Publish: the same operator step as the tiles, `map/g1/` gets the new files,
then nothing else changes (`current.json` stays g1).

#### 4.5.1 M7 file formats (worker A, 2026-12-16; P1 writes them, `web/` reads them)

All numbers are little-endian. "Page index" is the M6 page index (Hilbert order, the
`pages/` shards); "doc index" is the position of a document in `docs.bin` (sorted by
`doc_id` bytes). Each file has a header with a magic and a version; a change needs a new
version number. The body is a struct of arrays, so each u32 block starts at a 4-byte
boundary and the browser can map it as a `Uint32Array` without a copy.

Measured on g1 before the build (20,000 pages, exact): the nearest-neighbor cosine
similarity is 0.60–1.0 (median 0.90 at rank 1, 0.83 at rank 10). **About 11 % of the pages
have at least one exact duplicate** (another page with the same summary, cosine
≥ 0.99999), and about 10 % of all edges join exact duplicates (very likely blank and
repeated pages, and duplicate documents). An exact search of all pages takes about 1 min on
the A4500, so the build uses exact kNN (FAISS `GpuIndexFlatIP`), not IVF.

**Exact-duplicate groups** (coordinator review 2026-12-16): pages with cosine
$\ge 0.99999$ are the same page content. The build does not spend neighbor slots on them:

```mermaid
flowchart LR
  X["summaries by page index"] -- "pass 1: exact kNN, k = 64" --> P["pairs with cosine ≥ 0.99999"]
  P -- "connected components" --> G["groups; group id = smallest page index"]
  G --> R["dedup index: unique pages + the group id page of each group"]
  X -- "pass 2: exact kNN against the dedup index, k + 2" --> N["drop the own page / own group → k distinct neighbors"]
```

- Each page gets $k$ distinct neighbors (no padding at g1). A neighbor that is a group is
  its group id page; `dup_group` and `dup_groups.bin` give the other members ("N identical
  pages").
- The build report gives the group count, the largest group, the pages in groups, the top
  10 groups with one example page each, and `missed_duplicate_links` (pass-2 neighbors
  still $\ge 0.99999$: a group that pass 1 did not join; must be 0).

**Page edges CMEG, version 1 (kind 1).** `edges/{s}.bin`, the same shards as `pages/`:
shard $s$ holds the pages with page index $4096 s$ to $4096 s + 4095$.

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic, ASCII `CMEG` |
| 4 | 2 | format version, u16 = 1 |
| 6 | 2 | $k$, u16: edges per page (10 at g1) |
| 8 | 4 | first page index of the shard, u32 |
| 12 | 4 | $n$, u32: pages in the shard |
| 16 | 4 | $lo$, f32: similarity at $q = 0$ (0.5 at g1) |
| 20 | 4 | $hi$, f32: similarity at $q = 255$ (1.0 at g1) |
| 24 | $4nk$ | neighbor page indices, u32, row-major: page $i$ has entries $ik$ … $ik + k - 1$ |
| $24 + 4nk$ | $4n$ | `dup_group`, u32 per page: the group id (smallest page index of its exact-duplicate group, the page itself for the group id page), `0xFFFFFFFF` if the page is unique |
| $24 + 4nk + 4n$ | $nk$ | similarities, u8, the same order as the neighbors |

- The $k$ neighbors of a page are its $k$ nearest distinct page contents by cosine of the
  summaries (own page and own group excluded, a group counted once as its group id page),
  sorted by similarity (high first), ties by page index (low first). Edges are directed:
  the reverse edge is not guaranteed. An empty slot is `0xFFFFFFFF` with $q = 0$.
- Similarity: $q = \mathrm{round}\left(255 \cdot \mathrm{clamp}\left(\frac{s - lo}{hi - lo}, 0, 1\right)\right)$
  (round half up); decode $s \approx lo + q \cdot (hi - lo) / 255$; step about 0.002.
- Size: $24 + 54 \cdot 4096$ = 221,208 B per full shard; 229 shards, about 50.5 MB at g1.

Golden vector (2 pages, $k = 3$, first page index 4096, $lo = 0.5$, $hi = 1.0$), 62 bytes:

| Page | Neighbors | `dup_group` | Similarities | $q$ |
|---|---|---|---|---|
| 4096 | 7, 4097, none | 4096 | 1.0, 0.75, (0) | 255, 128, 0 |
| 4097 | 1, 2, 3 | none | 0.9, 0.5, 0.6 | 204, 0, 51 |

```text
434d45470100030000100000020000000000003f0000803f0700000001100000
ffffffff01000000020000000300000000100000ffffffffff8000cc0033
```

(The second row is not sorted by similarity: the vector tests the byte layout only.)

**Duplicate groups CMDU, version 1.** `dup_groups.bin`, one file (CSR): the members of each
group, so the UI can list "N identical pages" without loading all edge shards.

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic, ASCII `CMDU` |
| 4 | 2 | format version, u16 = 1 |
| 6 | 2 | reserved = 0 |
| 8 | 4 | $G$, u32: groups |
| 12 | 4 | $M$, u32: pages in groups |
| 16 | $4G$ | group ids, u32, ascending |
| $16 + 4G$ | $4(G + 1)$ | offsets, u32: group $j$ has members $[off_j, off_{j+1})$ |
| $20 + 8G$ | $4M$ | member page indices, u32, ascending inside a group |

Golden vector (groups 3 = {3, 9} and 4096 = {4096, 4100, 5000}), 56 bytes:

```text
434d445501000000020000000500000003000000001000000000000002000000
050000000300000009000000001000000410000088130000
```

**Topic graph (kind 3).** `topic_graph.json`:

```json
{"format": "cmtopicgraph", "version": 1, "generation": "g1", "k": 10,
 "weight": "w = (n_ab / (k s_a) + n_ba / (k s_b)) / 2",
 "threshold": {"top_per_topic": 5, "min_w": 0.02},
 "nodes": [{"id": 0, "region": 3, "size": 932, "center": [0.41, 0.63], "self": 0.71}],
 "links": [{"a": 0, "b": 17, "w": 0.083, "n": 1547}]}
```

- $n_{ab}$ = kind-1 edges from pages of topic $a$ to pages of topic $b$; $s_a$ = pages
  of topic $a$. The weight $w$ is the mean of the two directional shares: the share of
  $a$'s edges that point into $b$, and the reverse. $w \in [0, 1]$. `n` = $n_{ab} + n_{ba}$.
- `self` = $n_{aa} / (k s_a)$: the share of a topic's edges that stay inside it
  (cohesion). `center` and `region` are the values of `meta.json`.
- A link is kept if it is among the 5 strongest links of $a$ or of $b$, or if
  $w \ge 0.02$; so each topic has at least one link. Links have $a < b$ and are sorted by
  $w$ (high first). The build report gives the link count and the density. (Proposal:
  the values change after the first data if the graph is too dense or too sparse.)

**Document relations CMDG, version 1 (kind D).** `doc_graph.bin`, one file.

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic, ASCII `CMDG` |
| 4 | 2 | format version, u16 = 1 |
| 6 | 2 | $m$, u16: slots per document (20 at g1) |
| 8 | 4 | $c$, u32: documents (= the entry count of `docs.bin`) |
| 12 | 4 | reserved = 0 |
| 16 | $4cm$ | related doc indices, u32, row-major: document $d$ has slots $dm$ … $dm + m - 1$ |
| $16 + 4cm$ | $2cm$ | strength, u16, the same order: $q = \mathrm{round}(65535 \cdot w)$, round half up |
| $16 + 6cm$ | $2cm$ | `dup`, u16, the same order: the exact-duplicate groups the two documents share (capped at 65535); > 0 = "duplicate", not only "related" |

- Strength of documents $a$ and $b$: $w = \frac{1}{2}\left(\frac{e_{ab}}{k p_a} + \frac{e_{ba}}{k p_b}\right)$,
  with $e_{ab}$ = kind-1 edges from pages of $a$ to pages of $b$ and $p_a$ = pages of $a$.
  The mean of the two directional shares, the same rule as the topic graph. $w \in [0, 1]$;
  $w = 1$ means that all edges of both documents point into the other one (for example a
  duplicate document). A large document beside a small one does not get a high strength
  only because of its size.
- An edge to a group id page counts once for each document of the group (all copies of a
  page get the relation, not only the one with the smallest page index).
- **Common groups:** a group in more than 20 documents (blank pages, standard forms) is
  common content, not a sign that documents are related. The document graph leaves it out:
  edges from or to its pages do not count, and it is not a shared duplicate. The report
  gives their count. (The topic graph keeps all edges.)
- The slots hold the related documents with $e_{ab} + e_{ba} \ge 2$ (one edge alone is
  noise) or `dup` > 0, $b \ne a$, sorted by strength (high first), ties by doc index (low
  first). Empty slot: `0xFFFFFFFF` with $q = 0$ and `dup` 0. The relation is symmetric in
  $w$, but each document keeps only its own top $m$.
- Size: $16 + 8 \cdot 20 \cdot 12{,}163$ = 1,946,096 B at g1.

Golden vector (3 documents, $m = 2$), 64 bytes:

| Doc | Slots | Strength | $q$ | `dup` |
|---|---|---|---|---|
| 0 | 1, empty | 0.5, (0) | 0x8000, 0 | 3, 0 |
| 1 | 0, 2 | 0.5, 0.25 | 0x8000, 0x4000 | 3, 0 |
| 2 | 1, 0 | 1.0, 0.125 | 0xFFFF, 0x2000 | 0, 1 |

```text
434d444701000200030000000000000001000000ffffffff0000000002000000
01000000000000000080000000800040ffff0020030000000300000000000100
```

**Document paths CMDP, version 1 (kind 2).** The page table maps page → document only, and
the positions are spread over the tiles, so the path of a document needs its own file
(found by worker B). `docpaths/{00..ff}.bin`: 256 shards by the first byte of `doc_id`
(two lower-case hex digits).

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic, ASCII `CMDP` |
| 4 | 2 | format version, u16 = 1 |
| 6 | 2 | record size, u16 = 16 |
| 8 | 4 | $D$, u32: documents in the shard |
| 12 | 4 | $P$, u32: page records in the shard |
| 16 | $24D$ | document index, sorted by `doc_id` bytes (binary search): `doc_id` 16 B, first record u32 (an index into the records of this shard), page count u32 |
| $16 + 24D$ | $16P$ | page records, per document in page-number order: page number u32, page index u32, x u16, y u16, topic u16, reserved u16 = 0 |

- x and y are the u16 values of `lookup.bin` ($x = u / 65535$, map space, y down).
- About 15.3 MB in total at g1 (shards 25–128 KB, median 43 pages per document, largest
  1,765 pages). Page numbers are unique inside a document (checked: 0 repeats).

Golden vector (document `0123abcd-…-00000000000a` with pages 1 and 2, document
`f0e1d2c3-…-655443322110` with page 4), 112 bytes:

| Document | Page number | Page index | x | y | Topic |
|---|---|---|---|---|---|
| `0123abcd…` | 1 | 5 | 16384 | 16384 | 7 |
| `0123abcd…` | 2 | 9 | 0 | 65535 | 7 |
| `f0e1d2c3…` | 4 | 4096 | 65535 | 0 | 42 |

```text
434d44500100100002000000030000000123abcd00005000800000000000000a
0000000002000000f0e1d2c3b4a559688776655443322110020000000100000001000000
05000000004000400700000002000000090000000000ffff070000000400000000100000
ffff00002a000000
```

**Page positions CMPO, version 1.** The browser needs the map position of each neighbor of
an edge by page index, and no public file gives it (the tiles are by area, `lookup.bin` is
server side; found by worker B). `positions/{s}.bin`, the same shards as `pages/` and
`edges/` (shard $s$ = page index $4096 s$ … $4096 s + 4095$).

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic, ASCII `CMPO` |
| 4 | 2 | format version, u16 = 1 |
| 6 | 2 | record size, u16 = 8 |
| 8 | 4 | first page index of the shard, u32 |
| 12 | 4 | $n$, u32: pages in the shard |
| 16 | $8n$ | per page, in page index order: x u16, y u16 (the `lookup.bin` fixed point, $x = u / 65535$), topic u16, reserved u16 = 0 |

- 32,784 B per full shard; 229 shards, 7,482,336 B at g1. The values are the same as in
  `lookup.bin` and `docpaths/` (the build reads them from the published `lookup.bin`).

Golden vector (first page index 4096; pages (16384, 49151, topic 7) and (65535, 0, topic
966)), 32 bytes:

```text
434d504f0100080000100000020000000040ffbf07000000ffff0000c6030000
```

**Relations manifest (public), `relations.json`.** `meta.json` of a generation is immutable
(CloudFront serves `map/g1/*` with a one-year `immutable` cache), so it cannot announce the
M7 files. The browser reads `relations.json` in the generation folder; **a 404 means "no
relations for this generation"**, so older generations keep working. Built by
`mapbuild relations` from `m7.json`.

**Cache rule (coordinator, 2026-12-16, before any released client read it):**
`relations.json` is a **mutable** manifest, because kinds can be added to a generation
later (positions now, citations later). Serve it with `Cache-Control: no-cache`
(revalidated by ETag) and invalidate it on each update. The data files it lists stay
immutable (one-year `immutable` cache); a new kind adds new files and never changes old
ones. The manifest carries `"cache_rule"` with this text.

```json
{"format": "cmrelations", "version": 1, "generation": "g1",
 "hash_rule": "sha256 = of the file; for a folder: sha256 of the concatenated lower-case hex sha256 of its files in shard order",
 "cache_rule": "this manifest is mutable (no-cache, ETag); the files it lists are immutable",
 "files": {
  "edges": {"format": "CMEG", "version": 1, "path": "edges/{shard}.bin", "shards": 229,
            "pages_per_shard": 4096, "k": 10, "lo": 0.5, "hi": 1.0, "bytes": 50486532, "sha256": "3c8450c1…"},
  "dup_groups": {"format": "CMDU", "version": 1, "path": "dup_groups.bin", "groups": 17096,
                 "pages": 122750, "bytes": 627788, "sha256": "888e88a9…"},
  "topic_graph": {"format": "cmtopicgraph", "version": 1, "path": "topic_graph.json",
                  "nodes": 967, "links": 3351, "bytes": 331285, "sha256": "e6993506…"},
  "doc_graph": {"format": "CMDG", "version": 1, "path": "doc_graph.bin", "m": 20,
                "docs": 12163, "bytes": 1946096, "sha256": "b60447b0…"},
  "docpaths": {"format": "CMDP", "version": 1, "path": "docpaths/{xx}.bin", "shards": 256,
               "shard_key": "first byte of doc_id, 2 lower-case hex digits",
               "bytes": 15253352, "sha256": "e64995d9…"},
  "positions": {"format": "CMPO", "version": 1, "path": "positions/{shard}.bin", "shards": 229,
                "pages_per_shard": 4096, "bytes": 7482336, "sha256": "e923d5e6…"}},
 "params": {"duplicate_cos": 0.99999, "common_group_docs": 20, "doc_min_edges": 2,
            "topic_top_per_topic": 5, "topic_min_w": 0.02}}
```

(The g1 values; the file has the full 64-digit hashes.)

**M7 publish set** (the operator step adds it to the g1 folder and to S3 `map/g1/`):
`relations.json` (mutable), `edges/`, `dup_groups.bin`, `topic_graph.json`, `doc_graph.bin`,
`docpaths/`, `positions/`. All are public. `meta.json` is not rewritten (the generation stays
immutable). `m7.json` and the `*.stats.json` files are the build report: not published.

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

```mermaid
flowchart TD
  Y["openapi/search-v1.yaml<br/>(in the repo, the one source; written by hand)"]
  Y --> W["web/: generated TS types<br/>(build fails on a mismatch)"]
  Y --> S["server-search: a contract test<br/>checks real Java responses against the file"]
  Y --> B["broker: the same file for /api/* (pass-through)"]
```

- The file holds the public routes: search (with L2 `map` and L3 `map_generation`),
  page image, overlay (O1), heat export (§3.5), health. Owner routes go in a separate
  file (`openapi/owner-v1.yaml`), so the public contract shows no owner route.
- `server-search` has no smallrye-openapi dependency and serves no `/q/openapi`
  (public-search-v1 §3.1). The contract test runs in `mvn test` (JUnit + a JSON Schema
  validator on the mapper output), with no running server.
- A change to the API is a change to the YAML first, in the same commit as the code.
- P2 contract decisions (2026-12-15, worker B draft, coordinator review):
  - 4 routes: `POST /v1/search`, `GET /v1/page/{doc_id}/{page}`,
    `GET /v1/overlay/{request_id}/{doc_id}/{page}`, `GET /healthz` (not on the broker).
  - `server-search` returns `SearchResponseInternal` = the public `SearchResponse` +
    `internal.embedding`. The broker logs `internal` and removes it. The browser never
    gets a query vector.
  - The overlay serves only a page that is the `page` of a hit of that `request_id`.
    Any other page gets the same 404 `not_found` as an unknown page, so the route is not
    a probe for other pages. An expired `request_id` gets 404 `query_expired`.
  - Index `generation` = operator config `SEARCH_INDEX_GENERATION`.
  - `warnings` are fixed codes only. Error bodies have a fixed text per code.
  - Page route scope (closed 2026-12-15). `GET /v1/page` serves any page of any
    document; after a doc_id appears in one hit, pages $1..N$ of that document are
    reachable. Accepted: the user confirmed that all documents are fully public (D10
    closed). The broker rate limits still apply. A dtic_archive doc_id is also not
    practical to guess (UUIDv5 of the staged runner path; worker B, from the code).

| Rejected | Why |
|---|---|
| Code-first (smallrye-openapi) | conflicts with public-search-v1 (no OpenAPI surface on `server-search`); the UI build would depend on a Java build |
| No contract (hand-written TS types) | drift shows only in the browser at run time |

### 5.2 Owner sign-in (A1 decided: Cognito)

The query log is already in AWS (public-search-v1 §4.6: brokers upload JSON lines to
S3). The owner data therefore stays in AWS; the owner routes do not go home.

```mermaid
flowchart TD
  OB[owner browser] -- "oidc-client-ts (auth code + PKCE)" --> CG["Cognito user pool (1 user, MFA)"]
  CG -- "access token (JWT)" --> OB
  OB --> CF[CloudFront] --> BR["broker /api/owner/*<br/>checks the JWT (issuer, audience, group 'owner')"]
  BR -- "public routes: as before" --> AG["agent → home<br/>(no owner frames)"]
  BR -- "read only" --> S3["S3 private prefix owner/"]
  RJ["replay job (home): exact heat, gaps, per-query detail<br/>per map generation, from the query log + the map"] -- upload --> S3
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

D1 (closed 2026-12-15, user): AWS, no Cloudflare edge. The UI is S3 + CloudFront at
`dtic.vampirevampirevampire.com`, deployed by a `web-v*` tag workflow lifted from roman's
`skymap-release.yml` (GitHub environment `aws-production`). Cloudflare holds DNS only
(grey-cloud CNAMEs and the ACM validation records, `cf` CLI), as in roman
`infra/README.md` §4a. The map publish set is uploaded separately, like roman's footprint
data, and the web deploy never deletes it.

```mermaid
flowchart LR
  P0[P0 checks] --> P1[P1 map build] --> P3["P3 web/ (map, search, footprint, overlay)"] --> P4[P4 heat] --> P5["P5 AWS + owner (needs D1)"]
  P1 --> MF["map files (tank/map/g1)"]
  P2["P2 server-search (L1 core change, mapper, M5, O1, contract test)"] --> P3
  P2 --> LQ[local query log] --> P4
```

| Phase | Work | Runs on | Test gate (the phase is done when) |
|---|---|---|---|
| P0 | Map build benchmark on three targets: CMP 170HX (sm_80), A4500 (sm_86), C240 CPU (2 × Gold 6252). The same job on each: k-means (FAISS) and UMAP on 1 M random 320-dim vectors, then on a 100 k real-summary sample. O1 visual check on 3 pages. | big-dumb (all three GPUs are there: 2 × CMP 170HX as "A100 80GB PCIe", A4500 20 GB at 41:00.0), C240 | A run doc with time, memory and quality per target; the result picks the backend for P1. The overlay squares fall on the matching text. |
| P1 | Map build CLI: summaries (read-only, rate-limited Qdrant reads), k-means 2 levels, UMAP, labels, tiles, `lookup.bin`. CPU backend first, then GPU. | C240, the GPU picked in P0 | Build report: cluster size spread, neighbourhood preservation; the CPU and GPU builds compare on quality. |
| P2 | `server-search` module (also public-search phase 1), L1 page field, public mapper with `map`, M5 lookup, overlay route, `search-v1.yaml` + contract test | Mac (tests), C240 (LAN run) | `mvn test` passes; no Qdrant write with a read-only key; a LAN search returns `map` and `map_generation`. |
| P3 | `web/`: map view on the P1 tiles, search view, footprint, overlay | Mac against the LAN `server-search` | Vitest + Playwright pass against the local stack; the user tries it. |
| P4 | Heat: `server-search` writes a local query log (the public-search §4.6 fields it has), replay job, heat export (§3.5), heat layer in `web/`. The 50 benchmark queries also test the Gaps risk (§3.2). | C240 | Heat for the benchmark queries shows on the map; the lift and absolute toggles work. |
| P5 | AWS edge (D1), broker, Cognito (§5.2), owner exports | AWS | Defined after D1. |

AWS account (decided 2026-12-15): the shared account of the roman project (also the
Organizations management account; the account ID is not written in this public repo), profile `pdf-rag` = Identity Center
user `claude-agent`. Rules that follow from the shared account:

- Reuse the existing GitHub OIDC provider (owned by stack `roman-sky-cicd`); do not
  create one. Before the roman stack is deleted or moved, move the provider to a
  neutral stack.
- All pdf-rag resources: name prefix `pdf-rag-`, tag `project=pdf-rag`. Never change a
  resource that a pdf-rag stack did not create.
- Before P5 carries real traffic: roman's budgets (`roman-sky-breaker` \$80,
  `roman-sky-monthly` \$60) cover the whole account, and the breaker budget starts
  roman's `BreakerFunction`. Restrict them to a roman cost tag, or accept that pdf-rag
  spend counts toward them. pdf-rag gets its own budget, filtered by its tag.

Public names (decided 2026-12-15): the app at `https://dtic.vampirevampirevampire.com/`
(the query page; also the Cognito callback and logout URL), the Cognito custom domain
`auth.dtic.vampirevampirevampire.com`. DNS is the Cloudflare zone `vampirevampirevampire.com`,
as for roman (`roman.…` → CloudFront + an ACM certificate in us-east-1, `auth.roman.…` →
the Cognito custom domain). The DNS records, the certificate and the Cognito domain come
with D1 / P5.

Rules for the worker sessions (the same as for this session): no write to production
Qdrant; show scripts before they run; commit only when asked; one git worktree and one
branch per worker (allowed by the user 2026-12-15); GPU work on big-dumb only when the
replicas and the chat LLM are not needed.
