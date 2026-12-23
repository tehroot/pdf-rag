package org.hayden.backend.qdrant;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.annotation.PostConstruct;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.ingest.IngestException;

import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Plain java.net.http client for Qdrant's REST API. We talk to /collections
 * (list/get/create), /points (upsert), and /points/search.
 *
 * <p>Auth: if {@code ingest.qdrant.api-key} is non-empty, we send it as the
 * {@code api-key} header (Qdrant Cloud's convention). Local Qdrant typically
 * runs without auth.
 *
 * <p>HTTP/1.1 is pinned for consistency with the rest of the project — Qdrant
 * itself speaks HTTP/2 fine over the REST port, but pinning avoids surprises
 * if the deployment ever sits behind a uvicorn-ish proxy.
 */
@ApplicationScoped
public class QdrantClient {

    private static final org.jboss.logging.Logger LOG = org.jboss.logging.Logger.getLogger(QdrantClient.class);

    @ConfigProperty(name = "ingest.qdrant.url")
    String baseUrl;

    @ConfigProperty(name = "ingest.qdrant.api-key", defaultValue = "")
    String apiKey;

    @ConfigProperty(name = "ingest.qdrant.distance", defaultValue = "Cosine")
    String distance;

    @ConfigProperty(name = "ingest.qdrant.connect-timeout-seconds", defaultValue = "10")
    long connectTimeoutSeconds;

    /**
     * Transport for the multivector page upserts: {@code grpc} (packed
     * float32 on port 6334, see {@link QdrantGrpcUpserter}) or {@code rest}
     * (JSON on the base URL). Everything else is always REST.
     */
    @ConfigProperty(name = "ingest.qdrant.upsert-transport", defaultValue = "grpc")
    String upsertTransport;

    @Inject
    QdrantGrpcUpserter grpcUpserter;

    @ConfigProperty(name = "ingest.qdrant.request-timeout-seconds", defaultValue = "120")
    long requestTimeoutSeconds;

    @Inject
    ObjectMapper objectMapper;

    private HttpClient http;

    /** CDI constructor: the fields come from {@code ingest.qdrant.*}. */
    public QdrantClient() {
    }

    /**
     * A second, non-CDI instance (the pooled-vector Qdrant of the split query,
     * see {@link PooledQdrant}). The CDI bean above stays the main instance.
     *
     * @param grpcUpserter     the upserter for this instance, or null for REST upserts
     * @param upsertTransport  {@code grpc} or {@code rest}, as {@code ingest.qdrant.upsert-transport}
     */
    public QdrantClient(String baseUrl, String apiKey, long connectTimeoutSeconds,
                        long requestTimeoutSeconds, ObjectMapper objectMapper,
                        QdrantGrpcUpserter grpcUpserter, String upsertTransport) {
        this.baseUrl = baseUrl;
        this.apiKey = apiKey;
        this.distance = "Cosine";
        this.connectTimeoutSeconds = connectTimeoutSeconds;
        this.requestTimeoutSeconds = requestTimeoutSeconds;
        this.objectMapper = objectMapper;
        this.grpcUpserter = grpcUpserter;
        this.upsertTransport = upsertTransport;
        init();
    }

    @PostConstruct
    void init() {
        this.http = HttpClient.newBuilder()
                .version(HttpClient.Version.HTTP_1_1)
                .connectTimeout(Duration.ofSeconds(connectTimeoutSeconds))
                .build();
    }

    // ---- collections --------------------------------------------------------

    public List<CollectionSummary> listCollections() {
        HttpRequest req = builder("/collections").GET().build();
        CollectionsListResponse parsed = sendForJson(req, new TypeReference<CollectionsListResponse>() {
        });
        if (parsed == null || parsed.result == null || parsed.result.collections == null) {
            return List.of();
        }
        return parsed.result.collections;
    }

    /**
     * Returns metadata for {@code name} or null if the collection does not exist.
     */
    public CollectionInfo getCollection(String name) {
        HttpRequest req = builder("/collections/" + encode(name)).GET().build();
        HttpResponse<byte[]> resp = sendRaw(req);
        if (resp.statusCode() == 404) {
            return null;
        }
        if (resp.statusCode() / 100 != 2) {
            throw new IngestException("Qdrant GET /collections/" + name + " returned HTTP "
                    + resp.statusCode() + ": " + new String(resp.body(), StandardCharsets.UTF_8));
        }
        CollectionInfoResponse parsed = readJson(resp.body(), new TypeReference<CollectionInfoResponse>() {
        });
        return parsed == null ? null : parsed.result;
    }

    /**
     * Delete a collection. Idempotent: 404 is treated as success (already gone),
     * any other non-2xx throws. Used by {@code drop_visual_index}.
     */
    public void deleteCollection(String name) {
        HttpRequest req = builder("/collections/" + encode(name))
                .DELETE()
                .build();
        HttpResponse<byte[]> resp = sendRaw(req);
        if (resp.statusCode() == 404) {
            return;
        }
        if (resp.statusCode() / 100 != 2) {
            throw new IngestException("Qdrant DELETE /collections/" + name + " returned HTTP "
                    + resp.statusCode() + ": " + new String(resp.body(), StandardCharsets.UTF_8));
        }
    }

    /**
     * Delete every point in {@code collection} whose {@code doc_id} payload
     * equals {@code docId}. Returns true if the collection existed (delete
     * issued), false on 404 (nothing to do). {@code doc_id} is payload-indexed,
     * so this is a fast filtered delete — used for replace-on-reingest and
     * explicit document deletion.
     */
    public boolean deleteByDocId(String collection, String docId) {
        Map<String, Object> body = Map.of("filter", toQdrantFilter(Map.of("doc_id", docId)));
        HttpRequest req = builder("/collections/" + encode(collection) + "/points/delete?wait=true")
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        HttpResponse<byte[]> resp = sendRaw(req);
        if (resp.statusCode() == 404) {
            return false;
        }
        if (resp.statusCode() / 100 != 2) {
            throw new IngestException("Qdrant POST /collections/" + collection
                    + "/points/delete returned HTTP " + resp.statusCode() + ": "
                    + new String(resp.body(), StandardCharsets.UTF_8));
        }
        return true;
    }

    /**
     * Exact number of points in {@code collection} with this {@code doc_id}
     * (payload-indexed). Returns 0 when the collection does not exist.
     */
    public long countByDocId(String collection, String docId) {
        Map<String, Object> body = Map.of(
                "filter", toQdrantFilter(Map.of("doc_id", docId)),
                "exact", true);
        HttpRequest req = builder("/collections/" + encode(collection) + "/points/count")
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        HttpResponse<byte[]> resp = sendRaw(req);
        if (resp.statusCode() == 404) {
            return 0L;
        }
        if (resp.statusCode() / 100 != 2) {
            throw new IngestException("Qdrant POST /collections/" + collection
                    + "/points/count returned HTTP " + resp.statusCode() + ": "
                    + new String(resp.body(), StandardCharsets.UTF_8));
        }
        CountResponse parsed = readJson(resp.body(), new TypeReference<CountResponse>() {
        });
        if (parsed == null || parsed.result == null) {
            throw new IngestException("Qdrant count for " + collection + " returned no result");
        }
        return parsed.result.count;
    }

    /**
     * Count distinct {@code doc_id} values in {@code collection} via the facet
     * API ({@code doc_id} is payload-indexed on every KB collection, which
     * facet requires). Returns null on 404 (collection doesn't exist).
     * Accurate up to {@link #DOC_COUNT_FACET_LIMIT} distinct documents; a KB
     * larger than that reports the limit (saturated, not wrong-by-much —
     * revisit with a scroll-based count if KBs ever get that big).
     */
    public Long countDocuments(String collection) {
        Map<String, Object> body = Map.of(
                "key", "doc_id",
                "limit", DOC_COUNT_FACET_LIMIT,
                "exact", true);
        // NOTE: facet lives at /collections/{name}/facet — NOT under /points
        // like search/delete/query (verified against a live v1.13.4).
        HttpRequest req = builder("/collections/" + encode(collection) + "/facet")
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        HttpResponse<byte[]> resp = sendRaw(req);
        if (resp.statusCode() == 404) {
            return null;
        }
        if (resp.statusCode() / 100 != 2) {
            throw new IngestException("Qdrant POST /collections/" + collection
                    + "/facet returned HTTP " + resp.statusCode() + ": "
                    + new String(resp.body(), StandardCharsets.UTF_8));
        }
        FacetResponse parsed = readJson(resp.body(), new TypeReference<FacetResponse>() {
        });
        if (parsed == null || parsed.result == null || parsed.result.hits == null) {
            return 0L;
        }
        return (long) parsed.result.hits.size();
    }

    private static final int DOC_COUNT_FACET_LIMIT = 10_000;

    public void createCollection(String name, int dim) {
        Map<String, Object> vectors = Map.of("size", dim, "distance", distance);
        Map<String, Object> body = Map.of("vectors", vectors);
        HttpRequest req = builder("/collections/" + encode(name))
                .header("Content-Type", "application/json")
                .PUT(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        sendExpectingSuccess(req);
    }

    /**
     * Idempotently create payload indexes on {@code collection}. Reads the
     * collection's current {@code payload_schema} and only issues
     * {@code PUT /collections/{name}/index} for fields not yet indexed, so the
     * common case (all indexes present) costs nothing beyond the GET the
     * caller's ensure-collection flow already performs.
     *
     * <p>No-ops when the collection doesn't exist (race with a concurrent
     * delete — the next ingest retries). Tolerates "already exists" 4xx
     * responses from concurrent indexers.
     */
    public void ensurePayloadIndexes(String collection, Map<String, String> fieldSchemas) {
        CollectionInfo info = getCollection(collection);
        if (info == null) {
            return;
        }
        Set<String> indexed = info.indexedFields();
        for (Map.Entry<String, String> e : fieldSchemas.entrySet()) {
            if (indexed.contains(e.getKey())) {
                continue;
            }
            Map<String, Object> body = Map.of(
                    "field_name", e.getKey(),
                    "field_schema", e.getValue());
            HttpRequest req = builder("/collections/" + encode(collection) + "/index?wait=true")
                    .header("Content-Type", "application/json")
                    .PUT(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                    .build();
            HttpResponse<byte[]> resp = sendRaw(req);
            if (resp.statusCode() / 100 != 2) {
                String respBody = new String(resp.body(), StandardCharsets.UTF_8);
                if (resp.statusCode() / 100 == 4 && respBody.contains("already exists")) {
                    continue;
                }
                throw new IngestException("Qdrant PUT /collections/" + collection + "/index"
                        + " (field " + e.getKey() + ") returned HTTP "
                        + resp.statusCode() + ": " + respBody);
            }
        }
    }

    public void ensureCollection(String name, int dim) {
        CollectionInfo existing = getCollection(name);
        if (existing == null) {
            try {
                createCollection(name, dim);
                return;
            } catch (IngestException e) {
                // Concurrent ingests race here: both GET null, both PUT create,
                // the loser gets a conflict. If the collection now exists, fall
                // through to the dim check below instead of failing the ingest.
                existing = getCollection(name);
                if (existing == null) {
                    throw e;
                }
            }
        }
        Integer existingDim = existing.dim();
        if (existingDim != null && existingDim != dim) {
            throw new IngestException("Collection '" + name + "' has dim=" + existingDim
                    + " but embeddings produced dim=" + dim
                    + ". Either delete the collection or change the embedding model.");
        }
    }

    // ---- multivector collections (ColPali / late interaction) ---------------

    /**
     * Configuration for one named vector in a multivector collection.
     *
     * @param size           per-token vector dimensionality (e.g. 128 for ColPali)
     * @param distance       similarity metric ({@code "Cosine"} / {@code "Dot"} / {@code "Euclid"})
     * @param comparator     multivector aggregation ({@code "max_sim"} is the only
     *                       value that makes sense for ColBERT-style late interaction)
     * @param hnswEnabled    when false, sets {@code hnsw_config.m=0} — disables ANN
     *                       indexing so this vector field is rerank-only (used for the
     *                       full-resolution {@code original} vectors in the
     *                       prefetch-then-rerank pattern)
     * @param binaryQuantize when true, adds {@code quantization_config.binary} with
     *                       {@code always_ram=true}; recovers most of the storage cost
     *                       of keeping the full-resolution vectors around
     * @param onDisk         when true, sets {@code on_disk=true} — vectors are served
     *                       from mmap'd files (page-cache warm) instead of mandatory
     *                       RAM residency. Essential for the full-resolution vectors:
     *                       they're rerank-only, and at ~1.6 MB/page a mid-size corpus
     *                       otherwise demands tens of GB of RAM
     * @param int8Quantize   when true, adds {@code quantization_config.scalar}
     *                       ({@code int8}, {@code quantile} 0.99, {@code always_ram=true},
     *                       the production values of {@code dtic_archive_pages}): the HNSW walk
     *                       reads the int8 copy in RAM, the f32 vectors stay on disk
     *                       for the rescore. Not together with {@code binaryQuantize}
     * @param hnswM          HNSW {@code m} when the field is indexed; null = the
     *                       collection default (16)
     */
    public record MultiVectorConfig(int size, String distance, String comparator,
                                     boolean hnswEnabled, boolean binaryQuantize,
                                     boolean onDisk, boolean int8Quantize, Integer hnswM) {

        public MultiVectorConfig {
            if (binaryQuantize && int8Quantize) {
                throw new IllegalArgumentException("binaryQuantize and int8Quantize are exclusive");
            }
        }

        /** The original six-field form: no int8 copy, default {@code m}. */
        public MultiVectorConfig(int size, String distance, String comparator,
                                 boolean hnswEnabled, boolean binaryQuantize, boolean onDisk) {
            this(size, distance, comparator, hnswEnabled, binaryQuantize, onDisk, false, null);
        }

        /** Pooled-vector preset of the split query's NVMe instance ({@code <kb>_pages_pooled}):
         *  HNSW {@code m} 16 over an int8 copy in RAM, f32 on disk for the rescore. The
         *  same layout as {@code dtic_archive_pages}' pooled vectors since 2026-09-23. */
        public static MultiVectorConfig pooledOnDiskInt8(int size) {
            return new MultiVectorConfig(size, "Cosine", "max_sim", true, false, true, true, 16);
        }

        /** Pooled-vector preset: ANN-indexed, no quantization, RAM-resident
         *  (small, and the prefetch stage is latency-critical). */
        public static MultiVectorConfig pooled(int size) {
            return new MultiVectorConfig(size, "Cosine", "max_sim", true, false, false);
        }

        /** Original-vector preset: HNSW disabled, binary quantization on
         *  (codes {@code always_ram}), full vectors on disk — the standard
         *  late-interaction layout: prefetch from RAM, rerank from mmap. */
        public static MultiVectorConfig originalRerankOnly(int size) {
            return new MultiVectorConfig(size, "Cosine", "max_sim", false, true, true);
        }
    }

    /**
     * Create a multivector collection with named vector fields. Each named vector
     * is configured independently — typically one full-resolution {@code original}
     * (rerank-only) plus one or more pooled variants (ANN-indexed) for the
     * prefetch+rerank query pattern.
     */
    public void createMultivectorCollection(String name, Map<String, MultiVectorConfig> namedVectors) {
        createMultivectorCollection(name, namedVectors, (Map<String, Object>) null);
    }

    /**
     * As {@link #createMultivectorCollection(String, Map)}, plus an
     * {@code optimizers_config} body when non-null (for example
     * {@code default_segment_number} 18 and {@code max_segment_size}, as on the
     * DTIC collections).
     */
    public void createMultivectorCollection(String name, Map<String, MultiVectorConfig> namedVectors,
                                            Map<String, Object> optimizersConfig) {
        if (namedVectors == null || namedVectors.isEmpty()) {
            throw new IngestException("createMultivectorCollection requires at least one named vector");
        }
        Map<String, Object> vectorsBody = new LinkedHashMap<>();
        for (Map.Entry<String, MultiVectorConfig> entry : namedVectors.entrySet()) {
            vectorsBody.put(entry.getKey(), renderMultiVectorConfig(entry.getValue()));
        }
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("vectors", vectorsBody);
        if (optimizersConfig != null && !optimizersConfig.isEmpty()) {
            body.put("optimizers_config", optimizersConfig);
        }
        HttpRequest req = builder("/collections/" + encode(name))
                .header("Content-Type", "application/json")
                .PUT(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        sendExpectingSuccess(req);
    }

    /**
     * Idempotently ensure a multivector collection exists with the given named
     * vectors. If a single-vector collection already exists at the same name
     * (clear shape mismatch), throws.
     */
    public void ensureMultivectorCollection(String name, Map<String, MultiVectorConfig> namedVectors) {
        ensureMultivectorCollection(name, namedVectors, (Map<String, Object>) null);
    }

    /** As {@link #ensureMultivectorCollection(String, Map)}; {@code optimizersConfig} applies only at create. */
    public void ensureMultivectorCollection(String name, Map<String, MultiVectorConfig> namedVectors,
                                            Map<String, Object> optimizersConfig) {
        CollectionInfo existing = getCollection(name);
        if (existing == null) {
            try {
                createMultivectorCollection(name, namedVectors, optimizersConfig);
                return;
            } catch (IngestException e) {
                // Same create race as ensureCollection: concurrent visual
                // workers / parallel directory ingests can both attempt the
                // create. If it exists now, fall through to the shape check.
                existing = getCollection(name);
                if (existing == null) {
                    throw e;
                }
            }
        }
        if (existing.dim() != null) {
            throw new IngestException("Collection '" + name + "' is configured as a single-vector "
                    + "collection (dim=" + existing.dim() + ") but a multivector configuration was "
                    + "requested. Either delete the collection or use a different name.");
        }
        // Collection exists and is not single-vector. We don't deep-validate
        // the named-vector shape — Qdrant will reject upserts that don't match
        // its actual config, with a clear error.
    }

    private static Map<String, Object> renderMultiVectorConfig(MultiVectorConfig cfg) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("size", cfg.size());
        m.put("distance", cfg.distance() == null ? "Cosine" : cfg.distance());
        m.put("multivector_config",
                Map.of("comparator", cfg.comparator() == null ? "max_sim" : cfg.comparator()));
        if (!cfg.hnswEnabled()) {
            m.put("hnsw_config", Map.of("m", 0));
        } else if (cfg.hnswM() != null) {
            m.put("hnsw_config", Map.of("m", cfg.hnswM()));
        }
        if (cfg.binaryQuantize()) {
            m.put("quantization_config",
                    Map.of("binary", Map.of("always_ram", true)));
        } else if (cfg.int8Quantize()) {
            m.put("quantization_config",
                    Map.of("scalar", Map.of("type", "int8", "quantile", 0.99, "always_ram", true)));
        }
        if (cfg.onDisk()) {
            m.put("on_disk", true);
        }
        return m;
    }

    // ---- multivector points -------------------------------------------------

    /**
     * One point in a multivector collection. {@code vectors} maps each named
     * vector field to its multi-vector value (a list of vectors, all sharing
     * the same dimensionality configured on the field).
     */
    public record MultiVectorPoint(String id,
                                    Map<String, float[][]> vectors,
                                    Map<String, Object> payload) {
    }

    /**
     * Upsert multivector points. Body shape:
     * <pre>
     * {
     *   "points": [
     *     {
     *       "id": "...",
     *       "vector": { "original": [[...], [...]], "pooled_rows": [[...], ...] },
     *       "payload": { ... }
     *     }
     *   ]
     * }
     * </pre>
     */
    public void upsertMultivectorPoints(String collection, List<MultiVectorPoint> points) {
        if (points.isEmpty()) {
            return;
        }
        if ("grpc".equalsIgnoreCase(upsertTransport) && grpcUpserter != null) {
            try {
                grpcUpserter.upsert(collection, points);
                return;
            } catch (QdrantAuthException e) {
                // A key fault is not a transport problem. Falling back to REST
                // would hide it behind a WARN line (or fail the same way), so
                // fail the batch loudly instead.
                LOG.errorf("gRPC upsert into '%s' was refused by Qdrant (%s); check QDRANT_API_KEY. "
                        + "No REST fallback for an auth fault.", collection, e.getMessage());
                throw e;
            } catch (IngestException e) {
                // A transport problem must not fail the job: the REST path
                // below writes the same points. Logged so a broken gRPC
                // setup is visible rather than silently slow.
                LOG.warnf("gRPC upsert into '%s' failed (%s); falling back to REST for this batch",
                        collection, e.getMessage());
            }
        }
        List<Map<String, Object>> rendered = new ArrayList<>(points.size());
        for (MultiVectorPoint p : points) {
            Map<String, Object> point = new LinkedHashMap<>();
            point.put("id", p.id());
            point.put("vector", p.vectors() == null ? Map.of() : p.vectors());
            point.put("payload", p.payload() == null ? Map.of() : p.payload());
            rendered.add(point);
        }
        Map<String, Object> body = Map.of("points", rendered);
        HttpRequest req = builder("/collections/" + encode(collection) + "/points?wait=true")
                .header("Content-Type", "application/json")
                .PUT(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        sendExpectingSuccess(req);
    }

    // ---- multistage query (prefetch + rerank) -------------------------------

    /**
     * A prefetch stage in a multistage query. Each stage runs against one named
     * vector field, returns its top-K candidates by ANN similarity, and the
     * union of all prefetched candidates becomes the input to the rerank step.
     */
    public record PrefetchSpec(String using, float[][] query, int limit, Integer hnswEf, Double oversampling) {
        /** No explicit {@code hnsw_ef}: Qdrant uses the collection's {@code ef} (100). */
        public PrefetchSpec(String using, float[][] query, int limit) {
            this(using, query, limit, null, null);
        }

        public PrefetchSpec(String using, float[][] query, int limit, Integer hnswEf) {
            this(using, query, limit, hnswEf, null);
        }
    }

    /**
     * Multistage query with no search params on the rerank stage, i.e. the
     * server's default rescoring. See the overload for why callers that
     * rerank on a quantized vector should pin it.
     */
    public List<SearchHitRaw> queryMultistage(String collection,
                                              List<PrefetchSpec> prefetches,
                                              String rerankUsing,
                                              float[][] rerankQuery,
                                              int limit,
                                              Map<String, Object> filter) {
        return queryMultistage(collection, prefetches, rerankUsing, rerankQuery, limit, filter, null);
    }

    /**
     * Run a multistage prefetch + rerank query against a multivector collection.
     * Issues a single {@code POST /collections/{name}/points/query} with the
     * Qdrant 1.10+ unified query API.
     *
     * @param rerankRescore {@code params.quantization.rescore} for the rerank
     *        stage; {@code null} sends no params. Qdrant's default for a
     *        binary-quantized multivector is false up to 1.15 and true from
     *        1.16.1, so an unpinned rerank on {@code original} starts reading
     *        f32 vectors from disk after an upgrade with no change here.
     */
    public List<SearchHitRaw> queryMultistage(String collection,
                                              List<PrefetchSpec> prefetches,
                                              String rerankUsing,
                                              float[][] rerankQuery,
                                              int limit,
                                              Map<String, Object> filter,
                                              Boolean rerankRescore) {
        if (rerankUsing == null || rerankUsing.isBlank()) {
            throw new IngestException("rerankUsing is required for multistage query");
        }
        if (rerankQuery == null || rerankQuery.length == 0) {
            throw new IngestException("rerankQuery vectors are required for multistage query");
        }

        Map<String, Object> body = new LinkedHashMap<>();
        if (prefetches != null && !prefetches.isEmpty()) {
            List<Map<String, Object>> prefetchList = new ArrayList<>(prefetches.size());
            for (PrefetchSpec p : prefetches) {
                prefetchList.add(renderStage(p));
            }
            body.put("prefetch", prefetchList);
        }
        body.put("query", rerankQuery);
        body.put("using", rerankUsing);
        body.put("limit", limit);
        if (rerankRescore != null) {
            // Top-level params apply to the rerank stage only; each prefetch
            // stage carries its own (above).
            body.put("params", Map.of("quantization", Map.of("rescore", rerankRescore)));
        }
        body.put("with_payload", true);
        if (filter != null && !filter.isEmpty()) {
            body.put("filter", toQdrantFilter(filter));
        }

        HttpRequest req = builder("/collections/" + encode(collection) + "/points/query")
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        QueryResponse parsed = sendForJson(req, new TypeReference<QueryResponse>() {
        });
        if (parsed == null || parsed.result == null || parsed.result.points == null) {
            return List.of();
        }
        List<SearchHitRaw> out = new ArrayList<>(parsed.result.points.size());
        for (RawHit h : parsed.result.points) {
            out.add(new SearchHitRaw(String.valueOf(h.id), h.score, h.payload));
        }
        return out;
    }

    /** One prefetch stage (or one search of a batch): query, using, limit, params. */
    private static Map<String, Object> renderStage(PrefetchSpec p) {
        Map<String, Object> stage = new LinkedHashMap<>();
        stage.put("query", p.query());
        stage.put("using", p.using());
        stage.put("limit", p.limit());
        Map<String, Object> params = new LinkedHashMap<>();
        if (p.hnswEf() != null) {
            // Search-time candidate list per segment. Measured on the
            // 18-segment DTIC collection: ef 100 -> recall@50 0.98,
            // ef 256 -> 0.99 at the same latency (docs/components/
            // qdrant-segments-and-hnsw.md, section 7.4).
            params.put("hnsw_ef", p.hnswEf());
        }
        if (p.oversampling() != null) {
            // With a quantized pooled vector the graph walk ranks by
            // the int8 copy; oversampling N collects N x limit
            // candidates and rescores them from f32 before cutting.
            // At 1.0 the walk's ranking errors leak through (top-1
            // 0.94, recall@50 0.97); at 2.0 top-1 1.00, recall@50
            // 0.99 (section 7.8). No effect on unquantized vectors.
            params.put("quantization", Map.of("rescore", true, "oversampling", p.oversampling()));
        }
        if (!params.isEmpty()) {
            stage.put("params", params);
        }
        return stage;
    }

    // ---- split query: batch prefetch + rerank by ids (P5 step 5f) -----------

    /**
     * Run several searches in one {@code POST /collections/{name}/points/query/batch}
     * and return the point ids of each search, in score order. Each search has the
     * same shape and params as a prefetch stage of {@link #queryMultistage}; the
     * flat {@code filter} (may be null) applies to every search. No payload and no
     * vectors come back.
     *
     * @param timeout the request timeout for this call, or null for the client's default
     */
    public List<List<String>> queryBatchIds(String collection, List<PrefetchSpec> searches,
                                            Map<String, Object> filter, Duration timeout) {
        if (searches == null || searches.isEmpty()) {
            return List.of();
        }
        List<Map<String, Object>> rendered = new ArrayList<>(searches.size());
        for (PrefetchSpec p : searches) {
            Map<String, Object> search = renderStage(p);
            search.put("with_payload", false);
            search.put("with_vector", false);
            if (filter != null && !filter.isEmpty()) {
                search.put("filter", toQdrantFilter(filter));
            }
            rendered.add(search);
        }
        HttpRequest.Builder b = builder("/collections/" + encode(collection) + "/points/query/batch")
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofByteArray(writeJson(Map.of("searches", rendered))));
        if (timeout != null) {
            b.timeout(timeout);
        }
        BatchQueryResponse parsed = sendForJson(b.build(), new TypeReference<BatchQueryResponse>() {
        });
        if (parsed == null || parsed.result == null) {
            throw new IngestException("Qdrant query/batch on '" + collection + "' returned no result");
        }
        if (parsed.result.size() != searches.size()) {
            throw new IngestException("Qdrant query/batch on '" + collection + "' returned "
                    + parsed.result.size() + " results for " + searches.size() + " searches");
        }
        List<List<String>> out = new ArrayList<>(parsed.result.size());
        for (QueryResult r : parsed.result) {
            List<String> ids = new ArrayList<>(r.points == null ? 0 : r.points.size());
            if (r.points != null) {
                for (RawHit h : r.points) {
                    ids.add(String.valueOf(h.id));
                }
            }
            out.add(ids);
        }
        return out;
    }

    /**
     * Score the given point ids with {@code query} on vector {@code using} and return
     * the best {@code limit}, with payload: {@code POST /points/query} with the filter
     * {@code must = [has_id(ids)] + the flat request filter}. With an HNSW-less vector
     * ({@code original}, m 0) Qdrant scores exactly these points, so this is the
     * rerank stage of {@link #queryMultistage} with the candidates given by the caller.
     *
     * @param rescore {@code params.quantization.rescore}; null sends no params
     */
    public List<SearchHitRaw> queryByIds(String collection, String using, float[][] query,
                                         java.util.Collection<String> ids, Map<String, Object> filter,
                                         int limit, Boolean rescore) {
        if (ids == null || ids.isEmpty()) {
            return List.of();
        }
        if (query == null || query.length == 0) {
            throw new IngestException("query vectors are required for queryByIds");
        }
        List<Object> must = new ArrayList<>();
        must.add(Map.of("has_id", new ArrayList<>(ids)));
        if (filter != null && !filter.isEmpty()) {
            Object requestMust = toQdrantFilter(filter).get("must");
            if (requestMust instanceof List<?> l) {
                must.addAll(l);
            }
        }
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("query", query);
        body.put("using", using);
        body.put("limit", limit);
        if (rescore != null) {
            body.put("params", Map.of("quantization", Map.of("rescore", rescore)));
        }
        body.put("with_payload", true);
        body.put("filter", Map.of("must", must));
        HttpRequest req = builder("/collections/" + encode(collection) + "/points/query")
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        QueryResponse parsed = sendForJson(req, new TypeReference<QueryResponse>() {
        });
        if (parsed == null || parsed.result == null || parsed.result.points == null) {
            return List.of();
        }
        List<SearchHitRaw> out = new ArrayList<>(parsed.result.points.size());
        for (RawHit h : parsed.result.points) {
            out.add(new SearchHitRaw(String.valueOf(h.id), h.score, h.payload));
        }
        return out;
    }

    // ---- points -------------------------------------------------------------

    public record Point(String id, float[] vector, Map<String, Object> payload) {
    }

    public void upsertPoints(String collection, List<Point> points) {
        if (points.isEmpty()) {
            return;
        }
        List<Map<String, Object>> rendered = new ArrayList<>(points.size());
        for (Point p : points) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", p.id());
            m.put("vector", p.vector());
            m.put("payload", p.payload() == null ? Map.of() : p.payload());
            rendered.add(m);
        }
        Map<String, Object> body = Map.of("points", rendered);
        HttpRequest req = builder("/collections/" + encode(collection) + "/points?wait=true")
                .header("Content-Type", "application/json")
                .PUT(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        sendExpectingSuccess(req);
    }

    public record SearchHitRaw(String id, double score, Map<String, Object> payload) {
    }

    public List<SearchHitRaw> search(String collection, float[] vector, int topK,
                                     Map<String, Object> filter) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("vector", vector);
        body.put("limit", topK);
        body.put("with_payload", true);
        if (filter != null && !filter.isEmpty()) {
            body.put("filter", toQdrantFilter(filter));
        }
        HttpRequest req = builder("/collections/" + encode(collection) + "/points/search")
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        SearchResponse parsed = sendForJson(req, new TypeReference<SearchResponse>() {
        });
        if (parsed == null || parsed.result == null) {
            return List.of();
        }
        List<SearchHitRaw> out = new ArrayList<>(parsed.result.size());
        for (RawHit h : parsed.result) {
            out.add(new SearchHitRaw(String.valueOf(h.id), h.score, h.payload));
        }
        return out;
    }

    /** One point read by id: its named multivector and the requested payload keys. */
    public record RetrievedPoint(String id, float[][] vector, Map<String, Object> payload) {
    }

    /**
     * Read one point by id with one named multivector and some payload keys.
     * READ ONLY: {@code POST /collections/{name}/points} is the Qdrant
     * "retrieve points" call (no write). Returns null when the point or the
     * named vector does not exist.
     *
     * <p>Used by the page patch overlay (corpus map O1): an {@code original}
     * vector is about 1,300 × 320 floats (about 1.6 MB of f32 on disk).
     */
    public RetrievedPoint retrieveMultivector(String collection, String pointId,
                                              String vectorName, List<String> payloadKeys) {
        if (vectorName == null || vectorName.isBlank()) {
            throw new IngestException("vectorName is required for retrieve");
        }
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("ids", List.of(pointId));
        body.put("with_vector", List.of(vectorName));
        body.put("with_payload", payloadKeys == null || payloadKeys.isEmpty()
                ? Boolean.FALSE : Map.of("include", payloadKeys));
        HttpRequest req = builder("/collections/" + encode(collection) + "/points")
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofByteArray(writeJson(body)))
                .build();
        HttpResponse<byte[]> resp = sendRaw(req);
        if (resp.statusCode() == 404) {
            return null;   // no such collection
        }
        if (resp.statusCode() / 100 != 2) {
            throw new IngestException("Qdrant " + req.method() + " " + req.uri()
                    + " returned HTTP " + resp.statusCode() + ": "
                    + new String(resp.body(), StandardCharsets.UTF_8));
        }
        JsonNode root = readJson(resp.body(), new TypeReference<JsonNode>() {
        });
        JsonNode result = root == null ? null : root.get("result");
        if (result == null || !result.isArray() || result.isEmpty()) {
            return null;
        }
        JsonNode point = result.get(0);
        JsonNode vec = point.path("vector").get(vectorName);
        if (vec == null || !vec.isArray() || vec.isEmpty()) {
            return null;
        }
        float[][] rows = new float[vec.size()][];
        for (int i = 0; i < rows.length; i++) {
            JsonNode row = vec.get(i);
            float[] r = new float[row.size()];
            for (int j = 0; j < r.length; j++) {
                r[j] = (float) row.get(j).asDouble();
            }
            rows[i] = r;
        }
        Map<String, Object> payload = point.hasNonNull("payload")
                ? objectMapper.convertValue(point.get("payload"), new TypeReference<Map<String, Object>>() {
                })
                : Map.of();
        return new RetrievedPoint(String.valueOf(point.path("id").asText()), rows, payload);
    }

    /** Convert a flat {key: value} map into Qdrant's {must: [{key, match: {value}}]} shape. */
    static Map<String, Object> toQdrantFilter(Map<String, Object> filter) {
        List<Map<String, Object>> must = new ArrayList<>();
        for (Map.Entry<String, Object> e : filter.entrySet()) {
            must.add(Map.of(
                    "key", e.getKey(),
                    "match", Map.of("value", e.getValue())));
        }
        return Map.of("must", must);
    }

    // ---- plumbing -----------------------------------------------------------

    private HttpRequest.Builder builder(String path) {
        HttpRequest.Builder b = HttpRequest.newBuilder()
                .uri(URI.create(stripTrailingSlash(baseUrl) + path))
                .timeout(Duration.ofSeconds(requestTimeoutSeconds))
                .header("Accept", "application/json");
        if (apiKey != null && !apiKey.isBlank()) {
            b.header("api-key", apiKey);
        }
        return b;
    }

    private <T> T sendForJson(HttpRequest req, TypeReference<T> type) {
        HttpResponse<byte[]> resp = sendRaw(req);
        if (resp.statusCode() / 100 != 2) {
            throw new QdrantHttpException("Qdrant " + req.method() + " " + req.uri()
                    + " returned HTTP " + resp.statusCode() + ": "
                    + new String(resp.body(), StandardCharsets.UTF_8), resp.statusCode());
        }
        return readJson(resp.body(), type);
    }

    private void sendExpectingSuccess(HttpRequest req) {
        HttpResponse<byte[]> resp = sendRaw(req);
        if (resp.statusCode() / 100 != 2) {
            throw new IngestException("Qdrant " + req.method() + " " + req.uri()
                    + " returned HTTP " + resp.statusCode() + ": "
                    + new String(resp.body(), StandardCharsets.UTF_8));
        }
    }

    private HttpResponse<byte[]> sendRaw(HttpRequest req) {
        try {
            return http.send(req, HttpResponse.BodyHandlers.ofByteArray());
        } catch (IOException e) {
            throw new IngestException("I/O error calling Qdrant at " + req.uri(), e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IngestException("Interrupted calling Qdrant at " + req.uri(), e);
        }
    }

    private <T> T readJson(byte[] body, TypeReference<T> type) {
        try {
            return objectMapper.readValue(body, type);
        } catch (IOException e) {
            throw new IngestException("Failed to parse Qdrant response: "
                    + new String(body, StandardCharsets.UTF_8), e);
        }
    }

    private byte[] writeJson(Object value) {
        try {
            return objectMapper.writeValueAsBytes(value);
        } catch (IOException e) {
            throw new IngestException("Failed to serialize JSON for Qdrant", e);
        }
    }

    private static String stripTrailingSlash(String s) {
        return s.endsWith("/") ? s.substring(0, s.length() - 1) : s;
    }

    private static String encode(String segment) {
        return URLEncoder.encode(segment, StandardCharsets.UTF_8);
    }

    // ---- DTOs ---------------------------------------------------------------

    @JsonIgnoreProperties(ignoreUnknown = true)
    public record CollectionSummary(String name) {
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    public static class CollectionInfo {
        public long points_count;
        public long vectors_count;
        public Config config;
        public Map<String, Object> payload_schema;

        /** Names of payload fields that already have an index. */
        public Set<String> indexedFields() {
            return payload_schema == null ? Set.of() : payload_schema.keySet();
        }

        public Integer dim() {
            if (config != null && config.params != null && config.params.vectors != null) {
                return config.params.vectors.size;
            }
            return null;
        }

        @JsonIgnoreProperties(ignoreUnknown = true)
        public static class Config {
            public Params params;
        }

        @JsonIgnoreProperties(ignoreUnknown = true)
        public static class Params {
            public VectorParams vectors;
        }

        @JsonIgnoreProperties(ignoreUnknown = true)
        public static class VectorParams {
            public Integer size;
            public String distance;
        }
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class CollectionsListResponse {
        public CollectionsList result;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class CollectionsList {
        public List<CollectionSummary> collections;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class FacetResponse {
        public FacetResult result;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class FacetResult {
        public List<FacetHit> hits;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class CountResponse {
        public CountResult result;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class CountResult {
        public long count;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class FacetHit {
        public Object value;
        public long count;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class CollectionInfoResponse {
        public CollectionInfo result;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class SearchResponse {
        public List<RawHit> result;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class RawHit {
        public Object id;
        public double score;
        public Map<String, Object> payload;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class QueryResponse {
        public QueryResult result;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class QueryResult {
        public List<RawHit> points;
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    static class BatchQueryResponse {
        public List<QueryResult> result;
    }
}
