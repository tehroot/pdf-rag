# Code and host plan: the split query (P5 step 5f, draft 1)

Date: 2026-12-16. Status: **draft for the user's review; no code and no host change
before the go.** Architecture and evidence: [pooled-nvme-split-v1.md](pooled-nvme-split-v1.md)
(TF, TF2, TP2; decisions XFS on mdadm RAID 1, 2026-12-07). Place in P5:
[public-search-v2.md](public-search-v2.md) §6 (order 5a → 5f → 5b → 5c → 5d).

Decisions taken for this plan (user, 2026-12-16): the two-tier NVMe setup before the public
launch; the SN770 is wiped for it; source of truth **(a)**: the pooled vectors stay in
`dtic_archive_pages` as well, so a failure of the NVMe tier falls back to today's query.

## 1. What changes

```mermaid
flowchart LR
  subgraph APP["core (pdf-rag-http, server-search)"]
    CP["ColPaliPipeline"]
  end
  CP -- "1 prefetch batch (rows + cols)<br/>f32 rescore on NVMe" --> PQ["qdrant-pooled (NEW)<br/>&lt;kb&gt;_pages_pooled"]
  PQ -- "candidate ids" --> CP
  CP -- "2 rerank: original, has_id(ids), rescore false" --> MQ["qdrant (unchanged)<br/>&lt;kb&gt;_pages"]
  CP -. "fallback: today's multistage query" .-> MQ
  ING["ingestPages / deleteDoc / dropVisualIndex"] -- "write both (dual write)" --> PQ
  ING --> MQ
  subgraph NV["md0: RAID 1 SN770 + ADATA 2L422LAE14UP, XFS, read-ahead 64 KiB"]
    PQD[("/srv/qdrant-pooled")]
  end
  PQ --- PQD
```

| Concept | Component | Today | New |
|---|---|---|---|
| second Qdrant instance | compose service `qdrant-pooled` | none | same image and `QDRANT_VERSION` as `qdrant`; storage `/srv/qdrant-pooled` on md0; ports 127.0.0.1:6335 (REST), 6336 (gRPC); API key + read-only key (D12, same scheme as 5a) |
| second client | `QdrantClient` | one `@ApplicationScoped` bean, config `ingest.qdrant.*` | a second instance through a CDI producer with a qualifier `@Pooled`, config `ingest.qdrant-pooled.url` / `api-key` / timeouts; the gRPC upserter gets the same second instance |
| pooled collection | `ColPaliPipeline.ensureCollection` | `<kb>_pages` only | also `<kb>_pages_pooled` on `qdrant-pooled`: `pooled_rows`, `pooled_cols` (f32 on disk, int8 `always_ram`, HNSW m 16, 18 segments), payload index `doc_id`, `filename`, `page_number` |
| dual write | `ingestPages` | one upsert per batch | the same batch also to `<kb>_pages_pooled` (pooled vectors + the 3 payload fields, the same point id `UuidV5.forPage`), behind `ingest.colpali.pooled-write` |
| delete | `deleteDoc`, `dropVisualIndex` | `<kb>_pages` | both collections, under the existing per-doc lock |
| split read | `searchPages(req, qv)` | one multistage query | behind `ingest.colpali.split-query`: (1) `POST /points/query/batch` on `<kb>_pages_pooled` (two searches, the production params: `limit` = prefetch limit, `hnsw_ef` 128, `rescore` true, oversampling 2.0); (2) union of the ids; (3) `POST /points/query` on `<kb>_pages`, `using` `original`, `filter` = `has_id(union)` AND the request filter, `limit` = nPages, `params.quantization.rescore` false, payload as today |
| fallback | `searchPages` | — | on a pooled-instance error, a timeout (`ingest.qdrant-pooled.query-timeout-ms`, default 3,000) or a missing pooled collection: today's multistage query on `<kb>_pages`, plus the fixed warning code `visual_split_fallback` (public mapper allowlist) |
| filters | request filter | applied in the multistage query | applied in the prefetch only when it uses `doc_id`, `filename` or `page_number` (the pooled payload); any other filter key: the single-instance path |
| health | `/healthz` (server-search), MCP status | — | reports `split_query: on/off/fallback` |
| depth (§2a of v2) | `FusionEngine`, `ColPaliPipeline` | `nPages = 2 × top_k`, prefetch `10 × nPages` | `ingest.search.visual-max-pages` (200 with the split, 20 without) and `ingest.colpali.prefetch-max` (400): implemented in 5b, measured on the split |

## 2. Code changes

| File | Change |
|---|---|
| `core/.../qdrant/QdrantClient.java` | constructor usable for a second instance (url, key, timeouts as parameters; the CDI path unchanged); `queryBatch(collection, List<PrefetchSpec>)` → ids per search; `queryRerankByIds(collection, using, query, ids, filter, limit, rescore)` |
| `core/.../qdrant/PooledQdrant.java` (new) | producer of the `@Pooled` `QdrantClient`, null-safe when `ingest.qdrant-pooled.url` is empty (then split and dual write are off) |
| `core/.../qdrant/QdrantGrpcUpserter.java` | a second instance for the pooled upserts (the gRPC transport is the production default) |
| `core/.../qdrant/ColPaliPipeline.java` | ensure, dual write, delete, drop, split read, fallback, warning code |
| `core/src/main/resources/application.properties` | `ingest.qdrant-pooled.*`, `ingest.colpali.pooled-write` (default false), `ingest.colpali.split-query` (default false) |
| `server-search` | `PublicHitMapper` warning code `visual_split_fallback`; `/healthz` split status; YAML enum update |
| `docker-compose.yml` + C240 `.env` | service `qdrant-pooled` (not started by default on hosts without NVMe: a profile `pooled`) |
| tests (WireMock, plain JUnit) | `QdrantClientTest`: batch and has_id request shapes; `ColPaliPipelineTest`: dual write (both bodies), delete in both, split read (2 calls, ids union, filter AND), fallback on 500, on timeout and on a missing collection, filter outside the pooled payload → single path; MCP output unchanged with the flags off |
| docs | `docs/components/colpali-pipeline.md`, `query-path.md` (also fix the stale "no L2ARC on the C240"), `qdrant-client.md`, CLAUDE.md config table |

## 3. Host steps on the C240 (each with the user's go at the time, typed in the window of the session that runs it)

| Step | Action | Check |
|---|---|---|
| H1 | `apt install mdadm`; wipe the ADATA `2L422LAE14UP` (nvme1n1, the old `pftest` test file system; guard on the serial) | `mdadm --version`; no signature left on nvme1n1 |
| H2 | `mdadm --create /dev/md/pooled --level=1 --raid-devices=2 --bitmap=internal` on the SN770 (nvme0n1, wiped 2026-12-16) and nvme1n1, by-id paths; `mdadm.conf` + `update-initramfs` | `/proc/mdstat` shows `[UU]` after the resync |
| H3 | `mkfs.xfs`, mount `/srv/qdrant-pooled` (`noatime`, fstab by UUID, `nofail`), udev rule `read_ahead_kb` 64 on md, `mdmonitor` mail, monthly `check` timer, `fstrim.timer` | `blockdev --getra`; a test file read |
| H4 | D12 (step 5a) is done; start `qdrant-pooled` (compose profile `pooled`) with its keys | `/readyz` on 127.0.0.1:6335 |
| H5 | deploy the new `pdf-rag-http` with `pooled-write=true`, `split-query=false`: new ingest writes both collections from now on | an ingest of 1 test PDF lands in both |
| H6 | backfill: `scripts/pooled_backfill.py` (new; qdrant-client over gRPC to both local instances): scroll `<kb>_pages` with `with_vectors=[pooled_rows, pooled_cols]` and the 3 payload fields, upsert to `<kb>_pages_pooled`, batch 256, resumable by offset; read only on the main instance; after worker A's Qdrant reads and heavy CPU jobs end | exact counts equal (934,834 + new); a sample of 1,000 points: vectors equal bit for bit |
| H7 | wait for the optimizer (18 segments, HNSW built: status green); then `split-query=true` on `pdf-rag-http` and `server-search` | §4 gates |

The backfill reads about 78 GB of f32 vectors from `tank` and writes about 100 GB to md0
[estimate]. Worker A's map export read only `pooled_rows` at about 190 points per second
over REST; gRPC with both vectors is not measured: measure the first 10,000 points and
report the ETA before the full run.

## 4. Gates (before `split-query` stays on)

| Gate | Method | Pass |
|---|---|---|
| counts | exact count `<kb>_pages` vs `<kb>_pages_pooled` | equal |
| quality (tie-aware, decided 2026-12-15) | the 50 benchmark queries (the recall assets), split vs today's path, `top_k` 5 and 10; the same queries again with `rescore` true on both paths | for each query: the score sequences are equal within 1e-4 AND the ids strictly above the k-th score are the same set; with `rescore` true the lists are identical. Reported for information: raw top-1 and top-10 id agreement, and top-1 against R (TF2 numbers next to it) |
| latency, cold | drop the page cache of md0 and stop the L2ARC warm-up; 50 queries, 1 client | visual stage p50 ≤ 0.6 s (estimate 0.25–0.4 s) |
| latency, warm | the same queries again | p50 ≤ 0.3 s; **0.4 s since the ef decision of 2026-12-16** (below) |
| depth (5b) | `top_k` 10, 50, 100, cold and warm | `top_k` 100 visual stage p50 ≤ 2 s |
| fallback | stop `qdrant-pooled` during a query run | answers continue (slow) with `visual_split_fallback`; no error |
| RAM | `free -g` after the load | the extra int8 copy (about 19 GB) leaves ≥ 100 GB available |

Why the quality gate is tie-aware (user and coordinator, 2026-12-15): the rerank uses the
binary-quantized `original` with `rescore` false, so its scores are coarse and points can
tie. The multistage query and the `has_id` query return tied points in a different order;
today's production order among ties is already arbitrary. The local test on two Qdrant
1.19.2 containers (run doc, part 5f) gave equal score sequences in 40/40 queries, but raw
top-1 id agreement of only 0.90–0.95. A raw-id gate would fail with no fault.

**H7 result and decision (2026-12-16).** The gate above failed with no fault: 37–38/50 queries
tie-aware. The cause is not ties but the second HNSW graph: the pooled index, built with the
same settings (m 16, ef_construct 100, int8 quantile 0.99, 18 segments) in another insertion
order, finds slightly other `pooled_rows` candidates (prefetch recall@100 0.972 against 0.988
on the main instance; `pooled_cols` 0.990 against 0.991). Agreement with today's path is
therefore the wrong measure; quality is now measured against a **reference**: the rerank of
the exact prefetch candidates (the ground-truth top 100 of both pooled vectors), `top_k` 10.

| Setting | top-1 vs reference | top-10 overlap vs reference | warm p50 | true cold p50, `top_k` 10 / 100 |
|---|---|---|---|---|
| today, main instance, ef 128 | 0.980 | 0.988 | 0.234 s | not measurable without disturbing production (TF2 estimate: seconds on the HDDs) |
| split, ef 128 | 0.980 | 0.976 | 0.246 s | 0.332 / 0.497 s |
| split, rows ef 384, cols ef 128 | 1.000 | 0.988 | 0.322 s | 0.399 / 0.811 s |
| **split, ef 384 (chosen)** | **1.000** | **0.988** | 0.373 s | 0.457 / 1.083 s |

Decision (user, 2026-12-16): **ef 384 for both pooled vectors**, "margin over latency, until
query logs and user behavior show whether we get the expected results". It is config only:
`COLPALI_PREFETCH_HNSW_EF=384`. Side effect: the same value applies to the fallback path on the
main instance (slower when the pooled instance fails), and server-search needs the same value
when it runs as a C240 service (5b/5c). The warm gate is 0.4 s from now on; cold (≤ 0.6 s),
depth (`top_k` 100 ≤ 2 s) and RAM (131 GB available) pass. Revisit rows 384 / cols 128 (same
quality on 50 queries, 0.05 s faster warm) when there is query data.

## 5. Risks

- **Consumer NVMe without PLP.** A power loss during a write can corrupt recent data on
  both mirror halves. Mitigation: option (a): the main collection still holds every pooled
  vector, so a rebuild from `tank` (H6) restores the pooled instance. Later: two enterprise
  PLP drives on riser 2 (pooled-nvme-split-v1 §7).
- **ADATA `2L422LAE14UP` at 80 % available spare after 865 h.** Watch the spare each week
  (a `smartctl` check in the monitoring timer); replace it when it falls under 50 % or shows
  media errors. mdadm keeps serving from the SN770 meanwhile.
- **Two instances to upgrade.** Both follow `QDRANT_VERSION`; the upgrade procedure gets one
  line for the second instance.
- **Dual write failure.** If the pooled upsert fails after the main upsert, the job fails and
  retries (the upsert is idempotent by point id), as any other ingest failure.

## 6. Who does what

| Part | Proposal |
|---|---|
| H1–H4, H6, H7 host work and the backfill script | a new worker session D (5a and 5f host side), or the coordinator session with the user's go typed here |
| §2 code | worker B after the UI branch (the same area as the 5b depth change, so one worker avoids conflicts in `ColPaliPipeline`), or worker D |
| review | the coordinator, before each merge |
