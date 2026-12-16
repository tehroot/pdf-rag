# QdrantClient

`core/.../backend/qdrant/QdrantClient.java` (~730 lines). The only place
we encode Qdrant's REST shape. Plain `java.net.http.HttpClient` + Jackson,
same pattern as `Embedder`, `ColPaliClient`, and `OpenWebUiClient`.

One exception: the multivector page upserts go over gRPC by default, through
`QdrantGrpcUpserter` (`core/.../backend/qdrant/QdrantGrpcUpserter.java`,
~210 lines), with REST as the fallback. See
[`QdrantGrpcUpserter`](#qdrantgrpcupserter--multivector-upserts-over-grpc) below.

## What it does

Fourteen public methods covering the endpoints both pipelines need:

| Method | Endpoint | Use |
|--------|----------|-----|
| `listCollections()` | `GET /collections` | List collection names. |
| `getCollection(name)` | `GET /collections/{name}` | Metadata, or `null` on 404. |
| `createCollection(name, dim)` | `PUT /collections/{name}` | Single-vector collection with Cosine distance. |
| `ensureCollection(name, dim)` | get + create | Idempotent helper; rejects dim mismatch. |
| `deleteCollection(name)` | `DELETE /collections/{name}` | Idempotent on 404. |
| `deleteByDocId(coll, docId)` | `POST /collections/{name}/points/delete?wait=true` | Filtered delete on the indexed `doc_id`; false on 404. Backs replace-on-reingest + document deletion. |
| `countDocuments(coll)` | `POST /collections/{name}/facet` | Distinct `doc_id` count (exact, saturates at 10k); null on 404. Backs `/kb` document counts. |
| `ensurePayloadIndexes(coll, fields)` | `GET` + `PUT /collections/{name}/index?wait=true` | Diff `payload_schema`, create only missing indexes. See below. |
| `upsertPoints(coll, points)` | `PUT /collections/{name}/points?wait=true` | Single-vector upsert. |
| `search(coll, vec, topK, filter)` | `POST /collections/{name}/points/search` | Single-vector ANN search with optional payload filter. |
| **`createMultivectorCollection(name, namedVectors)`** | `PUT /collections/{name}` | Multivector collection with named vectors, MAX_SIM, binary quantization. |
| **`ensureMultivectorCollection(name, namedVectors)`** | get + create | Idempotent; rejects single-vector existing collections. |
| **`upsertMultivectorPoints(coll, points)`** | gRPC `Points/Upsert` (default) via `QdrantGrpcUpserter`; falls back to `PUT /collections/{name}/points?wait=true` | Multivector upsert with `{name: float[][]}` per point. |
| **`queryMultistage(coll, prefetches, rerank, query, limit, filter)`** | `POST /collections/{name}/points/query` | Prefetch + rerank multistage query. |

Bold = added for the visual pipeline.

## Configuration

| Key | Env | Default |
|-----|-----|---------|
| `ingest.qdrant.url` | `QDRANT_URL` | `http://localhost:6333` |
| `ingest.qdrant.api-key` | `QDRANT_API_KEY` | *(empty)* |
| `ingest.qdrant.distance` | — | `Cosine` |
| `ingest.qdrant.connect-timeout-seconds` | — | `10` |
| `ingest.qdrant.request-timeout-seconds` | — | `120` |
| `ingest.qdrant.upsert-batch-size` | `INGEST_QDRANT_UPSERT_BATCH` | `128` |
| `ingest.qdrant.multivector-upsert-batch-size` | `INGEST_QDRANT_MULTIVECTOR_UPSERT_BATCH` | `8` |
| `ingest.qdrant.upsert-transport` | — | `grpc` (`rest` sends the multivector upserts as JSON on the base URL) |
| `ingest.qdrant.grpc-host` | — | `auto` (= the host of `ingest.qdrant.url`) |
| `ingest.qdrant.grpc-port` | — | `6334` |

The three gRPC keys affect only `upsertMultivectorPoints`; every other
method is REST. `grpc-host` uses the sentinel `auto` rather than an empty
default on purpose: SmallRye Config treats an empty `defaultValue` as no
value and refuses to start (that took the ingest service down for ~10 min on
2026-09-18, see [../plans/sidecar-throughput-v1.md](../plans/sidecar-throughput-v1.md)).
The gRPC path reuses `ingest.qdrant.api-key` and
`ingest.qdrant.request-timeout-seconds`.

Auth: `api-key` header (Qdrant's convention, not `Authorization: Bearer`).
Empty for local; set for Qdrant Cloud.

## Single-vector ops (text pipeline)

Basic shapes:

- `createCollection(name, dim)` → `PUT /collections/{name}` body
  `{"vectors": {"size": dim, "distance": "Cosine"}}`
- `upsertPoints` → batched point list with `vector: [...]` per point
- `search` → POST `/points/search` with cosine query

`ensureCollection` checks for dim mismatch and throws — protects against
switching `EMBED_MODEL` without re-creating the collection.

## Payload indexes

Without payload indexes, Qdrant evaluates `doc_id` / `filename` filters by
scanning every point — functional but O(collection). Both pipelines call
`ensurePayloadIndexes` on every ingest, right after their ensure-collection
step:

```java
public void ensurePayloadIndexes(String collection, Map<String, String> fieldSchemas)
```

```mermaid
sequenceDiagram
    participant P as ChunkPipeline / ColPaliPipeline
    participant Q as QdrantClient
    participant S as Qdrant

    P->>Q: ensurePayloadIndexes(kb, {doc_id: keyword, …})
    Q->>S: GET /collections/{kb}
    alt collection missing (404)
        Q-->>P: no-op (race with delete; next ingest retries)
    else exists
        S-->>Q: CollectionInfo incl. payload_schema
        loop each field NOT in payload_schema
            Q->>S: PUT /collections/{kb}/index?wait=true<br/>{"field_name", "field_schema"}
            Note over Q,S: 4xx "already exists" tolerated<br/>(concurrent indexer)
        end
    end
```

The diff against `payload_schema` (now parsed on `CollectionInfo`) makes the
common case — all indexes already present — cost nothing beyond the GET that
the ensure-collection flow performs anyway. Fields indexed:

| Collection | keyword | integer |
|---|---|---|
| `<kb>` (chunks) | `doc_id`, `filename` | `chunk_index`, `page_start`, `page_end` |
| `<kb>_pages` | `doc_id`, `filename` | `page_number` |

Because this runs at ingest time, a pre-existing collection gets its indexes
on the *next* ingest into it; an idle collection stays unindexed until then
(or index it manually with the same `PUT`).

## Multivector ops (visual pipeline) — NEW

### `MultiVectorConfig`

```java
public record MultiVectorConfig(int size, String distance, String comparator,
                                 boolean hnswEnabled, boolean binaryQuantize) {
    public static MultiVectorConfig pooled(int size);              // ANN-indexed, no quantization
    public static MultiVectorConfig originalRerankOnly(int size);  // HNSW disabled, binary quant
}
```

Two presets cover the typical ColPali setup:
- `pooled(dim)` for `pooled_rows` / `pooled_cols` — HNSW enabled, no
  quantization. Used as the fast ANN prefetch stage.
- `originalRerankOnly(dim)` for the `original` full-resolution vectors —
  `hnsw_config.m=0` (HNSW disabled, rerank-only), binary quantization with
  `always_ram=true`, and `on_disk=true`: the full vectors are mmap-served
  from disk, so RAM holds only the BQ codes (~1 bit/dim) and the pooled
  prefetch vectors. Without `on_disk`, Qdrant keeps vectors RAM-resident by
  default — at ~1.6 MB/page (320-dim × ~1280 tokens) a mid-size corpus
  demands tens of GB of mandatory RAM. Rerank reads hit the page cache warm.

### `createMultivectorCollection(name, namedVectors)`

Wire shape:

```
PUT /collections/<name>
{
  "vectors": {
    "original": {
      "size": 128,
      "distance": "Cosine",
      "multivector_config": {"comparator": "max_sim"},
      "hnsw_config": {"m": 0},
      "quantization_config": {"binary": {"always_ram": true}}
    },
    "pooled_rows": {
      "size": 128,
      "distance": "Cosine",
      "multivector_config": {"comparator": "max_sim"}
    },
    "pooled_cols": { /* same as pooled_rows */ }
  }
}
```

`multivector_config.comparator: "max_sim"` is the ColBERT late-interaction
scoring: for each query token, find the maximum dot-product against any
document patch token; sum those maxes; that's the document score.

### `ensureMultivectorCollection(name, namedVectors)`

Idempotent. If the collection doesn't exist → create. If it does:
- If the existing collection has a single `vectors.size` (it's a regular
  single-vector collection at the name we want), throw — shape mismatch.
- Otherwise: no-op. (We don't deeply validate the named-vector layout
  matches; Qdrant will reject upserts with a clear error if the named
  vectors don't line up.)

### `upsertMultivectorPoints(coll, points)`

```java
public record MultiVectorPoint(String id,
                                Map<String, float[][]> vectors,
                                Map<String, Object> payload);
```

Transport dispatch:

```java
if ("grpc".equalsIgnoreCase(upsertTransport) && grpcUpserter != null) {
    try {
        grpcUpserter.upsert(collection, points);
        return;
    } catch (IngestException e) {
        LOG.warnf("gRPC upsert into '%s' failed (%s); falling back to REST for this batch", ...);
    }
}
// ... REST PUT below
```

With `ingest.qdrant.upsert-transport=grpc` (the default) the batch goes to
`QdrantGrpcUpserter`. A gRPC failure (connection refused, deadline, server
error — anything the upserter wraps in `IngestException`) is logged at WARN
and the same batch is written over REST, so a broken gRPC setup is visible
but never fails a job. `upsert-transport=rest` skips gRPC without a rebuild.

**Callers must batch small** (`ColPaliPipeline` batches by
`ingest.qdrant.multivector-upsert-batch-size`, default 8 — mirroring how
`ChunkPipeline` batches by `upsert-batch-size` on the text side). Qdrant
bounds one call by `service.max_request_size_mb` (32 by default) on both
transports. A ColQwen2-class page point serializes to ~1.5–2 MB of JSON, and
a 4-page batch of 1,344 × 320 float32 vectors is about 7 MB over gRPC — an
unbatched whole-document upsert fails on any non-trivial PDF, *after* the
render and GPU-embed cost is already spent. Raise the server setting before
raising the batch size.

REST wire shape (the fallback, and the whole path when `upsert-transport=rest`):

```
PUT /collections/<name>/points?wait=true
{
  "points": [
    {
      "id": "uuid-here",
      "vector": {
        "original":     [[v1...], [v2...], ...],
        "pooled_rows":  [[r1...], [r2...], ...],
        "pooled_cols":  [[c1...], [c2...], ...]
      },
      "payload": { ... }
    }
  ]
}
```

`wait=true` — synchronous from the caller's perspective. Without it, the
upsert returns immediately but indexing happens asynchronously, leading to
the Qdrant analogue of the Open WebUI async-processing race. The gRPC path
sets `UpsertPoints.wait = true` for the same reason.

### `QdrantGrpcUpserter` — multivector upserts over gRPC

`@ApplicationScoped`, injected into `QdrantClient`. One public method:

```java
public void upsert(String collection, List<QdrantClient.MultiVectorPoint> points);
```

Why: the REST upsert writes every float as decimal text (about 20 MB of
JSON per 4-page call at 1,280 × 320 per page) and Qdrant parses it back.
Measured on the R530 (2026-09-18,
[../plans/sidecar-throughput-v1.md](../plans/sidecar-throughput-v1.md)):
Qdrant at 350–550% CPU and most queue workers waiting on the upsert; after
the switch, upsert 0.20 s/page (from 0.44–0.54), Qdrant ~110% CPU, ingest
JVM resident heap ~20 GB (from ~50 GB). Over gRPC the vectors travel as
packed float32 in protobuf on one multiplexed HTTP/2 connection — nothing
is formatted or parsed.

Internals:

- **Dependency:** the official `io.qdrant:client` 1.13.0 (version tracks the
  server), plus `grpc-protobuf` / `grpc-stub` / `grpc-netty-shaded` /
  `protobuf-java` on the compile classpath because the upserter builds the
  protobuf messages directly (the client declares them runtime-only).
- **Connection:** lazily built on the first upsert —
  `QdrantGrpcClient.newBuilder(host, grpcPort, false)` (plaintext), with
  `withApiKey` when `ingest.qdrant.api-key` is set. Host is `grpc-host`, or
  the REST URL's host when `auto`. Closed in `@PreDestroy`.
- **Conversion** (`toPointStruct`, static, package-tested): each
  `MultiVectorPoint` becomes a `PointStruct`. The id is a UUID `PointId`
  when it parses as one, else a numeric id. Each named `float[][]` becomes
  a `Vector` with the rows flattened into `data` and `vectors_count` = number
  of rows (`multiVector`). Payload values map to Qdrant's `JsonWithInt.Value`
  (`toValue`): null / String / Boolean / integral → integer / other Number →
  double / Map → Struct / Iterable → ListValue / anything else → its
  `toString`.
- **Call:** `UpsertPoints{collection, points, wait=true}` via
  `upsertAsync(...).get(request-timeout-seconds)`. `ExecutionException`,
  `TimeoutException` and `InterruptedException` (interrupt flag re-set) are
  wrapped in `IngestException` — which is what `QdrantClient` catches to
  fall back to REST.

Everything else — collections, payload indexes, deletes, searches, the
chunk (text) upserts — stays on the REST path. Qdrant serves both ports on
the same data, so the two transports mix freely.

### `queryMultistage(coll, prefetches, rerankUsing, rerankQuery, limit, filter)`

> **Out of date (2026-10-15):** this section omits `hnsw_ef`, oversampling and the
> rerank `params` (C1). The current request and its costs are in
> [query-path.md](query-path.md).

The unified Qdrant 1.10+ query API:

```
POST /collections/<name>/points/query
{
  "prefetch": [
    {"query": [[...], ...], "using": "pooled_rows", "limit": 100},
    {"query": [[...], ...], "using": "pooled_cols", "limit": 100}
  ],
  "query": [[...], ...],
  "using": "original",
  "limit": 10,
  "with_payload": true,
  "filter": {"must": [{"key": "source", "match": {"value": "..."}}]}
}
```

Qdrant executes the prefetches against pooled vectors (fast HNSW), unions
the candidates, then reranks against the full-resolution `original` vectors
(slow but accurate). Net effect: ~13× faster than original-only search with
near-identical quality.

```java
public record PrefetchSpec(String using, float[][] query, int limit);

public List<SearchHitRaw> queryMultistage(String collection,
                                          List<PrefetchSpec> prefetches,
                                          String rerankUsing,
                                          float[][] rerankQuery,
                                          int limit,
                                          Map<String, Object> filter);
```

Filter shape is the same flat-map → `{must: [...]}` translation as
`search()`. Passing null / empty filter omits the field entirely.

### Split query methods (P5 step 5f)

| Method | Request | Returns |
|---|---|---|
| `queryBatchIds(coll, searches, filter, timeout)` | `POST /collections/{coll}/points/query/batch`: one search per `PrefetchSpec` (same `params` as a prefetch stage), the flat filter on each, `with_payload`/`with_vector` false; `timeout` overrides the request timeout | the ids of each search, in score order; an error when the result count differs |
| `queryByIds(coll, using, query, ids, filter, limit, rescore)` | `POST /collections/{coll}/points/query`: `filter.must = [has_id(ids)] + the flat filter`, `params.quantization.rescore`, `with_payload` true | the hits; no call for an empty id list |

Second instance: `new QdrantClient(url, key, connectS, requestS, mapper,
upserter, transport)` (non-CDI; `PooledQdrant` builds it). `MultiVectorConfig`
has two more components, `int8Quantize` and `hnswM` (the 6-argument
constructor keeps the old form), and `createMultivectorCollection` /
`ensureMultivectorCollection` take an optional `optimizers_config` map.

## DTOs

All `@JsonIgnoreProperties(ignoreUnknown = true)` because Qdrant adds fields
across versions.

- `CollectionSummary(name)` — list item.
- `CollectionInfo` — get response (single-vector dim accessor;
  `dim()` returns null for multivector collections because the JSON shape
  there is `vectors: {name1: {...}, name2: {...}}` which doesn't fit the
  single-`size` parse).
- `SearchHitRaw(id, score, payload)` — search/query result row.

## Failure modes

| Case | Throws |
|------|--------|
| Qdrant unreachable | `IngestException("I/O error calling Qdrant ...", IOException)`. |
| Non-2xx | `IngestException("Qdrant METHOD URL returned HTTP X: <body>")`. |
| 401/403 (Qdrant Cloud) | Same; fix `QDRANT_API_KEY`. |
| `getCollection` on missing | Returns null (not exception). |
| `deleteCollection` on missing | No-op (404 treated as success). |
| `ensureCollection` dim mismatch | Clear "dim=X but Y produced" message. |
| `ensureMultivectorCollection` on existing single-vector | Clear "is configured as single-vector" message. |
| Malformed JSON response | `IngestException("Failed to parse Qdrant response: ...")`. |
| gRPC upsert fails (unreachable port 6334, deadline, server error) | Logged at WARN; the batch is retried over REST. Only a REST failure after that surfaces as `IngestException`. |

## Why it's like this

- **Plain `HttpClient` over qdrant-java-client.** Same as everywhere else.
  Smaller dep surface, easier to mock with WireMock, easier to reason about
  HTTP shapes.
- **…except the multivector upserts, which use the official gRPC client.**
  That is the one call where JSON formatting and parsing of millions of
  floats per batch was the measured bottleneck. Scope is deliberately
  narrow (one method), the REST path stays as the fallback, and
  `upsert-transport=rest` reverts without a rebuild.
- **Multivector methods separate from single-vector.** The wire shapes
  differ enough (named vectors as objects vs single vector as array) that
  two surfaces are clearer than one with type-dispatched branches.
- **Preset factories on `MultiVectorConfig`.** Hand-building the named
  vector config is error-prone (HNSW config, quantization config, distance,
  comparator all have to line up). The two presets cover 99% of the ColPali
  use case.
- **`wait=true` everywhere.** Synchronous semantics. Async upsert is faster
  but creates a subtle race where a search immediately after upsert may
  miss the new points.
- **`getCollection` returns null on 404, but `deleteCollection` treats 404
  as success.** Asymmetric on purpose: callers of `getCollection` want to
  know "exists or not"; callers of `deleteCollection` want "ensure not".
- **HTTP/1.1 pinned.** Qdrant itself speaks HTTP/2 fine on the REST port,
  but we pin for consistency with the rest of the project and to guard
  against a future reverse-proxy deployment that doesn't grok h2c.

## Tests

`QdrantClientTest` (17 tests):

Single-vector (8):
- `listCollections`, `getCollection_null_on_404`, `getCollection_parses_dim`,
  `ensureCollection_creates_when_missing`, `ensureCollection_rejects_dim_mismatch`,
  `upsertPoints_sends_expected_body`, `search_passes_filter_and_parses_hits`,
  `sends_api_key_header_when_configured`.

Multivector (9):
- `createMultivectorCollection_sendsExpectedBody`
- `ensureMultivectorCollection_createsWhenMissing`
- `ensureMultivectorCollection_rejectsExistingSingleVectorCollection`
- `ensureMultivectorCollection_existingMultivector_noOps`
- `upsertMultivectorPoints_sendsNamedVectorBody`
- `queryMultistage_sendsExpectedShape_andParsesHits`
- `queryMultistage_emptyPrefetch_omitsField`
- `queryMultistage_invalidParams_throws`
- `multiVectorConfig_presets_haveExpectedShape`

WireMock fixtures verify the exact JSON body shape sent on the wire.

`QdrantGrpcUpserterTest` (5 tests, no server — protobuf conversion only):
`multiVector_flattensRowsAndCountsThem`, `multiVector_emptyIsZeroRows`,
`pointId_uuidAndNumeric`, `toValue_mapsJavaTypesToQdrantJsonWithInt`,
`toPointStruct_carriesNamedMultivectorsAndPayload`. The live gRPC round trip
is verified by deployment (see the plan's outcome table), not by a unit test.
