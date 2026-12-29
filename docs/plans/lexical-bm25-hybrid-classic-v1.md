# Plan: Lexical hybrid — "Classic" (client-side BM25 + Qdrant IDF) (v1, revision 3)

Status: **revision 3 verified against C240 production (2026-12-29); awaiting go-ahead**
Author drafted: 2026-07-06 · Revision 2: 2026-09-22 · Revision 3: 2026-12-29
Companion: [lexical-bm25-hybrid-neu-v1.md](lexical-bm25-hybrid-neu-v1.md) — learned-sparse variant that reuses this plan's spine

## Revision 3 — verified against C240 production (2026-12-29)

Revision 2 targeted the old R530 (188 GB RAM, Qdrant 1.13.4, 2.01M chunks, no auth, no public
REST search service). All of those changed in December 2026. Live inspection of C240 (`vector-store`)
and the current `main` codebase surfaced the following concrete deltas that must be reflected before
implementation:

| # | Revision 2 assumed | Current reality (2026-12-29, verified) | Consequence |
|---|---|---|---|
| R11 | R530 host (`188 GB` RAM, ~`35 GB` headroom); sparse `on_disk` anxiety. | **C240 (`vector-store`)**: `377 GiB` RAM (**`224 GiB` available**, `0 B` swap), 48-core Xeon, `tank/qdrant` `3.3 TB` free. | `index.on_disk: false` (RAM-resident sparse inverted index, ~6–9 GiB) is safe by default with >200 GiB headroom. |
| R12 | `dtic_archive`: `12,167` PDFs, `2,012,201` chunks (`~5 GB`), guessed `avg-len=150` and `~100` unique terms/chunk. | **`64,251` PDFs, `11,613,626` chunks (`29 GB` on disk, `8` segments), `4,905,369` pages (`5.8×` scale)**. Sampled `116,137` chunks (1% of `dtic_archive`): `mean_chars=603.0`, **`mean_toks=86.1`** (`p50=89`), **`mean_uniq=61.4`** (`p95=83`). | Set default `ingest.sparse.bm25.avg-len=90` (not `150`, which was `1.74×` too high). Sparse postings are `~39%` smaller per chunk than Rev 2 assumed; total RAM index ~6–9 GiB. |
| R13 | Qdrant `1.13.4`, no API keys. | **Qdrant `1.19.2`** with API key auth (`docker-compose.auth.yml`: `QDRANT_API_KEY` full key on `pdf-rag-http`, `SEARCH_QDRANT_API_KEY` read-only key on `pdf-rag-server-search`). | `QdrantClient` already attaches `api-key`; `GET /collections/{name}` and `POST /points/query` work under the read-only key. Re-probe sparse create/query/snapshot wire shapes on a scratch `v1.19.2` collection before coding. |
| R14 | "No REST search surface exists" (R9). | **`server-search` (`pdf-rag-server-search`, `127.0.0.1:8085`)** is the live public search service (`PublicSearchService`, `docker-compose.public.yml`), called by `pdf-rag-search-worker` → AWS Lambda → CloudFront, with `top_k` up to `100`. | 1. Exclude `LexicalBackfillService` in `server-search` `quarkus.arc.exclude-types` (read-only guard). 2. Keep `SparseEncoder` / `Bm25SparseEncoder` included in `server-search`. 3. Forward `INGEST_SPARSE_*` read/scoring envs in `docker-compose.public.yml`. 4. Add `ingest.sparse.prefetch-max` (`400` in `server-search`, matching `COLPALI_PREFETCH_MAX`) so `top_k=100` (`400` chunks) does not fan out to `2,000` prefetch candidates per leg. 5. `INGEST_SPARSE_ENABLED` gates *ingest/create* only; search auto-enables hybrid from collection schema so `server-search` needs no OpenAPI/broker/web change. |
| R15 | Hybrid search wired inside 1-arg `ChunkPipeline.searchChunks(req)` calling `embedder.embedOne`. | `FusionEngine.searchTraced` calls `chunks.embedQuery` once (capturing `t.text` for S3 query logs), then calls **2-arg `ChunkPipeline.searchChunks(req, float[] qv)`**. | Hybrid branch **must** live in the 2-arg `searchChunks(req, float[] qv)` so `qv` is reused without double-embedding. Also add the encoder-identity check (`info.sparseVectorNames().contains(sparse.vectorName())`) in `searchChunks`. |
| R16 | Single-threaded sequential backfill ("hours"). | At `11.61M` chunks (`5.8×` larger), single-threaded HTTP scroll+upsert (~1k pts/s) takes >3 hrs. | `LexicalBackfillService` partitions UUID space `[00..ff]` across `ingest.sparse.backfill.workers` (default `4`, tunable to `8`) parallel threads using the same Java `Bm25SparseEncoder` → ~25–45 min on C240. |
| R17 | Snapshot path assumed on Qdrant data volume. | `pdf-rag-qdrant` currently mounts **only** `/tank/qdrant -> /qdrant/storage`; `/qdrant/snapshots` is unmounted (container overlay rootfs on boot SSD `sda`). | Before Phase 3 swap, set `QDRANT__STORAGE__SNAPSHOTS_PATH=/qdrant/storage/snapshots` (or mount `/tank/qdrant-snapshots:/qdrant/snapshots`) so the ~75–80 GB of rollback + staging snapshots stay on `tank` (`3.3 TB` free), not boot SSD overlayfs. |
| R18 | Text warming / swap-window coordination not present in Rev 2. | `qdrant-warm.timer` runs every 5 min on C240 (`deploy/qdrant-warm/qdrant-warm.sh`) to keep `dtic_archive` mmap files warm; `pdf-rag-search-worker.service` polls DynamoDB live; broker caches keyed by `SEARCH_INDEX_GENERATION`. | Pause `pdf-rag-search-worker.service` during the ~2 min delete+recover swap; verify `qdrant-warm` reports `>=98%` resident after swap; bump `SEARCH_INDEX_GENERATION` (e.g. `dtic_archive-2026-12-29-lex`) and recreate `pdf-rag-server-search`. Also remove the duplicate `INGEST_CHUNK_SIZE_CHARS` line in C240 `/srv/pdf-rag/.env`. |

## Revision 2 — historical context (2026-09-22, R530 / Qdrant 1.13.4)

Revision 1 was written against a small, fresh-KB deployment. Since then the R530 held
`dtic_archive`: 12,167 PDFs, 2,012,201 chunks in a dense-only, unnamed-vector collection, joined by
doc id to `dtic_archive_pages` (934,834 pages, 18 consolidated segments). Six probes were run against
a scratch `qdrant/qdrant:v1.13.4` on 2026-09-22. Every claim below marked **(probed)** was observed
on that container (re-verify on `v1.19.2` in step 0 below).

| # | Revision 1 said | Reality on 1.13.4 | Consequence |
|---|---|---|---|
| R1 | Dense must become a *named* vector (`dense`) so the hybrid query can address it in `using`. | A collection may hold an **unnamed** dense vector plus `sparse_vectors`. A prefetch with no `using` (or `using: ""`) queries the unnamed vector. Upserts still accept the bare-array `vector` form. **(probed)** | Dense stays unnamed. `createCollection` gains an optional sparse block; `upsertPoints` keeps its shape; `CollectionInfo.dim()` keeps working (`config.params.vectors.size` is still present). The `ensureHybridCollection` "single-vector legacy" branch is gone. |
| R2 | Fusion wire shape `"query": {"rrf": {}}`. | The REST shape is `"query": {"fusion": "rrf"}` (or `"dbsf"`). `{"rrf":{}}` is rejected as a JSON format error. **(probed)** | Wire shape corrected. `dbsf` is a one-string config swap. |
| R3 | Qdrant RRF scores are tiny (~0.016), so ÷max is needed to reach [0,1]. | Scores are in (0, 1]: a hit at rank 1 in both legs scores 1.0, rank 1 in one leg 0.5, rank 2 in one leg 0.333. **(probed)** | ÷max stays, but for a different reason: it pins the top hit to 1.0 when it appears in one leg only, so `text_score_floor=1.0` keeps meaning "top hit". |
| R4 | (silent) A sparse vector might be added to an existing collection. | `PATCH /collections/{name}` with a new `sparse_vectors` entry fails: `Not existing vector name error`. PATCH **can** change index params of an existing sparse vector (`on_disk`, `full_scan_threshold`). **(probed)** | Fresh-collection rule confirmed. A **backfill** section is added: copy dense + payload into a new collection, add sparse, swap under the original name. |
| R5 | (silent) How a copied collection gets the original name. | Qdrant cannot rename. A snapshot **recovers under any target name** with the sparse config intact **(probed)**. Aliases resolve on `GET /collections/{alias}` but are absent from `GET /collections` **(probed)**, so `list_knowledge_bases` and `GET /kb` would not show the KB. | Swap by snapshot-recover, not alias. |
| R6 | (silent) Any KB name works for a rebuilt text collection. | `UuidV5.forSource(kbName, path)` keys the doc id on the **KB name**, and the chunk↔page join is by doc id. | A text re-ingest under a new KB name orphans 934,834 pages. The text collection must end up named exactly `dtic_archive`. `dtic_archive_pages` is never touched. |
| R7 | Qdrant issue #6735: IDF is not recomputed on delete. | On the toy collection, a sparse-only query's IDF-weighted score **did** change after a point delete **(probed, unindexed segment)**. Unverified for large indexed segments. | Caveat softened to "verify on the backfilled collection"; delete-before-upsert is now the normal ingest path (directory re-scan, upload replace), so the check matters more than in July. |
| R8 | `avg-len` default 150 tokens. | R530 still runs `INGEST_CHUNK_SIZE_CHARS=700`; text payload is sanitised (`TextSanitizer`) and stored clean. | Default holds. The backfill encodes `payload.text`, the same field a fresh ingest encodes, so backfilled and freshly ingested points are consistent. |
| R9 | REST search surface "if present". | There is none (`server-http/.../rest/` has ingest, upload, jobs, KB; no search). The eval harness calls `FusionEngine.search` with the 7-arg `SearchRequest`. | `use_lexical` lands on the MCP tool, `SearchRequest`, `FusionEngine.withTopK`, and a new `EVAL_USE_LEXICAL` env for the runner. No REST work. |
| R10 | Memory not considered. | The R530 budget is committed: Qdrant ~62 GB anonymous + ~19 GB int8 pooled + ARC 24 GiB + ingest JVM 48 GB of 188 GB. Search is CPU-bound (5.2 core-s per pooled query). | Sparse index sizing and `index.on_disk` are now design inputs; measure on the staging collection before the swap. |

Revision 1's core decisions stand: BM25 in pure Java, hashed term ids, saturated TF as the stored
value with IDF applied by Qdrant, dense⊕sparse fused **inside Qdrant** so the Java text⊕visual fusion
layer is untouched, and a `use_lexical` toggle for A/B measurement.

## Context

This work closes the one real gap the "does Weaviate beat us?" question surfaced: our text pipeline
(`ChunkPipeline` → `Embedder` → `QdrantClient.search`) is **dense-only**. Dense embeddings (bge) are
strong on paraphrase and weak on **exact terms, rare tokens, report numbers, contract numbers,
acronyms** — the tokens a DTIC user copies into a query. Qdrant ships sparse vectors and server-side
fusion; we have not wired them.

**Non-goals:** changing dense embeddings, chunking, the ColPali visual pipeline, the text⊕visual
fusion math, or anything in `<kb>_pages`.

## Goals

1. Text ingest still always writes a dense vector (unchanged when sparse is off).
2. When a KB was created with sparse enabled, the same ingest also writes a BM25 sparse vector
   (`text_bm25`) into the same `<kb>` collection, next to the unnamed dense vector.
3. Search on a sparse-enabled KB fuses dense+sparse in one `/points/query` call and hands the existing
   `FusionStrategy`/`ConfidenceCalculator` **one** ranked chunk list, exactly as the dense list today.
4. A per-call `use_lexical` flag (default true) forces dense-only on a hybrid KB for A/B measurement
   with the retrieval-eval harness.
5. **New:** an existing dense-only KB can be **backfilled** without re-extracting or re-embedding,
   and without touching its `_pages` collection, ending up under its original name.
6. All new wire shapes are unit-tested with WireMock, mirroring `QdrantClientTest`.

## Architecture decision: fuse server-side, not in Java (unchanged)

`FusionStrategy`, `RrfFusion`, `WeightedScoreFusion`, `ConfidenceCalculator`, `ResultDeduper`: zero
changes. Their tests pass verbatim; that is the proof the spine is non-invasive. The dense⊕sparse
fusion is Qdrant's, tuned by config (`rrf` | `dbsf`), not code.

## Data flow

```
INGEST (sparse-enabled KB)
  Chunk[] ──embedder.embed(embeddingText)──▶ dense float[]   ┐
        └──bm25.encodeDocument(text)───────▶ SparseVector    ├─▶ Point{id, dense, sparse?, payload} ─▶ upsertPoints(<kb>)
                                                              ┘
SEARCH (hybrid KB, use_lexical=true)
  query ─┬─ embedder.embedOne ──────▶ dense float[]  ┐
         └─ bm25.encodeQuery ───────▶ SparseVector   ├─▶ queryHybrid(<kb>) ─(Qdrant fusion)─▶ ranked hits ─▶ ÷max ─▶ List<SearchHit>
                                                      ┘                                                            │
                                                                                     FusionEngine (text⊕visual) ◀──┘
BACKFILL (existing dense-only KB, once)
  scroll <kb> (vectors+payload) ─▶ encodeDocument(payload.text) ─▶ upsertPoints(<kb>__lex) ─▶ snapshot ─▶ recover as <kb>
```

---

## Shared spine (Classic and Neu both build on this)

### 1. `SparseEncoder` interface + `SparseVector` *(new, `core/.../backend/qdrant/`)*

```java
public record SparseVector(int[] indices, float[] values) {
    public boolean isEmpty() { return indices == null || indices.length == 0; }
    public static SparseVector empty() { return new SparseVector(new int[0], new float[0]); }
}

public interface SparseEncoder {
    SparseVector encodeDocument(String text);   // stored at ingest and backfill
    SparseVector encodeQuery(String text);      // built at search
    default List<SparseVector> encodeDocuments(List<String> texts) { /* loop; Neu overrides with a batch call */ }
    boolean usesIdfModifier();                  // → sparse-vector config ("idf" or none)
    String vectorName();                        // named sparse key, default "text_bm25"
    boolean enabled();                          // ingest.sparse.enabled
}
```

`SparseEncoderProducer` selects one impl from `ingest.sparse.mode` (`bm25` now; `learned` when the Neu
plan lands). The batch default method is pulled forward from the Neu plan so the backfill and the
ingest loop share one call.

### 2. `QdrantClient` additions *(`core/.../backend/qdrant/QdrantClient.java`)*

**(a) Create with an optional sparse block.** Dense stays unnamed. **(probed)**

```java
public record SparseIndexConfig(boolean idf, boolean onDisk, Integer fullScanThreshold) {}

public void createCollection(String name, int dim) { createCollection(name, dim, null, null); }
public void createCollection(String name, int dim, String sparseName, SparseIndexConfig sparse) {
    Map<String,Object> body = new LinkedHashMap<>();
    body.put("vectors", Map.of("size", dim, "distance", distance));
    if (sparseName != null) {
        Map<String,Object> cfg = new LinkedHashMap<>();
        if (sparse.idf()) cfg.put("modifier", "idf");
        Map<String,Object> index = new LinkedHashMap<>();
        index.put("on_disk", sparse.onDisk());
        if (sparse.fullScanThreshold() != null) index.put("full_scan_threshold", sparse.fullScanThreshold());
        cfg.put("index", index);
        body.put("sparse_vectors", Map.of(sparseName, cfg));
    }
    // PUT /collections/{name}
}
```
Wire shape (probed, accepted by 1.13.4):
```json
{ "vectors": { "size": 384, "distance": "Cosine" },
  "sparse_vectors": { "text_bm25": { "modifier": "idf", "index": { "on_disk": false, "full_scan_threshold": 5000 } } } }
```

**(b) Ensure.** `ensureCollection(name, dim)` keeps its dim guard and its create-race tolerance. It
gains the sparse args and, when the collection exists, one new check: if sparse is requested and the
collection has no sparse vector, that is **not** an error — the caller logs a warning and writes
dense-only (an existing dense KB stays dense until it is backfilled; see §7). If the collection has a
sparse vector with a **different name** than the active encoder's, throw: the KB is bound to another
encoder (the Neu plan's rule, applied from day one).

**(c) Capability flag.**
```java
// CollectionInfo.Params: public Map<String,Object> sparse_vectors;   // absent on dense-only collections
public boolean hasSparseVectors() { ... }
public Set<String> sparseVectorNames() { ... }
```
`config.params.sparse_vectors` is present on hybrid collections and absent on dense-only ones **(probed)**.
This is the lexical analogue of the `<kb>_pages` visual-capability flag.

**(d) Upsert.** `Point` gains an optional sparse component; `upsertPoints` emits the map form only
when a point carries one **(probed: both forms accepted, may be mixed in one request)**:
```java
public record Point(String id, float[] vector, SparseVector sparse, Map<String,Object> payload) {
    public Point(String id, float[] vector, Map<String,Object> payload) { this(id, vector, null, payload); }
}
// sparse == null || empty  →  "vector": [ ...dense... ]                              (today's shape, byte-identical)
// else                     →  "vector": { "": [ ...dense... ], "text_bm25": { "indices": [...], "values": [...] } }
```
The empty-string key addresses the unnamed dense vector **(probed)**.

**(e) Hybrid query.** Same parse path as `queryMultistage` (factor the `QueryResponse → SearchHitRaw`
loop into a shared helper). The dense prefetch carries no `using`; `params.hnsw_ef` is accepted on it
**(probed)** and is wired to the same `COLPALI_PREFETCH_HNSW_EF`-style knob if search profiling wants it.
```java
public List<SearchHitRaw> queryHybrid(String collection, float[] dense, SparseVector sparse,
                                      String sparseName, int prefetchLimit, int topK,
                                      String fusion, Map<String,Object> filter)
```
Wire shape **(probed)**:
```json
{ "prefetch": [
    { "query": [<dense>], "limit": 25 },
    { "query": { "indices": [3,50,900], "values": [1.0,1.0,1.0] }, "using": "text_bm25", "limit": 25 } ],
  "query": { "fusion": "rrf" }, "limit": 5, "with_payload": true,
  "filter": { "must": [ { "key": "filename", "match": { "value": "x.pdf" } } ] } }
```
`filter` applies to both legs **(probed)**. `toQdrantFilter` is reused as-is.

**(f) Scroll** (new, for the backfill): `POST /collections/{name}/points/scroll` with
`with_vector: true, with_payload: true, limit, offset` → `(List<Point>, nextOffset)`. Returns the
dense vector as a bare array on dense-only collections **(probed)**.

**(g) Snapshot + recover** (new, for the swap): `POST /collections/{name}/snapshots?wait=true` →
snapshot name; `PUT /collections/{target}/snapshots/recover?wait=true` with
`{"location": "file:///qdrant/snapshots/<source>/<snapshot>"}`. The target name is free; the
recovered collection keeps its sparse config and answers hybrid queries **(probed)**.

**IDF semantics (unchanged):** with `modifier: "idf"` Qdrant scores each shared term as
`idf(term) · query_value · doc_value`. We store the **saturated TF** as the document value and **1.0**
as the query value; IDF comes once, from live collection statistics.

### 3. `ChunkPipeline` wiring *(`core/.../backend/qdrant/ChunkPipeline.java`)*

Inject `SparseEncoder sparse`. The collection schema is authoritative.

**Ingest** (`ingestChunks`, after `embedder.embed(...)`):
```java
qdrant.ensureCollection(req.kbName(), dim, sparse.enabled() ? sparse.vectorName() : null, sparseIndexConfig());
qdrant.ensurePayloadIndexes(req.kbName(), INDEXED_PAYLOAD_FIELDS);                 // unchanged
boolean writeSparse = sparse.enabled() && qdrant.getCollection(req.kbName()).hasSparseVectors();
List<SparseVector> sv = writeSparse ? sparse.encodeDocuments(chunks.stream().map(Chunk::text).toList()) : null;
// points.add(new Point(UuidV5.forChunk(docId, i), vectors.get(i), writeSparse ? sv.get(i) : null, payload));
// batching by ingest.qdrant.upsert-batch-size: unchanged (a sparse component adds ~1 KB per point)
```
When `sparse.enabled()` and the KB is dense-only, log one warning per ingest naming the backfill
endpoint. The `getCollection` call here is the one `ensureCollection` already makes; pass the
`CollectionInfo` back rather than fetching twice.

*Text choice (unchanged):* encode `c.text()` (clean stored text), not `c.embeddingText()`
(breadcrumb-prefixed). This is also what the backfill reads from `payload.text`, so both paths encode
the same string. `ingest.sparse.include-breadcrumbs` stays a deferred flag.

**Search** (`searchChunks(SearchRequest req, float[] qv)` — the 2-arg overload called by both
`searchChunks(req)` and `FusionEngine.searchTraced`):
```java
CollectionInfo info = qdrant.getCollection(req.kbName());
boolean hybrid = info != null
        && info.sparseVectorNames().contains(sparse.vectorName())
        && req.useLexical();
if (hybrid) {
    SparseVector sv = sparse.encodeQuery(req.query());
    if (!sv.isEmpty()) {
        int prefetch = topK * prefetchMultiplier;
        if (prefetchMax > 0) prefetch = Math.min(prefetch, prefetchMax);
        prefetch = Math.max(prefetch, topK);
        List<SearchHitRaw> raw = qdrant.queryHybrid(req.kbName(), qv, sv, sparse.vectorName(),
                                                    prefetch, topK, fusionMode, req.filter());
        // ÷max normalise (see §4), then the SAME SearchHit mapping as the dense branch
    }
    // else: empty sparse query (e.g. only 1-char punctuation) falls through to dense branch
} else {
    // existing dense branch: byte-for-byte unchanged
}
```
Notice three Revision 3 fixes here:
1. Reuses the caller's already-embedded `qv` (no double `embedder.embedOne` call under `FusionEngine.searchTraced`).
2. Checks `info.sparseVectorNames().contains(sparse.vectorName())` (encoder-identity guard from the Neu plan; a foreign sparse vector name logs a warning and degrades to dense rather than failing search).
3. Does **not** gate search on `ingest.sparse.enabled` — `ingest.sparse.enabled` gates new-KB creation and sparse writes only, so read-only `server-search` automatically uses `text_bm25` once `dtic_archive` has it.
4. `FusionEngine` already calls `pages.isEnabledFor(kb)` once per search (`GET /collections/<kb>_pages`); this adds one `GET /collections/<kb>`. A short-TTL capability cache remains a fast-follow.

### 4. Score normalisation (corrected rationale)

Qdrant's RRF fused score is in (0, 1] **(probed)**: `1/(1+rank)` summed over legs, so 1.0 means rank 1 in
both legs, 0.5 rank 1 in one leg. `ConfidenceCalculator` and `WeightedScoreFusion` treat
`text_score_floor=1.0` as "a top hit". Without normalisation a query whose best chunk matched only
lexically (0.5) would read as medium-confidence text. **Divide each fused score by the batch max**:
top hit → 1.0, tail proportional, ranking order unchanged, both consumers stay in range with no floor
retune. Guard: `maxFused <= 0` → all 0. With `dbsf` the range differs; the same ÷max applies.

### 5. `use_lexical` A/B toggle & `server-search` integration

- `SearchRequest`: add `boolean useLexical` as the last component, default true in the 5-arg
  convenience ctor and in a 7-arg compat ctor. Call sites that build the full record today:
  `IngestTools.searchDocuments`, `FusionEngine.withTopK` (must pass it through),
  `PublicSearchService.search` (`server-search`, uses 7-arg compat ctor → `useLexical=true`),
  `RetrievalEvalRunner`, tests.
- `IngestTools.search_documents`: optional `@ToolArg Boolean use_lexical` (null → true).
- `RetrievalEvalRunner`: `EVAL_USE_LEXICAL` env (default true), so the A/B is two runs of the same
  test against the **same** KB: `EVAL_USE_LEXICAL=false` then `true`.
- **`server-search` (`pdf-rag-server-search`, `127.0.0.1:8085`):**
  - No public OpenAPI / broker / `web/` contract changes needed — public `/v1/search` always uses
    `useLexical=true` and automatically upgrades to hybrid once `dtic_archive` carries `text_bm25`.
  - Add `org.hayden.backend.qdrant.LexicalBackfillService` to `quarkus.arc.exclude-types` in
    `server-search/src/main/resources/application.properties` so the public search service stays
    strictly read-only.
  - Set `ingest.sparse.prefetch-max=${INGEST_SPARSE_PREFETCH_MAX:400}` in
    `server-search/src/main/resources/application.properties` (matching `COLPALI_PREFETCH_MAX=400`)
    and forward `INGEST_SPARSE_MODE`, `INGEST_SPARSE_FUSION`, `INGEST_SPARSE_PREFETCH_MULT`,
    `INGEST_SPARSE_PREFETCH_MAX`, and `INGEST_SPARSE_BM25_*` in `docker-compose.public.yml`.

---

## 6. Classic encoder — `Bm25SparseEncoder` (updated `avg-len` in revision 3)

`@ApplicationScoped`, pure CPU, no `@PostConstruct`. Tokenise: lowercase (`Locale.ROOT`), split on
`[^\p{L}\p{N}]+`, drop tokens shorter than `min-term-length`, no stopword list (IDF handles them).
Term id: `token.hashCode() & 0x7fffffff` (deterministic across JVMs; collisions sum, accepted).
Document value: `f·(k1+1) / (f + k1·(1 − b + b·docLen/avgLen))`. Query value: 1.0 per distinct term.
Defaults `k1=1.5`, `b=0.75`, **`avg-len=90` tokens** (measured 2026-12-29 across 116,137 sampled
chunks of `dtic_archive`: `mean_chars=603.0`, `mean_toks=86.1`, `p50_toks=89`, `mean_uniq=61.4`,
`p95_uniq=83`; replaces Rev 2's guessed `150`), `min-term-length=2`. Edge cases and their tests are
as in revision 1: empty → dense-only point, unicode, long chunk damped by `b`, collisions collapsed,
unseen query term contributes nothing.

**Determinism is now a migration invariant.** The backfill and every future ingest must produce the
same `(indices, values)` for the same text, or IDF statistics and query matching split across the
collection. One encoder, in Java, used by both paths. A Python backfill was considered and rejected
for this reason (re-implementing `String.hashCode()` and the tokenizer invites drift; the sidecar's
numpy-pooling parity test shows what it costs to keep two implementations aligned).

**IDF-on-delete caveat (softened):** issue #6735 says IDF is not recomputed on delete. On a toy
collection the score did update after a delete **(probed, unindexed segment)**. Delete-before-upsert is
now the normal path for directory re-scans and upload replaces, so verify on the backfilled
`dtic_archive`: sparse-only score for a fixed query before and after deleting one document. If it
drifts, the mitigation is an optimizer rebuild, not code.

---

## 7. Backfill an existing dense-only KB (updated for 11.61M chunks on C240)

**Why not re-ingest.** A text-only directory re-ingest into a new KB would re-run Tika on 64,251 PDFs
and re-embed 11.61M chunks, and — decisive — `UuidV5.forSource(kbName, path)` would mint new doc ids,
orphaning all 4,905,369 pages in `dtic_archive_pages` and `dtic_archive_pages_pooled`. The chunk text
and the dense vector already sit in the payload and vector of each point. Copy them.

**Why a copy at all.** Sparse vectors cannot be added to an existing collection via `PATCH` (probed
on 1.13.4; re-verify on 1.19.2 in step 0).

**Mechanism.** A Java admin service in `core` (`LexicalBackfillService`, excluded from `server-search`
via `quarkus.arc.exclude-types`) driven by a REST endpoint in `server-http` (the directory-ingest
pattern):

```
POST   /kb/{name}/lexical/backfill        → starts a background task, 409 if one is running
GET    /kb/{name}/lexical/backfill        → { phase, workers, pointsRead, pointsWritten, error }
```

Phases:

1. **Stage (parallel UUID-partitioned).** Create `<name>__lex` with the source's dim (`384`),
   `on_disk_payload: true`, `hnsw_config` matching `dtic_archive` (`m=16`, `ef_construct=100`,
   `on_disk=false`), `optimizers_config.indexing_threshold=200000`, and the active encoder's sparse
   config (`ensureCollection` + `ensurePayloadIndexes`). Partition the UUIDv5 key space `[00..ff]`
   into `ingest.sparse.backfill.workers` (default `4`, power of 2, tunable to `8`) disjoint half-open
   intervals `[lo, hi)`. Each worker scrolls `<name>` in pages of `ingest.sparse.backfill.page-size`
   (1000) with vectors and payload, encodes `payload.text` via the exact Java `Bm25SparseEncoder`,
   and upserts into `<name>__lex` in batches of `ingest.qdrant.upsert-batch-size`. Point ids, payloads
   and dense vectors are copied verbatim, so the chunk↔page join and payload indexes are unchanged.
   Restart = rerun from the start; upserts are idempotent by id. Points with empty `text` get a
   dense-only point.
2. **Verify.** Wait for `<name>__lex` `status == "green"` and `update_queue.length == 0`. Exact
   counts equal (`points/count` with `exact: true`: `11,613,626 == 11,613,626`). `sparseVectorNames()`
   on the staging collection is `[text_bm25]`. Run sparse-only and hybrid probe queries, verify the
   IDF-on-delete check on 1.19.2, and record staging disk size and sparse-index RSS.
3. **Swap (operator-driven, brief ~2 min maintenance window on C240):**
   - **Pre-req (snapshot path):** ensure `pdf-rag-qdrant` writes snapshots to `tank`
     (`QDRANT__STORAGE__SNAPSHOTS_PATH=/qdrant/storage/snapshots` or dedicated `/tank/qdrant-snapshots`
     mount — NOT container overlay rootfs on `sda`).
   - Pause `pdf-rag-search-worker.service` so public traffic returns clean `home_offline` rather than
     503 errors mid-swap (confirm no active ingest jobs).
   - Snapshot `dtic_archive` (rollback copy, ~29 GB) → snapshot `dtic_archive__lex` (~45–50 GB) →
     delete `dtic_archive` → recover `dtic_archive` from the staging snapshot → verify exact count
     (`11,613,626`) + `status == "green"` + `sparse_vectors.text_bm25` → run `qdrant-warm` and
     verify `>=98%` resident → bump `SEARCH_INDEX_GENERATION` (e.g. `dtic_archive-2026-12-29-lex`)
     and recreate `pdf-rag-server-search` → restart `pdf-rag-search-worker.service` → smoke-test live
     `/v1/search` → delete `dtic_archive__lex` and snapshots once verified.
   - `dtic_archive_pages`, `dtic_archive_pages_pooled`, and `/tank/map/g2` are completely untouched.

**Sizing for `dtic_archive` on C240 (`11,613,626` chunks, empirically derived 2026-12-29):**

| Item | Estimate | Basis |
|---|---|---|
| Current `dtic_archive` on disk | **`29 GB`** (measured) | `11,613,626` points, 8 segments, `tank/qdrant` (`3.3 TB` free) |
| Dense vectors read + write | `11.61M × 1,536 B ≈ 17.8 GB` | bge-small, 384 dims, f32 |
| Payload read + write | `~11 GB` (`8.10 GB` text in `chunks.jsonl`) | `mean_chars=603.0` + metadata |
| Sparse BM25 payload written | `~5.7 GB` | `11.61M × 61.4` mean unique terms × `8 B` |
| Total `dtic_archive__lex` on disk | `~42–48 GB` | ~`75–80 GB` peak snapshot temp space on `tank` during swap |
| Sparse inverted index, RAM (`on_disk: false`) | **`~6–9 GiB`** | `7.13 × 10⁸` postings × `8 B` + structure; C240 has **`224 GiB` available** |
| Backfill wall clock (`4–8` workers) | **`~25–45 min`** | Parallel UUID-sharded scroll+encode+upsert (vs ~3.2 hrs single-threaded) |

**Memory and CPU at search time.** On C240 (48-core Xeon, `224 GiB` RAM available, `qdrant-pooled` on
NVMe handling visual prefetch in `~580–620 ms`), the RAM-resident BM25 inverted-index lookup over
~5–15 query terms adds `~20–50 ms` to the text leg (`~100–800 ms` today). Measure hybrid vs dense
text latency on C240 across cold and warm queries before flipping the default, and ensure `vm.swappiness`
or a post-backfill `swapoff -a && swapon -a` leaves `0 B` in swap so `qdrant-pooled` stays unswapped.

---

## Configuration *(`core/src/main/resources/application.properties`, `docker-compose*.yml`, CLAUDE.md)*

```properties
# --- Lexical (sparse) channel ------------------------------------------------
ingest.sparse.enabled=${INGEST_SPARSE_ENABLED:false}            # gates new-KB hybrid creation + sparse writes (NOT search)
ingest.sparse.mode=${INGEST_SPARSE_MODE:bm25}                   # bm25 | learned (Neu plan)
ingest.sparse.vector-name=text_bm25
ingest.sparse.fusion=${INGEST_SPARSE_FUSION:rrf}                # rrf | dbsf  (Qdrant "query": {"fusion": ...})
ingest.sparse.prefetch-multiplier=${INGEST_SPARSE_PREFETCH_MULT:5}
ingest.sparse.prefetch-max=${INGEST_SPARSE_PREFETCH_MAX:0}      # 0 = uncapped in core; server-search sets 400
ingest.sparse.index.on-disk=${INGEST_SPARSE_INDEX_ON_DISK:false}
ingest.sparse.index.full-scan-threshold=${INGEST_SPARSE_FULL_SCAN_THRESHOLD:5000}
ingest.sparse.backfill.page-size=${INGEST_SPARSE_BACKFILL_PAGE:1000}
ingest.sparse.backfill.workers=${INGEST_SPARSE_BACKFILL_WORKERS:4}
ingest.sparse.bm25.k1=${INGEST_SPARSE_BM25_K1:1.5}
ingest.sparse.bm25.b=${INGEST_SPARSE_BM25_B:0.75}
ingest.sparse.bm25.avg-len=${INGEST_SPARSE_BM25_AVGLEN:90}      # measured mean_toks=86.1 on 11.61M DTIC chunks
ingest.sparse.bm25.min-term-length=${INGEST_SPARSE_BM25_MINLEN:2}
```

## Testing (plain JUnit 5 + WireMock, beans by reflection)

- **`Bm25SparseEncoderTest`** — as revision 1 (tokenise, term id determinism, BM25 math by hand,
  length damping, query values 1.0, empty, collisions).
- **`QdrantClientTest`** additions, asserting captured request JSON:
  - `createCollection_withSparse_sendsUnnamedDenseAndSparseBlock` (`vectors.size`,
    `sparse_vectors.text_bm25.modifier == "idf"`, `index.on_disk`).
  - `upsertPoints_withSparse_usesMapFormWithEmptyKey`; `upsertPoints_noSparse_isUnchanged` (bare array).
  - `queryHybrid_sendsFusionRrf_noUsingOnDense_andParsesHits`; `queryHybrid_dbsf`.
  - `getCollection_detectsSparseCapability` / `_denseOnlyHasNone`.
  - `scroll_returnsPointsAndNextOffset`; `snapshot_and_recover_sendExpectedPaths`.
- **`ChunkPipelineTest`** — hybrid ingest writes both vectors; hybrid search normalises ÷max with top
  == 1.0; `use_lexical=false` takes `/points/search`; dense-only KB + sparse enabled → warning, dense path;
  foreign sparse name → throws.
- **`LexicalBackfillServiceTest`** — WireMock scroll of two pages → encoded upserts to the staging
  collection with identical ids and payloads; empty-text point → dense-only; progress view.
- **Regression guard:** `RrfFusionTest`, `WeightedScoreFusionTest`, `ConfidenceCalculatorTest`,
  `ResultDeduperTest` unchanged and green.

## Verification (end-to-end)

0. **Qdrant `1.19.2` wire probe:** on a temporary local `qdrant/qdrant:v1.19.2` container (never
   production), confirm unnamed dense + `sparse_vectors.text_bm25` (`modifier: "idf"`), mixed upsert
   shapes, `POST /points/query` with `fusion: "rrf"` and `"dbsf"`, read-only key access on hybrid
   `/points/query`, and `snapshots/recover` under a target name.
1. `mvn test` green across `core`, `server-http`, and `server-search` (confirming `server-search`
   builds cleanly with `LexicalBackfillService` excluded and `Bm25SparseEncoder` included).
2. Local stack (`scripts/up.sh`), `INGEST_SPARSE_ENABLED=true`: ingest an identifier-rich PDF into a
   fresh KB; `GET /collections/<kb>` shows `sparse_vectors.text_bm25`; a scroll with vectors shows both
   vectors on a point. A rare exact-term query with `use_lexical=true` surfaces the chunk that
   `use_lexical=false` misses.
3. Backfill a small dense-only local KB end to end with `workers=4`, including the snapshot swap, and
   diff exact counts and a sample of point ids/payloads before and after.
4. **C240 (`vector-store`), `dtic_archive` (`11,613,626` chunks):**
   - Configure `QDRANT__STORAGE__SNAPSHOTS_PATH=/qdrant/storage/snapshots` (on `tank`) before swap.
   - Run Phase 1 backfill into `dtic_archive__lex` (4–8 UUID-sharded workers); record points/s,
     staging disk size, and sparse-index RSS; run the IDF-on-delete check on 1.19.2.
   - Benchmark hybrid vs dense latency on `dtic_archive__lex` vs `dtic_archive` (cold and warm,
     `top_k=5`, `10`, `100`).
   - Pause `pdf-rag-search-worker.service` → snapshot rollback + staging → delete `dtic_archive` →
     recover from staging snapshot → verify `11,613,626` exact count + `green` → run `qdrant-warm` →
     bump `SEARCH_INDEX_GENERATION` + recreate `pdf-rag-server-search` → flush swap if needed →
     resume `pdf-rag-search-worker.service` → verify live `/v1/search`.
5. Eval: build a 20–40 query DTIC gold set weighted toward report/accession numbers (`AD*`), contract
   numbers, `MIL-STD-*`, system codes (`AN/*`), acronyms, and rare technical terms (plus queries
   sampled from S3 `log/`). Run `RetrievalEvalRunner` twice (`EVAL_USE_LEXICAL=false` / `true`).

## Files to touch

- **New:** `SparseVector`, `SparseEncoder`, `SparseEncoderProducer`, `Bm25SparseEncoder`,
  `LexicalBackfillService` (`core`), `LexicalBackfillResource` (`server-http`), their tests.
- **Edit:** `QdrantClient` (sparse create/ensure, `Point.sparse`, `queryHybrid`, scroll, snapshot,
  `CollectionInfo.sparse_vectors`), `ChunkPipeline` (ingest + 2-arg `searchChunks(req, qv)` hybrid
  branch), `SearchRequest`, `FusionEngine.withTopK`, `PublicSearchService` (verify 7-arg compat ctor),
  `IngestTools`, `RetrievalEvalRunner`, `KnowledgeBaseSummary` (add `lexicalIndexEnabled`, surfaced
  by `list_knowledge_bases` and `GET /kb`), `core/src/main/resources/application.properties`,
  `server-search/src/main/resources/application.properties` (`exclude-types` + `prefetch-max=400`),
  `docker-compose.yml` (forward `INGEST_SPARSE_*` + `QDRANT__STORAGE__SNAPSHOTS_PATH`),
  `docker-compose.public.yml` (forward `INGEST_SPARSE_*` read/scoring envs), `CLAUDE.md`,
  `docs/components/qdrant-client.md`, `docs/architecture.md`, `docs/eval/retrieval-eval.md`.

## Rollout sequencing

0. Wire-probe `qdrant/qdrant:v1.19.2` locally (confirm sparse + auth + snapshot-recover).
1. Spine + Classic encoder (`avg-len=90`) + `use_lexical` + `server-search` wiring + tests. Shippable,
   no new infra, default `INGEST_SPARSE_ENABLED=false`.
2. Parallel UUID-sharded `LexicalBackfillService` + local end-to-end swap rehearsal.
3. C240: deploy updated `pdf-rag-http` + `pdf-rag-server-search`, stage `dtic_archive__lex`, measure
   size/RSS/latency, swap during brief worker pause. `dtic_archive_pages`, `dtic_archive_pages_pooled`,
   and `/tank/map/g2` stay untouched throughout.
4. DTIC gold set → eval A/B → tune `k1`/`b`/`avg-len`, decide `rrf` vs `dbsf`.
5. Flip `INGEST_SPARSE_ENABLED=true` by default once lift is shown. New KBs are hybrid from creation.
6. Fast-follow (separate plans): parallelize `FusionEngine` text + visual Qdrant calls, add a
   US-origin cross-encoder reranker (`nvidia/llama-nemotron-rerank-1b-v2` or
   `llama-nemotron-rerank-vl-1b-v2`) on `big-dumb`, and only revisit the Neu plan (learned sparse) if
   BM25 + reranker recall still leaves gaps.

## Open questions / deferred decisions

- **Qdrant `1.20+` native full-text payload BM25:** if we upgrade Qdrant past `1.19.2` first, check
  whether native BM25 on a `text` payload index meets recall/scoring needs without a collection copy;
  otherwise proceed with the `1.19.2` sparse-vector backfill above (proven, zero Qdrant upgrade risk).
- **Breadcrumbs in lexical text.** Default clean `text`; `include-breadcrumbs` if heading-term recall lags.
- **Capability cache.** One extra `GET /collections/<kb>` per search; cache only if latency shows it.
- **Automate the swap?** v1 documents it as an operator procedure; a `POST .../lexical/swap` follows if
  more than one KB needs it.
- **`avg-len` auto-derivation** from `ingest.chunk.size-chars` at startup — nice-to-have.
- **Duplicate documents.** The backfill copies the collection as-is; the ingest planner's content-hash
  identity (decision D) is orthogonal and can run before or after.
