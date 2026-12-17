# Owner query-log view, v1 (plan)

Status: plan, 2026-12-17. Not reviewed, nothing built. Nothing in this plan runs before the
user's go (plan review workflow). The freeze applies: no deploy, no route change, no load on
`/api` or on the C240.

The user's request: "build a query log visualization tool, something that reads off the logs
from s3 and allows me (the owner) to start seeing what the query and map hotspots look like."

This tool is phases P4 (heat) and P5 (owner view) of
[corpus-map-heatmap-v1.md](corpus-map-heatmap-v1.md). The decisions of that plan apply:
S2, H, H2, W, M5, A1. §8 lists two recommended changes to them, each with its reason.
The log record: [search-terms-v1.md](search-terms-v1.md) §1 and `log_record` in
`cloud/src/pdfrag_cloud/worker.py`.

## 1. Components

```mermaid
flowchart LR
  subgraph aws["AWS (today)"]
    W["home search worker<br/>worker.log_record"] -- "PutObject, 1 object per search" --> LOG[("site bucket<br/>log/anonymous/YYYY/MM/DD/&lt;id&gt;.json<br/>log/account/YYYY/MM/DD/&lt;id&gt;.json<br/>not served, no expiry")]
    MAP[("site bucket map/g1/<br/>public: meta.json, docpaths/, topic_graph.json")]
  end
  subgraph mac["Owner Mac (V0, V1)"]
    SY["[T1] ownerlog sync<br/>LIST new day prefixes, GET new keys<br/>(--profile pdf-rag, read only)"]
    RAW[("[T2] raw mirror<br/>~/pdf-rag-owner/raw/ (outside the repo)")]
    NO["[T3] normalize<br/>queries, hits, vectors tables"]
    JN["[T4] map join<br/>doc_id + page → x, y, topic (CMDP)"]
    AG["[T5] window aggregates<br/>24 h, 7 d, 30 d, all"]
    OUT[("[T6] owner export files<br/>topics.json, queries.json, gaps.json")]
    REP["V0: static HTML report (local file)"]
    WEB["V1: web/ owner route on the map<br/>(vite dev, 127.0.0.1)"]
  end
  LOG --> SY --> RAW --> NO --> JN --> AG --> OUT
  MAP -- "once per map generation" --> JN
  OUT --> REP
  OUT --> WEB
  subgraph site["Site (V3, after the freeze)"]
    SJ["scheduled aggregation (AWS)"] --> PB[("private bucket owner/")]
    PB --> OR["/api/owner/* (Cognito group owner, MFA)"] --> OW["web/ owner route"]
  end
  OUT -. "the same file formats" .-> PB
```

Tap points (where each concept attaches):

| # | Concept | Component | Exists today | New |
|---|---|---|---|---|
| T1 | Read the log | S3 `log/` prefixes, admin SSO profile `pdf-rag` | yes: 198 objects (§2) | a read-only sync with a checkpoint |
| T2 | Local copy | owner Mac, a folder outside any git work tree | no | immutable mirror, so a rebuild does not read S3 again (§4) |
| T3 | Normalize | `ownerlog` | no | one row per query, one row per hit, the vectors apart |
| T4 | Hit → map | public `docpaths/` (CMDP) of the record's `map_generation` | yes, published for g1 | a reader (format of corpus-map §4.5.1) |
| T5 | Heat and hotspots | `ownerlog` | no | H2 weights, lift, windows W, top queries, query clusters, gaps |
| T6 | Owner exports | local files now, private bucket later | no | the contract between the local tool and the later site route |

## 2. The log as it is (read-only sample, 2026-12-17)

Read with `aws s3api list-objects-v2` and 4 object GETs (shapes only; no query text, client
key or request id was printed or written down).

| Item | Value |
|---|---|
| Objects | `log/anonymous/`: 187 (13 on 2026-12-16, 174 on 2026-12-17 until the sample); `log/account/`: 11 |
| Size | mean 21.3 KB (anonymous), 14.8 KB (account); maximum 26.8 KB |
| Largest field | `internal.embedding`: the visual query multivector (rows × 320, binary16, base64; for example 15 rows = 12,800 characters) and the text query vector (1 × 384, binary16, base64) |
| Hits | `hits[]` = `{doc_id, page, score}` in rank order; `top_k` 5 to 100 in the sample |
| Fields that are null in some records | `kb` (null = the default KB), `mode` (null = `auto`), `terms`, `terms_source` (records from before search-terms) |
| `tier` | `anonymous`, `owner` (the owner's own test searches are in the log) |
| `map_generation`, `generation` | `g1`, `dtic_archive-2026-12-16` |
| `status` | always `ok`: `run_search` writes the record only after a good search. Failed searches are not in the log |
| Not in the record | the response `confidence`, `warnings`, `visual_depth`, the hit `rank` (the array order gives it) and the hit `confidence`; the 100 candidate page ids (the Work layer, corpus-map §3.2) |

Who can read `log/` today: the account's admin roles only. The site bucket policy gives
CloudFront `site/*`, `map/*` and `pages/*` only. The API function can read `pages/*` only.
The worker user can only write (`PutObject` on `pages/*` and `log/*`).

The separate bucket of stack `pdf-rag-query-log` (`infra/lib/query-log-stack.ts`) exists, is
private, and is empty. §6 proposes it for the owner exports.

## 3. Where it runs (recommendation: local first, then the site)

```mermaid
flowchart TD
  Q{"Freeze holds?<br/>Owner routes built?"} -- "yes / no (today)" --> L["V0, V1 on the owner Mac<br/>no deploy, no C240 load"]
  Q -- "freeze over, user's go" --> S["V3 on the site (A1)<br/>the same export files, a new route"]
  L -- "export format = the contract" --> S
```

| Option | For | Against |
|---|---|---|
| **Local on the Mac (recommended first)** | No deploy and no route change, so the freeze is not touched. The SSO profile already reads the log. No C240 load (the map join uses the public map files). The user sees data soonest. | Only on the Mac. The raw mirror holds query text on the Mac disk (FileVault). |
| Local on the C240 | Near `/tank/map/g1`; `tank` space for a large mirror | Load and a new private-data store on the production host; during the freeze, no |
| Site owner page (A1) | Any browser, MFA | Needs a new Lambda route, an S3 read grant, a `web/` deploy and a scheduled job: all blocked by the freeze |

Recommendation: V0 and V1 run on the Mac. The tool writes its aggregates in the owner export
format (§5.6), so V3 moves the same files to the site with no change to the UI.

## 4. Pipeline

### 4.1 Sync (T1, T2): incremental by day prefix

```mermaid
stateDiagram-v2
  [*] --> ReadCheckpoint
  ReadCheckpoint --> ListDays: days from the last complete day minus 1 to today (UTC)
  ListDays --> Diff: LIST each tier and day prefix
  Diff --> Get: keys not in the seen set
  Get --> Verify: the JSON parses and the request id equals the key name
  Verify --> WriteRaw: write the raw file (part file, then rename)
  WriteRaw --> Get
  Get --> SaveCheckpoint: no keys left
  SaveCheckpoint --> [*]
```

- The key uses the day of `created` (UTC), and the worker writes the record when the search
  ends. A search that starts just before midnight can appear in the old day folder later. Each
  run therefore lists the last complete day again, and keeps a seen-key set per day.
- Read only: LIST and GET. The tool never writes, copies or deletes in S3.
- Old object versions are not read (the records are written once).

### 4.2 Normalize (T3)

| Table | One row per | Columns |
|---|---|---|
| `queries` | search | request_id, ts_received, ts_done, tier, client_key, query_raw, query_norm (lower case, white space folded), kb, top_k, mode, generation, map_generation, models, timings, terms_source, n_hits, top-1 score |
| `hits` | hit | request_id, rank (array position + 1), doc_id, page, score |
| `qvec` | search | request_id, visual mean of the word rows (320 f32, L2-normalized; the last 10 rows are augmentation tokens, corpus-map §4.4), text vector (384 f32) |

Format: Parquet per day (proposal). The vectors are apart, so a query table read does not
decode them.

### 4.3 Map join (T4)

- Hit → (x, y, topic) through `docpaths/{first byte of doc_id}.bin` (CMDP, public) of the
  record's `map_generation`: a binary search for `doc_id`, then the page record. No
  `lookup.bin`, no UUIDv5, no read from the C240.
- The tool loads the 256 shards once per generation (15 MB at g1) from the site
  (`/map/g1/docpaths/`) or a local copy.
- A hit with no page record counts as "not on map" (a page from after the build).
- Topic → region, topic size: `meta.json`; topic centers: `topic_graph.json`.

### 4.4 Aggregates (T5)

Windows W: 24 h, 7 d, 30 d, all. One run builds all four from the daily tables.

| Output | Rule | Source |
|---|---|---|
| Demand heat per topic, absolute and lift | H2: distinct pages at their best rank, $w_r = (1/r)/H_n$, each query counts 1; lift = query share / page share (corpus-map §3.3, §3.4) | `hits` + map join |
| Region heat | the sum of its topics | `meta.json` |
| Distinct sessions per topic | `client_key` per day (the anonymous key changes each day) | `queries` |
| Top queries | count by `query_norm`, distinct client keys, first and last seen, mean top-1 score, top topics of the hits | `queries`, `hits` |
| Query hotspots (clusters) | V2: clusters of the text vectors (same meaning, other words), each with its count, its members and the topics of its hits | `qvec.text` |
| Gaps | V2: queries with response confidence `low`, placed on the map (§4.5) | needs the log change L1 (§5.4) |
| Latency | p50, p95 of `timings_ms` per window | `queries` |

Default filters: `tier = owner` records are left out of the heat (the owner's tests are not
demand); a toggle shows them. Each window counts a query at most once per session
(corpus-map §3.2).

### 4.5 A query on the map (V2)

```mermaid
flowchart LR
  QV["qvec.visual (mean of word rows)"] -- "cosine to topic centroids (320-d, owner only)" --> NT["nearest topic"]
  HT["hits + H2 weights"] --> HP["hit-weighted position<br/>(always available)"]
  NT --> POS["query mark"]
  HP --> POS
```

- Hit-weighted position: the $w_r$-weighted mean of the hits' (x, y). It needs no vectors and
  works for every record. It shows where the results are, not where the query is.
- Nearest topic from the query vector: it shows where the query is, also when the results are
  poor (the Gaps layer). It needs the g1 topic centroids (967 × 320 f32, about 1.2 MB) from the
  map build. They are not public; the file stays in the owner data folder.
- Open risk from corpus-map §3.2: the mean of the query rows may not land near the pages it
  matches. The test (the 50 benchmark queries against their ground-truth pages) comes before
  this layer is shown.

## 5. Phases

```mermaid
flowchart LR
  V0["V0 report (local)"] --> V1["V1 owner map view (local)"] --> V2["V2 clusters + gaps"] --> V3["V3 site owner route (A1)"]
  L1["L1 log writer change<br/>(after the freeze)"] --> V2
  V3 --> V4["V4 Work heat, public export"]
```

| Phase | What the user sees | Work | Runs on | Needs |
|---|---|---|---|---|
| V0 | A local HTML report: top queries, the topic table (heat, lift, sessions), the 967 topic centers as circles sized by heat, latency | `ownerlog sync`, `build`, `report`; a new folder `ownerlog/` with its own venv (like `mapbuild/`) | Mac | the user's go; nothing else |
| V1 | The real map with a heat layer (topic colors by heat or lift), the query list linked to the map, the footprint of one past query | `web/` owner route (lazy chunk) that reads the export files from `ownerlog serve` on 127.0.0.1; the heat layer is the P4 layer that the public map uses later | Mac (`vite dev`) | V0 |
| V2 | Query hotspots (clusters), gaps on the map | text-vector clusters; centroid file; the §4.5 test | Mac | L1 for gaps; the centroid file (a small read from the map build output, on the user's go) |
| V3 | The same views at the site, from any browser, with MFA | scheduled aggregation in AWS, owner exports in the private bucket, `/api/owner/*`, `openapi/owner-v1.yaml` | AWS | freeze over, the user's go per deploy |
| V4 | Work heat (tiering), the public heat export | candidate ids in the log (a `server-search` change), the public export with k, bands, cadence (corpus-map §3.5) | home + AWS | separate plans |

### 5.1 V0 first (the soonest useful version)

- One command: `ownerlog run --data ~/pdf-rag-owner` = sync + normalize + build + report.
- The report is one HTML file in the data folder. It is never published and never put in the
  repo.
- Size estimate: about 2 days of work with tests. Tests use synthetic records only (generated
  text and keys); no real log record goes into a test fixture.

### 5.2 V1 owner map view

- The `web/` owner route is a lazy chunk, as corpus-map §5.2 planned. In V1 its data source
  is `http://127.0.0.1:<port>` (`ownerlog serve`, bound to the loopback address only). In V3
  the source is `/api/owner/*`. The route code is the same; only the base URL changes.
- `ownerlog serve` serves the export files of the data folder read only. It serves no raw
  record.

### 5.3 V2 hotspots and gaps

- Clusters: agglomerative or HDBSCAN on the 384-d text vectors (cosine). At today's volume
  (hundreds of queries) the run takes seconds.
- Gaps: confidence `low` (< 0.4, `ConfidenceCalculator`). The records from before L1 have no
  confidence. For them, the view shows a proxy (the lowest 10 % of top-1 score in the window),
  marked "proxy". The proxy is checked against the real confidence when L1 records exist.

### 5.4 L1: log writer change (after the freeze, its own go)

Add to `worker.log_record`: the response `confidence`, `warnings`, `visual_depth`, and per hit
`rank` and `confidence`. About 200 bytes per record. Old records stay as they are.
This is a worker deploy on the C240, so it waits for the end of the freeze.

### 5.5 V3 site

- The aggregation job runs in AWS (a scheduled function, daily), not at home. Reason: the log
  is in AWS; the home host then needs no new credential that can read private data (§8, C2).
- Owner exports go to the private `pdf-rag-query-log` bucket, prefix `owner/` (§6, §8 C1).
- The owner route checks the Cognito JWT (group `owner`, MFA), as the existing `caller()` in
  `api.py` does for the `owner` tier.

### 5.6 Owner export files (the contract between V0/V1 and V3; proposal)

`<data>/exports/<map_generation>/<window>/`:

| File | Content | Holds query text or client keys |
|---|---|---|
| `topics.json` | per topic: absolute heat, lift, distinct sessions, queries | no |
| `regions.json` | per region: the sums | no |
| `queries.json` | top queries: text, count, distinct keys, first and last seen, top topics, request ids | **yes** |
| `footprints/<request_id>.json` | the hits of one query with (x, y, topic, weight) | no text; a request id |
| `clusters.json` (V2) | clusters: members (text), count, topics | **yes** |
| `gaps.json` (V2) | low-confidence queries: text, position, nearest topic | **yes** |
| `summary.json` | window, as-of time, record counts, latency | no |
| `countries.json` | searches and sessions per viewer country (heat rules), all searches; `unknown` for null or older records (added 2026-12-17, after the field went live) | no text; the countries of a small window can point to one session |
| `country/<CC>/` | summary, topics, regions, queries of one country (the country filter) | **yes** (queries) |

All files are owner data, including the ones without text: the heat of a small window can
point to one session (corpus-map §3.5). Only the separate public export (V4) is public.

## 6. Privacy: where the owner data lives and who reads it

```mermaid
flowchart TD
  LOG[("S3 log/ (site bucket)<br/>readers: account admin roles")] -- "SSO, read only" --> MAC[("Mac: ~/pdf-rag-owner/<br/>mode 700, FileVault<br/>reader: the owner")]
  MAC --> UI["local report / 127.0.0.1 view"]
  LOG -. V3 .-> FN["aggregation function<br/>(GetObject log/*)"] --> PB[("private bucket owner/<br/>readers: owner route, admin roles")]
  PB --> RT["/api/owner/* (Cognito owner, MFA)"]
  MAC -.->|"code + synthetic fixtures only"| REPO[("public repo")]
  MAC -.-x|"nothing from this tool"| PUB[("public site, public tiles, /heat/")]
```

| Data | Where | Who can read it |
|---|---|---|
| Raw records (query text, client key, vectors) | S3 `log/` (no expiry); the Mac mirror | account admin roles; the owner on the Mac |
| Normalized tables and owner exports | the Mac data folder; V3: the private bucket `owner/` | the owner; V3: the owner route and the admin roles |
| The tool's code, tests, this plan | public repo | everyone; no query text, no client key, no request id, no bucket name, no account id |

Rules:

- The data folder is outside every git work tree. The tool refuses a `--data` path inside a
  git work tree (`git rev-parse` check), so a mistake cannot stage owner data in the public repo.
- The tool prints counts only. It prints no query text, client key or request id to the
  terminal or a log unless the owner asks for one query by its request id.
- The UI shows each client key as a short alias per window (c1, c2, …); the full key on demand.
  Note: the account key is a stable hash of the Cognito `sub`, so the owner can link it to an
  account; the anonymous key changes each day.
- Nothing from this tool goes to the public site, a public tile or `/heat/`. The public heat
  (V4) is a separate export with k, bands and cadence (corpus-map §3.5).
- The search terms (search-terms-v1 §2, item 4) tell users that people who develop the service
  can read the log. This tool stays inside that statement.

## 7. Cost of S3 reads

Published us-east-1 prices (not checked against the Pricing API in this session):
GET \$0.0004 per 1,000; LIST \$0.005 per 1,000 (up to 1,000 keys each); data transfer out to
the internet \$0.09/GB after the account's free 100 GB per month. Record size 21 KB.

Today ≈ 200 searches per day (from §2; the site is new, so this number is not stable).
One daily incremental run reads one day of new records, and lists 2 tiers × 2 days:

| Volume | GETs per run | LISTs per run | GET + LIST per run | Data per run | GET + LIST per month |
|---|---|---|---|---|---|
| today, 200/day | 200 | 4 | \$0.0001 | 4.2 MB | \$0.003 |
| 10×, 2,000/day | 2,000 | 4–8 | \$0.0008 | 42 MB | \$0.03 |
| 100×, 20,000/day | 20,000 | about 44 | \$0.008 | 420 MB | \$0.25 (+ 12.6 GB/month transfer: inside the free 100 GB, else \$1.13) |

A full re-read of all records costs much more than the incremental run. Example: one year at
100× = 7.3 M records: GETs \$2.92, LISTs \$0.04, 153 GB transfer (about \$4.80 after the free
100 GB). The raw mirror (T2) prevents that: a rebuild reads the Mac copy, not S3.

At 100× the mirror grows by about 150 GB per year, too large for the Mac. Then (V3 or earlier)
one of these: a daily compaction in AWS (one gzip JSON-lines object per tier and day: GETs
fall by about 10,000×), or the aggregation moves into AWS (V3), where reads from S3 in the same
region have no transfer cost.

The writer side is not this tool's cost, but it scales the same way: one PUT per search
(\$0.005 per 1,000) = \$0.03/month today, \$3/month at 100×.

## 8. Decisions for the user

| # | Decision | Options | Recommendation |
|---|---|---|---|
| Q1 | Where it runs | local first, then site / site only / local only | **local first (Mac), then the site** (§3) |
| Q2 | First version | V0 HTML report first / go straight to V1 map view | **V0 first** (data in about 2 days; V1 reuses its files) |
| Q3 | The owner's own searches in the heat | left out by default / counted | **left out by default**, toggle to show |
| Q4 | Log writer change L1 (confidence, warnings, rank) | after the freeze / not | **after the freeze, its own go**; gaps use a marked proxy until then |
| C1 | Change to A1: owner exports in a "private S3 prefix" | a prefix `owner/` in the site bucket / the separate private `pdf-rag-query-log` bucket | **the separate bucket.** The site bucket is a CloudFront origin; a wrong behavior or bucket-policy change there could serve owner data. The separate bucket has no CloudFront origin and is empty today. |
| C2 | Change to corpus-map §5.2: "replay job (home)" writes the owner exports | home job / a scheduled function in AWS | **AWS for V3.** The log is already in AWS. A home job needs a new credential that can read private query data, and adds work to the C240. The local V0–V2 tool stays on the Mac. |

## 9. Rules for the build session

- Read only on S3 (`--profile pdf-rag`): LIST and GET of `log/` and `map/` only.
- No C240 access in V0–V1. V2 needs one small read (the centroid file) on the user's go.
- No query text, client key, request id, IP, bucket name or account id in the repo, a commit
  message, a PR, a test fixture or a message to another session.
- V3 is a deploy: each step needs the user's go, after the freeze.
