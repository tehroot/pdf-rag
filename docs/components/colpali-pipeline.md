# ColPaliPipeline

`core/src/main/java/org/hayden/backend/qdrant/ColPaliPipeline.java` (~270
lines). The visual side of the Qdrant backend — owns the `<kb>_pages`
collection and the page-image storage. Used by `QdrantBackend` as a
collaborator (NOT a `Backend` of its own).

## What it does

For ingest: renders each page of a PDF, stores the PNG bytes outside Qdrant,
calls the ColPali sidecar to produce multi-vector embeddings, and upserts
those into a `<kb>_pages` multivector collection.

For search: embeds the query through the sidecar, runs Qdrant's multistage
prefetch+rerank query against the page collection, maps raw hits to `PageHit`
records.

For inspect: retrieves the stored PNG by `(kbName, docId, pageNumber)` and
returns it as base64 + dimensions.

## Where it sits

```
QdrantBackend.ingest
    ├──► ChunkPipeline.ingestChunks         (always runs)
    └──► ColPaliPipeline.ingestPages         (if enable_visual_index=true)
            │
            ├──► PageRasterizer    (PDF → PNG bytes)
            ├──► TextLayerProbe    (page text_quality 0|1|2)
            ├──► PageImageStore    (PNG → filesystem)
            ├──► ColPaliClient     (HTTP → Python sidecar; base64 float32 vectors back)
            └──► QdrantClient      (multivector upsert → <kb>_pages; gRPC by default, REST fallback)
```

## Interface

```java
@ApplicationScoped
public class ColPaliPipeline {
    // capability check — used by QdrantBackend and FusionEngine
    public boolean isEnabledFor(String kbName);
    public boolean sidecarHealthy();

    // ingest
    public PagesIngestResult ingestPages(IngestRequest req, FetchedFile file, String docId);

    // search
    public List<PageHit> searchPages(SearchRequest req);

    // admin
    public DropResult dropVisualIndex(String kbName);

    // inspect_page support
    public InspectPageResult inspectPage(String kbName, String docId, int pageNumber);
    public byte[] getRenderedPage(String kbName, String docId, int pageNumber);

    public static String pagesCollectionName(String kbName);   // → "<kbName>_pages"

    public record PagesIngestResult(String collection, String docId,
                                     int pageCount, int vectorDim);
    public record DropResult(boolean collectionDropped, int filesRemoved);
}
```

Injected dependencies:
- `PageRasterizer` — PDF → PNG bytes
- `TextLayerProbe` — per-page text_quality classification
- `ColPaliClient` — HTTP client for the sidecar
- `QdrantClient` — multivector collection ops
- `PageImageStore` — filesystem (or future S3) blob storage for PNGs

## Internals

### `isEnabledFor(kbName)` — the capability flag

Implicit state pattern: no separate metadata store, no flag table — visual
is on for a KB iff the `<kb>_pages` collection exists in Qdrant.

```java
return qdrant.getCollection(kbName + "_pages") != null;
```

`QdrantClient.getCollection` returns `null` on 404, so this is a one-call
boolean.

### `ingestPages(req, file, docId)` — the full pipeline

The `docId` is the load-bearing parameter — it must match what
`ChunkPipeline.ingestChunks` used for the same document, so chunks and pages
join cleanly at fusion time. `QdrantBackend.ingest` generates one UUID and
passes it to both pipelines.

```java
// 1. Render every page of the PDF to a PNG.
List<RenderedPage> rendered = rasterizer.renderAll(file);

// 2. Probe text quality per page (no OCR, just PDFBox text-stripper).
List<PageQuality> qualities = textLayerProbe.probe(file);
Map<Integer, Integer> qualityByPage = ...;   // index by page_number

// 3. Store PNGs out-of-band via PageImageStore.
List<String> imageKeys = new ArrayList<>();
for (RenderedPage page : rendered) {
    imageKeys.add(imageStore.store(kbName, docId, page.pageNumber(), page.pngBytes()));
}

// 4. Embed all pages via the sidecar (batched at ColPaliClient.batchSize).
//    Each PageEmbedding carries float[][] original / pooledRows / pooledCols,
//    already decoded from the wire encoding by the client.
List<PageInput> sidecarInputs = ...;
List<PageEmbedding> embeddings = sidecar.embedPages(sidecarInputs);
int vectorDim = embeddings.get(0).original()[0].length;

// 5. Ensure <kb>_pages multivector collection exists with three named vectors.
Map<String, MultiVectorConfig> named = new LinkedHashMap<>();
named.put("original",      MultiVectorConfig.originalRerankOnly(vectorDim));
named.put("pooled_rows",   MultiVectorConfig.pooled(vectorDim));
named.put("pooled_cols",   MultiVectorConfig.pooled(vectorDim));
qdrant.ensureMultivectorCollection(kbName + "_pages", named);

// 6. Build multivector points and upsert.
//    Point ID is UUID v5 of (docId, "page", pageNumber) — distinct from chunk IDs
//    so the two collections' ID spaces don't collide.
for each rendered+embedded page:
    payload = { doc_id, page_number, filename, source, source_type,
                content_type, text_quality, page_image_key,
                page_image_size_bytes, page_width, page_height,
                ...user-supplied metadata,
                embed_model: sidecar.getInfo().model_name }
    vectors = { original, pooled_rows, pooled_cols }
    pointId = UuidV5.forPage(docId, pageNumber)

for each slice of ingest.qdrant.multivector-upsert-batch-size points:
    qdrant.upsertMultivectorPoints(kbName + "_pages", slice);
    // → QdrantGrpcUpserter (packed float32 over gRPC, wait=true) when
    //   ingest.qdrant.upsert-transport=grpc (default); a gRPC failure is
    //   logged and that slice is re-sent over REST. See qdrant-client.md.
return PagesIngestResult(collection, docId, pageCount, vectorDim);
```

Three named vectors per page (production-recommended ColPali storage pattern
from Qdrant's blog):

- `original` — full-resolution (~1030 vectors × 128d per page). HNSW disabled
  (`m: 0`); binary quantization on. Used only for rerank.
- `pooled_rows` — row-averaged grid (~38 vectors × 128d). HNSW enabled. Fast
  ANN prefetch.
- `pooled_cols` — column-averaged grid. Same as rows but pooled by columns.

### `searchPages(req)` — multistage query

> **Out of date (2026-10-15):** this section omits `hnsw_ef`, oversampling and the
> rerank `params` (C1). The current request and its costs are in
> [query-path.md](query-path.md).

```java
float[][] queryVectors = sidecar.embedQuery(req.query());
int topK = req.topK();
int prefetchLimit = topK * 10;     // pool prefetch is wider than final

List<PrefetchSpec> prefetches = List.of(
    new PrefetchSpec("pooled_rows", queryVectors, prefetchLimit),
    new PrefetchSpec("pooled_cols", queryVectors, prefetchLimit));

List<SearchHitRaw> raw = qdrant.queryMultistage(
    pagesCollectionName(req.kbName()),
    prefetches,
    "original",          // rerank against full-resolution vectors
    queryVectors,
    topK,
    req.filter());

return raw.stream().map(r -> toPageHit(r)).toList();
```

Qdrant runs the two pooled prefetches in parallel, deduplicates candidates,
then reranks the union with full-resolution `MAX_SIM` against the original
vectors. Returns top-K accurately ranked results at a fraction of the
"search-everything-at-full-resolution" cost.

### `searchPagesDetailed(req, qv)` — the split query (P5 step 5f)

`searchPages(req, qv)` returns `searchPagesDetailed(req, qv).hits()`.
`searchPagesDetailed` returns `PageSearch(hits, warnings, path)`, where `path`
is `single`, `split` or `fallback`. `FusionEngine` adds the warnings to the
response.

```mermaid
flowchart TD
  A{"split-query on AND<br/>PooledQdrant.configured() AND<br/>filter keys in doc_id, filename, page_number?"} -- no --> S["today's multistage query on &lt;kb&gt;_pages<br/>path single"]
  A -- yes --> B["queryBatchIds on &lt;kb&gt;_pages_pooled<br/>(pooled instance, timeout 3 s)"]
  B -- "error / timeout / 404" --> F["today's multistage query<br/>+ SPLIT_FALLBACK_WARNING<br/>path fallback; splitStatus() = fallback for 60 s"]
  B -- ids --> U{"union empty?"}
  U -- yes --> E["no hits, no rerank call"]
  U -- no --> R["queryByIds on &lt;kb&gt;_pages: original, has_id(union) AND filter,<br/>rescore pinned (rerank-rescore)<br/>path split"]
```

A failure of the rerank (main instance) propagates as today; there is no
second try.

**Circuit breaker** (`ingest.colpali.split-fallback-hold-seconds`, default 30): an
instance fault of the pooled Qdrant (an I/O error, a timeout, an HTTP 5xx) opens it. While
it is open, searches skip the pooled instance and take the single-instance path at once,
still with the fallback warning; without it, each search during an outage first waits the
3 s split timeout (H7 fallback test). After the hold, one probe search tries the split
(half-open): success closes the breaker, a fault opens it again. A 404 (missing pooled
collection) or another 4xx does not open it. `QdrantClient` throws `QdrantHttpException`
(with the status code) for non-2xx answers, so the two cases can be told apart. The fixed warning text never contains "sidecar" (that maps to
`visual_unavailable`); server-search maps it to `visual_split_fallback`.

**Dual write** (`ingest.colpali.pooled-write`, with a configured pooled
instance): `ensureCollection` also creates `<kb>_pages_pooled`
(`QdrantClient.MultiVectorConfig.pooledOnDiskInt8`: f32 on disk, int8
`quantile` 0.99 `always_ram`, HNSW m 16; optimizer 18 segments, cap 100 GB;
payload indexes `doc_id`, `filename`, `page_number`). `ingestPages` writes
each batch to the main collection and then to the pooled one: the same
point ids, only `pooled_rows` + `pooled_cols`, and only the 3 payload
fields. A pooled failure fails the job; the retry rewrites both. `deleteDoc`
and `dropVisualIndex` also act on the pooled collection when an instance is
configured (also with the dual write off: the backfill can have written it).

`isEnabledFor` and `getPageCount` read only the main collection: it stays
the source of truth.

### `dropVisualIndex(kbName)` — admin path

Cross-store cleanup:

```java
// 1. Drop the Qdrant collection (idempotent — 404 is treated as success).
qdrant.deleteCollection(pagesCollectionName(kbName));

// 2. Recursively remove the KB's page-image directory.
int filesRemoved = imageStore.deleteForKb(kbName);

return new DropResult(collectionDropped, filesRemoved);
```

### `inspectPage(kbName, docId, pageNumber)` — image retrieval

```java
String key = FilesystemPageImageStore.keyFor(kbName, docId, pageNumber);
byte[] bytes = imageStore.retrieve(key);
if (bytes == null) return null;
int[] dims = readPngDimensions(bytes);   // decode width/height from PNG IHDR
return new InspectPageResult(kbName, docId, pageNumber, dims[0], dims[1],
                              Base64.getEncoder().encodeToString(bytes));
```

PNG dimensions are read directly from the IHDR chunk header (bytes 16-23,
big-endian int32s) — no need to decode the full image.

## Failure modes

| Case | Result |
|------|--------|
| Non-PDF input to `ingestPages` | `IngestException` from `PageRasterizer`. |
| Sidecar unreachable mid-ingest | `SidecarUnavailableException` (an `IngestException`) from `ColPaliClient` after its one retry, or on a balancer 502/503/504. The queue worker requeues the job without a retry penalty; a synchronous caller sees the exception. (`QdrantBackend.ingest` also pre-flights `sidecarHealthy()` and hard-fails before any work.) |
| Qdrant gRPC upsert fails | Logged by `QdrantClient`; the same batch is written over REST. Only a REST failure after that surfaces as `IngestException`. |
| Embeddings count ≠ rendered page count | `IngestException` ("Sidecar returned N embeddings for M rendered pages"). |
| Mismatched dim on existing collection | `IngestException` from `QdrantClient.ensureMultivectorCollection`. |
| Image-store write fails (disk full, perms) | `IngestException` from `FilesystemPageImageStore`. |
| `dropVisualIndex` called on KB with no visual index | Returns `{collectionDropped: false, filesRemoved: 0}` — idempotent, doesn't throw. |
| `inspectPage` called on missing key | Returns `null`. The tool layer translates to a clear error message. |

## Why it's like this

- **Collaborator, not a `Backend`.** Two reasons: (a) the visual side is
  always paired with text in v1 — there's no "ColPali-only KB" backend; (b)
  the agent surface should be one logical KB, not two-keys-per-document.
  Making `ColPaliPipeline` a regular CDI bean injected into `QdrantBackend`
  lets the orchestrator decide when to call it.
- **`<kb>_pages` suffix.** The collection's existence IS the "is visual
  enabled?" signal — no separate metadata. Operationally observable via
  `GET /collections` against Qdrant.
- **Images stored outside Qdrant.** A 1000-page corpus at 150 DPI is ~200MB
  of PNG. Putting that in Qdrant payload would bloat the WAL and snapshots
  dramatically. The `PageImageStore` abstraction lets us swap filesystem for
  S3-compatible later (vNext).
- **UUID v5 for page IDs, separate namespace from chunks.** Chunk point IDs
  are `UuidV5.forChunk(docId, chunkIndex)`; page IDs are
  `UuidV5.forPage(docId, pageNumber)`. Both stable and reproducible from the
  triple, no collision risk between the two collections.
- **`embed_model` recorded in payload.** When we later change the sidecar's
  model, we can identify points produced under the old model — and decide to
  re-ingest or accept the drift. Stored last in the payload (after
  user-supplied metadata's `putIfAbsent`) so the agent can't spoof it.
- **`textLayerProbe` invoked here, not in ChunkPipeline.** The text_quality
  signal needs to ride on the page payload so fusion's confidence
  calculation can read it. ChunkPipeline runs against extracted text, not
  pages directly, so this is the natural home.

## Tests

`ColPaliPipelineTest` (12 tests, WireMock for both Qdrant and sidecar):

- `isEnabledFor_falseWhenPagesCollectionMissing` / `…trueWhenPagesCollectionExists`
- `ingestPages_endToEnd_createsCollectionAndUpserts`
- `ingestPages_existingCollection_skipsCreate`
- `searchPages_embedsQuery_andRunsMultistage`
- `dropVisualIndex_dropsCollectionAndImageFiles`
- `dropVisualIndex_missingCollection_stillCleansImages`
- `getRenderedPage_returnsStoredBytes`
- `getRenderedPage_missing_returnsNull`
- `inspectPage_returnsBase64AndDimensions`
- `inspectPage_missing_returnsNull`
- `pagesCollectionName_appliesSuffix`

The test setup is involved (real `PageRasterizer` + `TextLayerProbe` +
`FilesystemPageImageStore` with a tmp dir + WireMock-backed sidecar and
Qdrant) because each plays a real role; no live services required.
