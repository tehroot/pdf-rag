package org.hayden;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import com.github.tomakehurst.wiremock.http.Request;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.pdmodel.common.PDRectangle;
import org.hayden.backend.qdrant.ColPaliClient;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.backend.qdrant.FilesystemPageImageStore;
import org.hayden.backend.qdrant.PageRasterizer;
import org.hayden.backend.qdrant.PooledQdrant;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.TextLayerProbe;
import org.hayden.ingest.FetchedFile;
import org.hayden.ingest.IngestException;
import org.hayden.ingest.IngestRequest;
import org.hayden.ingest.IngestRequest.SourceType;
import org.hayden.ingest.SearchRequest;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.stream.Stream;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.anyRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.anyUrl;
import static com.github.tomakehurst.wiremock.client.WireMock.deleteRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.get;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.put;
import static com.github.tomakehurst.wiremock.client.WireMock.putRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.client.WireMock.urlPathEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * The split query (P5 step 5f): dual write, split read, fallback. Two WireMock
 * servers stand for the two Qdrant instances: {@code main} (also the sidecar)
 * and {@code pooled}.
 */
class ColPaliPipelineSplitTest {

    private static final ObjectMapper JSON = new ObjectMapper();
    private static final float[][] QV = {{0.7f, 0.3f}, {0.1f, 0.9f}};
    private static final String HIT = """
            {"id":"%s","score":%s,"payload":{"doc_id":"d-1","page_number":%d,"filename":"a.pdf",
             "source":"s","text_quality":2,"page_image_key":"docs/d-1/%06d.png"}}""";

    private WireMockServer main;
    private WireMockServer pooled;
    private Path tmpRoot;
    private ColPaliPipeline pipeline;

    @BeforeEach
    void setUp() throws Exception {
        main = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        pooled = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        main.start();
        pooled.start();
        tmpRoot = Files.createTempDirectory("colpali-split-");
        pipeline = newPipeline(("http://127.0.0.1:" + main.port()), tmpRoot.toString());
        QdrantClient pooledClient = new QdrantClient(("http://127.0.0.1:" + pooled.port()), "pooled-key", 5, 10,
                JSON, null, "rest");
        setField(pipeline, "pooled", new PooledQdrant(pooledClient, Duration.ofMillis(300)));
    }

    @AfterEach
    void tearDown() throws IOException {
        main.stop();
        pooled.stop();
        try (Stream<Path> walk = Files.walk(tmpRoot)) {
            walk.sorted(Comparator.reverseOrder()).forEach(p -> {
                try { Files.deleteIfExists(p); } catch (IOException ignored) {}
            });
        }
    }

    // ---- read path ----------------------------------------------------------

    @Test
    void flagsOff_runsTodaysSingleQuery_andNeverCallsPooled() {
        stubMainMultistage();

        ColPaliPipeline.PageSearch r = pipeline.searchPagesDetailed(req(null), QV);

        assertThat(r.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_SINGLE);
        assertThat(r.hits()).hasSize(1);
        assertThat(r.warnings()).isEmpty();
        assertThat(pipeline.splitStatus()).isEqualTo("off");
        pooled.verify(0, anyRequestedFor(anyUrl()));
        main.verify(1, postRequestedFor(urlEqualTo("/collections/docs_pages/points/query")));
    }

    @Test
    void split_batchPrefetchOnPooled_thenRerankByIdsOnMain() throws Exception {
        setField(pipeline, "splitQuery", true);
        setField(pipeline, "prefetchHnswEf", 128);
        setField(pipeline, "prefetchOversampling", 2.0);
        pooled.stubFor(post(urlEqualTo("/collections/docs_pages_pooled/points/query/batch"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[{"points":[{"id":"A","score":0.9},{"id":"B","score":0.8}]},
                                   {"points":[{"id":"B","score":0.7},{"id":"C","score":0.6}]}]}""")));
        main.stubFor(post(urlEqualTo("/collections/docs_pages/points/query"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"points\":["
                        + HIT.formatted("B", "0.95", 7, 7) + "]}}")));

        ColPaliPipeline.PageSearch r = pipeline.searchPagesDetailed(req(Map.of("doc_id", "d-1")), QV);

        assertThat(r.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_SPLIT);
        assertThat(r.warnings()).isEmpty();
        assertThat(r.hits()).hasSize(1);
        assertThat(r.hits().get(0).pageNumber()).isEqualTo(7);
        assertThat(pipeline.splitStatus()).isEqualTo("on");

        // (1) the batch prefetch: 2 searches, production params, the request filter, no payload.
        Request batchReq = pooled.getAllServeEvents().get(0).getRequest();
        assertThat(batchReq.getHeader("api-key")).isEqualTo("pooled-key");
        JsonNode searches = JSON.readTree(batchReq.getBody()).path("searches");
        assertThat(searches).hasSize(2);
        assertThat(searches.get(0).path("using").asText()).isEqualTo("pooled_rows");
        assertThat(searches.get(1).path("using").asText()).isEqualTo("pooled_cols");
        for (JsonNode s : searches) {
            assertThat(s.path("limit").asInt()).isEqualTo(50);   // 10 x topK 5
            assertThat(s.path("params").path("hnsw_ef").asInt()).isEqualTo(128);
            assertThat(s.path("params").path("quantization").path("rescore").asBoolean()).isTrue();
            assertThat(s.path("params").path("quantization").path("oversampling").asDouble()).isEqualTo(2.0);
            assertThat(s.path("with_payload").asBoolean()).isFalse();
            assertThat(s.path("filter").path("must").get(0).path("key").asText()).isEqualTo("doc_id");
        }

        // (3) the rerank: original, has_id(union in order) AND the request filter, rescore pinned false.
        JsonNode rerank = JSON.readTree(main.getAllServeEvents().get(0).getRequest().getBody());
        assertThat(rerank.has("prefetch")).isFalse();
        assertThat(rerank.path("using").asText()).isEqualTo("original");
        assertThat(rerank.path("limit").asInt()).isEqualTo(5 + 16);   // topK + TIE_HEADROOM
        assertThat(rerank.path("params").path("quantization").path("rescore").isBoolean()).isTrue();
        assertThat(rerank.path("params").path("quantization").path("rescore").asBoolean()).isFalse();
        JsonNode must = rerank.path("filter").path("must");
        List<String> ids = new ArrayList<>();
        must.get(0).path("has_id").forEach(n -> ids.add(n.asText()));
        assertThat(ids).containsExactly("A", "B", "C");
        assertThat(must.get(1).path("key").asText()).isEqualTo("doc_id");
        assertThat(must.get(1).path("match").path("value").asText()).isEqualTo("d-1");
    }

    @Test
    void split_emptyUnion_returnsNoHits_withoutARerankCall() throws Exception {
        setField(pipeline, "splitQuery", true);
        pooled.stubFor(post(urlEqualTo("/collections/docs_pages_pooled/points/query/batch"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[{"points":[]},{"points":[]}]}""")));

        ColPaliPipeline.PageSearch r = pipeline.searchPagesDetailed(req(null), QV);

        assertThat(r.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_SPLIT);
        assertThat(r.hits()).isEmpty();
        main.verify(0, anyRequestedFor(anyUrl()));
    }

    @Test
    void split_pooled500_fallsBackToSingleQuery_withWarning() throws Exception {
        setField(pipeline, "splitQuery", true);
        pooled.stubFor(post(urlEqualTo("/collections/docs_pages_pooled/points/query/batch"))
                .willReturn(aResponse().withStatus(500).withBody("boom")));
        stubMainMultistage();

        assertFallback(pipeline.searchPagesDetailed(req(null), QV));
    }

    private java.util.concurrent.atomic.AtomicLong fakeClock() throws Exception {
        java.util.concurrent.atomic.AtomicLong now = new java.util.concurrent.atomic.AtomicLong(1_000_000_000_000L);
        setField(pipeline, "nanoClock", (java.util.function.LongSupplier) now::get);
        return now;
    }

    private void stubPooledBatch(int status) {
        pooled.stubFor(post(urlEqualTo("/collections/docs_pages_pooled/points/query/batch"))
                .willReturn(status == 200
                        ? aResponse().withStatus(200).withBody("{\"result\":[{\"points\":[{\"id\":\"A\",\"score\":0.9}]},{\"points\":[]}]}")
                        : aResponse().withStatus(status).withBody("err")));
    }

    private int pooledCalls() {
        return pooled.findAll(postRequestedFor(urlEqualTo("/collections/docs_pages_pooled/points/query/batch"))).size();
    }

    @Test
    void breaker_instanceFault_opens_skipsDuringHold_halfOpenProbe_closesOnSuccess() throws Exception {
        setField(pipeline, "splitQuery", true);
        setField(pipeline, "splitFallbackHoldSeconds", 30L);
        java.util.concurrent.atomic.AtomicLong now = fakeClock();
        stubMainMultistage();
        main.stubFor(post(urlEqualTo("/collections/docs_pages/points/query"))
                .withRequestBody(com.github.tomakehurst.wiremock.client.WireMock.containing("\"has_id\""))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"points\":["
                        + HIT.formatted("A", "0.9", 3, 3) + "]}}")));
        stubPooledBatch(503);

        assertFallback(pipeline.searchPagesDetailed(req(null), QV));          // fault: opens
        assertThat(pooledCalls()).isEqualTo(1);

        now.addAndGet(29_000_000_000L);                                        // inside the hold
        ColPaliPipeline.PageSearch held = pipeline.searchPagesDetailed(req(null), QV);
        assertThat(held.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_FALLBACK);
        assertThat(held.warnings()).containsExactly(ColPaliPipeline.SPLIT_FALLBACK_WARNING);
        assertThat(held.hits()).hasSize(1);
        assertThat(pooledCalls()).isEqualTo(1);                                // skipped, no wait

        now.addAndGet(2_000_000_000L);                                         // hold over: probe
        pipeline.searchPagesDetailed(req(null), QV);                           // probe fails: open again
        assertThat(pooledCalls()).isEqualTo(2);
        pipeline.searchPagesDetailed(req(null), QV);
        assertThat(pooledCalls()).isEqualTo(2);                                // open again: skipped

        now.addAndGet(31_000_000_000L);
        stubPooledBatch(200);                                                  // the instance is back
        ColPaliPipeline.PageSearch probe = pipeline.searchPagesDetailed(req(null), QV);
        assertThat(probe.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_SPLIT);
        assertThat(probe.warnings()).isEmpty();
        pipeline.searchPagesDetailed(req(null), QV);                           // closed: split again
        assertThat(pooledCalls()).isEqualTo(4);
    }

    @Test
    void breaker_probeThrowingAnError_releasesTheProbeSlot() throws Exception {
        setField(pipeline, "splitQuery", true);
        setField(pipeline, "splitFallbackHoldSeconds", 30L);
        java.util.concurrent.atomic.AtomicLong now = fakeClock();
        stubMainMultistage();
        main.stubFor(post(urlEqualTo("/collections/docs_pages/points/query"))
                .withRequestBody(com.github.tomakehurst.wiremock.client.WireMock.containing("\"has_id\""))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"points\":["
                        + HIT.formatted("A", "0.9", 3, 3) + "]}}")));
        stubPooledBatch(503);
        pipeline.searchPagesDetailed(req(null), QV);                           // opens the breaker
        Object working = readField(pipeline, "pooled");

        QdrantClient throwing = new QdrantClient(("http://127.0.0.1:" + pooled.port()), "k", 5, 10, JSON, null, "rest") {
            @Override
            public List<List<String>> queryBatchIds(String c, List<QdrantClient.PrefetchSpec> s,
                                                    Map<String, Object> f, Duration t) {
                throw new OutOfMemoryError("test");
            }
        };
        setField(pipeline, "pooled", new PooledQdrant(throwing, Duration.ofMillis(300)));
        now.addAndGet(31_000_000_000L);                                        // hold over: probe
        assertThatThrownBy(() -> pipeline.searchPagesDetailed(req(null), QV))
                .isInstanceOf(OutOfMemoryError.class);

        // The slot is free again: the next search probes (and closes the breaker on success).
        setField(pipeline, "pooled", working);
        stubPooledBatch(200);
        ColPaliPipeline.PageSearch next = pipeline.searchPagesDetailed(req(null), QV);
        assertThat(next.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_SPLIT);
    }

    @Test
    void breaker_missingPooledCollection_doesNotOpen() throws Exception {
        setField(pipeline, "splitQuery", true);
        setField(pipeline, "splitFallbackHoldSeconds", 30L);
        fakeClock();
        stubMainMultistage();
        stubPooledBatch(404);

        assertFallback(pipeline.searchPagesDetailed(req(null), QV));
        pipeline.searchPagesDetailed(req(null), QV);

        assertThat(pooledCalls()).isEqualTo(2);                                // tried both times
    }

    @Test
    void breaker_holdZero_triesThePooledInstanceEveryTime() throws Exception {
        setField(pipeline, "splitQuery", true);
        setField(pipeline, "splitFallbackHoldSeconds", 0L);
        fakeClock();
        stubMainMultistage();
        stubPooledBatch(500);

        pipeline.searchPagesDetailed(req(null), QV);
        pipeline.searchPagesDetailed(req(null), QV);

        assertThat(pooledCalls()).isEqualTo(2);
    }

    @Test
    void isInstanceFault_ioAndTimeoutAnd5xx_butNot4xx() {
        assertThat(ColPaliPipeline.isInstanceFault(new IngestException("I/O error calling Qdrant"))).isTrue();
        assertThat(ColPaliPipeline.isInstanceFault(new org.hayden.backend.qdrant.QdrantHttpException("x", 503))).isTrue();
        assertThat(ColPaliPipeline.isInstanceFault(new org.hayden.backend.qdrant.QdrantHttpException("x", 404))).isFalse();
        assertThat(ColPaliPipeline.isInstanceFault(new org.hayden.backend.qdrant.QdrantHttpException("x", 400))).isFalse();
    }

    @Test
    void split_pooledTimeout_fallsBack() throws Exception {
        setField(pipeline, "splitQuery", true);
        pooled.stubFor(post(urlEqualTo("/collections/docs_pages_pooled/points/query/batch"))
                .willReturn(aResponse().withStatus(200).withFixedDelay(2000)
                        .withBody("{\"result\":[{\"points\":[]},{\"points\":[]}]}")));
        stubMainMultistage();

        long t0 = System.nanoTime();
        ColPaliPipeline.PageSearch r = pipeline.searchPagesDetailed(req(null), QV);
        long ms = (System.nanoTime() - t0) / 1_000_000;

        assertFallback(r);
        assertThat(ms).isLessThan(1500);   // the 300 ms query timeout, not the 2 s delay
    }

    @Test
    void split_missingPooledCollection_fallsBack() throws Exception {
        setField(pipeline, "splitQuery", true);
        pooled.stubFor(post(urlEqualTo("/collections/docs_pages_pooled/points/query/batch"))
                .willReturn(aResponse().withStatus(404).withBody(
                        "{\"status\":{\"error\":\"Not found: Collection `docs_pages_pooled` doesn't exist!\"}}")));
        stubMainMultistage();

        assertFallback(pipeline.searchPagesDetailed(req(null), QV));
    }

    @Test
    void split_filterOutsidePooledPayload_takesSinglePath_noPooledCall() throws Exception {
        setField(pipeline, "splitQuery", true);
        stubMainMultistage();

        ColPaliPipeline.PageSearch r = pipeline.searchPagesDetailed(req(Map.of("source", "s")), QV);

        assertThat(r.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_SINGLE);
        assertThat(r.warnings()).isEmpty();
        pooled.verify(0, anyRequestedFor(anyUrl()));
    }

    @Test
    void split_rerankFailureOnMain_propagates_noSecondQuery() throws Exception {
        setField(pipeline, "splitQuery", true);
        pooled.stubFor(post(urlEqualTo("/collections/docs_pages_pooled/points/query/batch"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[{"points":[{"id":"A","score":0.9}]},{"points":[]}]}""")));
        main.stubFor(post(urlEqualTo("/collections/docs_pages/points/query"))
                .willReturn(aResponse().withStatus(500).withBody("main down")));

        assertThatThrownBy(() -> pipeline.searchPagesDetailed(req(null), QV))
                .isInstanceOf(IngestException.class);
        main.verify(1, postRequestedFor(urlEqualTo("/collections/docs_pages/points/query")));
    }

    @Test
    void splitFlagOn_butPooledNotConfigured_isOff() throws Exception {
        setField(pipeline, "splitQuery", true);
        setField(pipeline, "pooled", new PooledQdrant(null, null));
        stubMainMultistage();

        assertThat(pipeline.searchPagesDetailed(req(null), QV).path())
                .isEqualTo(ColPaliPipeline.PageSearch.PATH_SINGLE);
        assertThat(pipeline.splitStatus()).isEqualTo("off");
    }

    @Test
    void tiedScores_sameOrderInSingleAndSplitPaths_scoreThenIdAscending() throws Exception {
        // Qdrant returns the tied points in a different order per path; both come out B < C < D.
        main.stubFor(post(urlEqualTo("/collections/docs_pages/points/query"))
                .withRequestBody(com.github.tomakehurst.wiremock.client.WireMock.containing("\"prefetch\""))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"points\":["
                        + HIT.formatted("A", "40.0", 1, 1) + "," + HIT.formatted("D", "38.0", 4, 4) + ","
                        + HIT.formatted("C", "38.0", 3, 3) + "," + HIT.formatted("B", "38.0", 2, 2) + "]}}")));
        main.stubFor(post(urlEqualTo("/collections/docs_pages/points/query"))
                .withRequestBody(com.github.tomakehurst.wiremock.client.WireMock.containing("\"has_id\""))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"points\":["
                        + HIT.formatted("A", "40.0", 1, 1) + "," + HIT.formatted("C", "38.0", 3, 3) + ","
                        + HIT.formatted("B", "38.0", 2, 2) + "," + HIT.formatted("D", "38.0", 4, 4) + "]}}")));
        pooled.stubFor(post(urlEqualTo("/collections/docs_pages_pooled/points/query/batch"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[{"points":[{"id":"A","score":1},{"id":"B","score":1}]},
                                   {"points":[{"id":"C","score":1},{"id":"D","score":1}]}]}""")));
        SearchRequest top3 = new SearchRequest("qdrant", "docs", "q", 3, null);

        List<Integer> single = pipeline.searchPagesDetailed(top3, QV).hits().stream()
                .map(h -> h.pageNumber()).toList();
        setField(pipeline, "splitQuery", true);
        ColPaliPipeline.PageSearch split = pipeline.searchPagesDetailed(top3, QV);

        assertThat(split.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_SPLIT);
        assertThat(single).containsExactly(1, 2, 3);   // A, then the tie B, C (D cut)
        assertThat(split.hits().stream().map(h -> h.pageNumber()).toList()).isEqualTo(single);
    }

    // ---- write path ---------------------------------------------------------

    @Test
    void pooledWrite_createsPooledCollection_andWritesPooledProjection() throws Exception {
        setField(pipeline, "pooledWrite", true);
        stubSidecarAndMainForIngest();
        // 404 until the create, then an empty collection (so the 3 indexes get created).
        pooled.stubFor(get(urlEqualTo("/collections/docs_pages_pooled")).inScenario("create")
                .whenScenarioStateIs(com.github.tomakehurst.wiremock.stubbing.Scenario.STARTED)
                .willReturn(aResponse().withStatus(404)));
        pooled.stubFor(put(urlEqualTo("/collections/docs_pages_pooled")).inScenario("create")
                .whenScenarioStateIs(com.github.tomakehurst.wiremock.stubbing.Scenario.STARTED)
                .willSetStateTo("created")
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
        pooled.stubFor(get(urlEqualTo("/collections/docs_pages_pooled")).inScenario("create")
                .whenScenarioStateIs("created")
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"config\":{\"params\":{}}}}")));
        pooled.stubFor(put(urlPathEqualTo("/collections/docs_pages_pooled/index"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
        pooled.stubFor(put(urlPathEqualTo("/collections/docs_pages_pooled/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
        pooled.stubFor(post(urlPathEqualTo("/collections/docs_pages_pooled/points/count"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"count\":2}}")));

        pipeline.ingestPages(ingestReq(), pdfFixture(2), "d-1");

        // The pooled collection: int8 copy in RAM (quantile 0.99), f32 on disk, m 16, 18 segments.
        JsonNode create = JSON.readTree(pooled.findAll(putRequestedFor(urlEqualTo("/collections/docs_pages_pooled")))
                .get(0).getBody());
        assertThat(create.path("vectors").has("original")).isFalse();
        for (String v : List.of("pooled_rows", "pooled_cols")) {
            JsonNode cfg = create.path("vectors").path(v);
            assertThat(cfg.path("on_disk").asBoolean()).isTrue();
            assertThat(cfg.path("hnsw_config").path("m").asInt()).isEqualTo(16);
            assertThat(cfg.path("quantization_config").path("scalar").path("type").asText()).isEqualTo("int8");
            assertThat(cfg.path("quantization_config").path("scalar").path("quantile").asDouble()).isEqualTo(0.99);
            assertThat(cfg.path("quantization_config").path("scalar").path("always_ram").asBoolean()).isTrue();
        }
        assertThat(create.path("optimizers_config").path("default_segment_number").asInt()).isEqualTo(18);
        assertThat(create.path("optimizers_config").path("max_segment_size").asLong()).isEqualTo(100_000_000L);
        pooled.verify(3, putRequestedFor(urlPathEqualTo("/collections/docs_pages_pooled/index")));

        // The pooled points: same ids as main, the 2 pooled vectors, 3 payload fields.
        JsonNode mainPoints = JSON.readTree(main.findAll(putRequestedFor(urlPathEqualTo("/collections/docs_pages/points")))
                .get(0).getBody()).path("points");
        JsonNode pooledPoints = JSON.readTree(pooled.findAll(putRequestedFor(urlPathEqualTo("/collections/docs_pages_pooled/points")))
                .get(0).getBody()).path("points");
        assertThat(pooledPoints).hasSize(2);
        for (int i = 0; i < 2; i++) {
            JsonNode p = pooledPoints.get(i);
            assertThat(p.path("id").asText()).isEqualTo(mainPoints.get(i).path("id").asText());
            List<String> vecs = new ArrayList<>();
            p.path("vector").fieldNames().forEachRemaining(vecs::add);
            assertThat(vecs).containsExactly("pooled_rows", "pooled_cols");
            List<String> fields = new ArrayList<>();
            p.path("payload").fieldNames().forEachRemaining(fields::add);
            assertThat(fields).containsExactly("doc_id", "filename", "page_number");
            assertThat(p.path("payload").path("page_number").asInt()).isEqualTo(i + 1);
        }
    }

    @Test
    void pooledWriteOff_ingestNeverCallsPooled() throws Exception {
        stubSidecarAndMainForIngest();

        pipeline.ingestPages(ingestReq(), pdfFixture(2), "d-1");

        pooled.verify(0, anyRequestedFor(anyUrl()));
    }

    @Test
    void pooledWrite_pooledFailure_failsTheIngest() throws Exception {
        setField(pipeline, "pooledWrite", true);
        stubSidecarAndMainForIngest();
        pooled.stubFor(get(urlEqualTo("/collections/docs_pages_pooled"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"config\":{\"params\":{}}}}")));
        pooled.stubFor(put(urlPathEqualTo("/collections/docs_pages_pooled/index"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
        pooled.stubFor(put(urlPathEqualTo("/collections/docs_pages_pooled/points"))
                .willReturn(aResponse().withStatus(503).withBody("down")));
        pooled.stubFor(post(urlPathEqualTo("/collections/docs_pages_pooled/points/count"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"count\":2}}")));

        assertThatThrownBy(() -> pipeline.ingestPages(ingestReq(), pdfFixture(2), "d-1"))
                .isInstanceOf(IngestException.class);
    }

    @Test
    void deleteDoc_and_dropVisualIndex_hitBothInstances() throws Exception {
        main.stubFor(post(urlPathEqualTo("/collections/docs_pages/points/delete"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
        pooled.stubFor(post(urlPathEqualTo("/collections/docs_pages_pooled/points/delete"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
        main.stubFor(get(urlEqualTo("/collections/docs_pages"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"config\":{\"params\":{}}}}")));
        main.stubFor(com.github.tomakehurst.wiremock.client.WireMock.delete(urlEqualTo("/collections/docs_pages"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
        pooled.stubFor(com.github.tomakehurst.wiremock.client.WireMock.delete(urlEqualTo("/collections/docs_pages_pooled"))
                .willReturn(aResponse().withStatus(404)));

        pipeline.deleteDoc("docs", "d-1");
        pipeline.dropVisualIndex("docs");

        pooled.verify(1, postRequestedFor(urlPathEqualTo("/collections/docs_pages_pooled/points/delete")));
        main.verify(1, deleteRequestedFor(urlEqualTo("/collections/docs_pages")));
        pooled.verify(1, deleteRequestedFor(urlEqualTo("/collections/docs_pages_pooled")));
    }

    // ---- result depth (P5 5b, public-search-v2 §2a) -------------------------

    /** The server-search values: 200 pages on the split path, 20 elsewhere, prefetch 400. */
    private void serverSearchCaps() throws Exception {
        setField(pipeline, "visualMaxPages", 200);
        setField(pipeline, "visualMaxPagesSingle", 20);
        setField(pipeline, "prefetchMax", 400);
    }

    @Test
    void depthCaps_offByDefault_mcpKeepsTheFullDepth() throws Exception {
        stubMainMultistage();

        pipeline.searchPagesDetailed(reqK(200), QV);

        JsonNode q = lastBody(main, "/collections/docs_pages/points/query");
        assertThat(prefetchLimits(q)).containsExactly(2000, 2000);   // 10 x 200, no cap
        assertThat(q.path("limit").asInt()).isEqualTo(200 + 16);
    }

    @Test
    void depthCaps_split_deepSearch_200Pages_prefetch400() throws Exception {
        serverSearchCaps();
        setField(pipeline, "splitQuery", true);
        stubPooledBatch(200);
        stubMainMultistage();

        ColPaliPipeline.PageSearch r = pipeline.searchPagesDetailed(reqK(200), QV);   // top_k 100

        assertThat(r.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_SPLIT);
        JsonNode batch = JSON.readTree(pooled.getAllServeEvents().get(0).getRequest().getBody());
        for (JsonNode s : batch.path("searches")) assertThat(s.path("limit").asInt()).isEqualTo(400);
        assertThat(lastBody(main, "/collections/docs_pages/points/query").path("limit").asInt())
                .isEqualTo(200 + 16);
    }

    @Test
    void depthCaps_split_topK10_unchanged() throws Exception {
        serverSearchCaps();
        setField(pipeline, "splitQuery", true);
        stubPooledBatch(200);
        stubMainMultistage();

        pipeline.searchPagesDetailed(reqK(20), QV);   // top_k 10 -> 20 pages, as today

        JsonNode batch = JSON.readTree(pooled.getAllServeEvents().get(0).getRequest().getBody());
        for (JsonNode s : batch.path("searches")) assertThat(s.path("limit").asInt()).isEqualTo(200);
        assertThat(lastBody(main, "/collections/docs_pages/points/query").path("limit").asInt())
                .isEqualTo(20 + 16);
    }

    @Test
    void depthCaps_singlePath_deepSearch_cappedAt20Pages() throws Exception {
        serverSearchCaps();
        stubMainMultistage();

        ColPaliPipeline.PageSearch r = pipeline.searchPagesDetailed(reqK(200), QV);

        assertThat(r.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_SINGLE);
        JsonNode q = lastBody(main, "/collections/docs_pages/points/query");
        assertThat(prefetchLimits(q)).containsExactly(200, 200);   // 10 x 20: top_k 10 today
        assertThat(q.path("limit").asInt()).isEqualTo(20 + 16);
    }

    @Test
    void depthCaps_splitFallback_usesTheSingleCap() throws Exception {
        serverSearchCaps();
        setField(pipeline, "splitQuery", true);
        stubPooledBatch(500);
        stubMainMultistage();

        ColPaliPipeline.PageSearch r = pipeline.searchPagesDetailed(reqK(200), QV);

        assertFallback(r);
        JsonNode batch = JSON.readTree(pooled.getAllServeEvents().get(0).getRequest().getBody());
        for (JsonNode s : batch.path("searches")) assertThat(s.path("limit").asInt()).isEqualTo(400);
        JsonNode q = lastBody(main, "/collections/docs_pages/points/query");
        assertThat(prefetchLimits(q)).containsExactly(200, 200);
        assertThat(q.path("limit").asInt()).isEqualTo(20 + 16);
    }

    @Test
    void depthCaps_breakerOpen_skipsPooled_andUsesTheSingleCap() throws Exception {
        serverSearchCaps();
        setField(pipeline, "splitQuery", true);
        setField(pipeline, "splitFallbackHoldSeconds", 30L);
        fakeClock();
        stubPooledBatch(503);
        stubMainMultistage();
        pipeline.searchPagesDetailed(reqK(20), QV);   // the fault opens the breaker
        main.resetRequests();
        pooled.resetRequests();

        ColPaliPipeline.PageSearch r = pipeline.searchPagesDetailed(reqK(200), QV);

        assertThat(r.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_FALLBACK);
        pooled.verify(0, anyRequestedFor(anyUrl()));
        JsonNode q = lastBody(main, "/collections/docs_pages/points/query");
        assertThat(prefetchLimits(q)).containsExactly(200, 200);
        assertThat(q.path("limit").asInt()).isEqualTo(20 + 16);
    }

    @Test
    void cap_zeroOrLess_meansNoCap() {
        assertThat(ColPaliPipeline.cap(200, 0)).isEqualTo(200);
        assertThat(ColPaliPipeline.cap(200, -1)).isEqualTo(200);
        assertThat(ColPaliPipeline.cap(200, 20)).isEqualTo(20);
        assertThat(ColPaliPipeline.cap(10, 20)).isEqualTo(10);
    }

    private static SearchRequest reqK(int pages) {
        return new SearchRequest("qdrant", "docs", "q", pages, null);
    }

    private static JsonNode lastBody(WireMockServer server, String url) throws IOException {
        List<com.github.tomakehurst.wiremock.stubbing.ServeEvent> events = server.getAllServeEvents().stream()
                .filter(e -> e.getRequest().getUrl().equals(url)).toList();
        assertThat(events).isNotEmpty();
        return JSON.readTree(events.get(0).getRequest().getBody());   // newest first
    }

    private static List<Integer> prefetchLimits(JsonNode query) {
        List<Integer> out = new ArrayList<>();
        query.path("prefetch").forEach(p -> out.add(p.path("limit").asInt()));
        return out;
    }

    // ---- helpers ------------------------------------------------------------

    private void assertFallback(ColPaliPipeline.PageSearch r) {
        assertThat(r.path()).isEqualTo(ColPaliPipeline.PageSearch.PATH_FALLBACK);
        assertThat(r.warnings()).containsExactly(ColPaliPipeline.SPLIT_FALLBACK_WARNING);
        assertThat(r.warnings().get(0)).doesNotContainIgnoringCase("sidecar");
        assertThat(r.hits()).hasSize(1);
        assertThat(pipeline.splitStatus()).isEqualTo("fallback");
        // The fallback is today's multistage query on the main instance.
        main.verify(1, postRequestedFor(urlEqualTo("/collections/docs_pages/points/query")));
        assertThat(new String(main.getAllServeEvents().get(0).getRequest().getBody())).contains("\"prefetch\"");
    }

    private void stubMainMultistage() {
        main.stubFor(post(urlEqualTo("/collections/docs_pages/points/query"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"points\":["
                        + HIT.formatted("A", "0.9", 3, 3) + "]}}")));
    }

    private void stubSidecarAndMainForIngest() {
        main.stubFor(post(urlEqualTo("/embed_pages"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"embeddings":[
                          {"page_id":"d-1:1","original":[[0.1,0.2]],"pooled_rows":[[0.3,0.4]],"pooled_cols":[[0.5,0.6]]},
                          {"page_id":"d-1:2","original":[[0.1,0.2]],"pooled_rows":[[0.3,0.4]],"pooled_cols":[[0.5,0.6]]}
                        ]}""")));
        main.stubFor(get(urlEqualTo("/collections/docs_pages"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"config\":{\"params\":{}}}}")));
        main.stubFor(put(urlPathEqualTo("/collections/docs_pages/index"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
        main.stubFor(put(urlPathEqualTo("/collections/docs_pages/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
        main.stubFor(post(urlPathEqualTo("/collections/docs_pages/points/count"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"count\":2}}")));
    }

    private static SearchRequest req(Map<String, Object> filter) {
        return new SearchRequest("qdrant", "docs", "q", 5, filter);
    }

    private static IngestRequest ingestReq() {
        return new IngestRequest(SourceType.PATH, "/tmp/test.pdf", null, "docs", null, 0L, "qdrant", null);
    }

    private static ColPaliPipeline newPipeline(String baseUrl, String storeRoot) throws Exception {
        PageRasterizer rasterizer = new PageRasterizer();
        setField(rasterizer, "dpi", 72);
        setField(rasterizer, "imageType", "RGB");
        TextLayerProbe probe = new TextLayerProbe();
        setField(probe, "thresholdLow", 50);
        setField(probe, "thresholdFull", 500);
        ColPaliClient sidecar = new ColPaliClient();
        setField(sidecar, "baseUrl", baseUrl);
        setField(sidecar, "connectTimeoutSeconds", 5L);
        setField(sidecar, "requestTimeoutSeconds", 10L);
        setField(sidecar, "batchSize", 16);
        setField(sidecar, "objectMapper", JSON);
        invokeInit(sidecar);
        QdrantClient qdrant = new QdrantClient(baseUrl, "", 5, 10, JSON, null, "rest");
        FilesystemPageImageStore store = new FilesystemPageImageStore();
        setField(store, "configuredImpl", "filesystem");
        setField(store, "rootPath", storeRoot);
        invokeInit(store);
        ColPaliPipeline pipeline = new ColPaliPipeline();
        setField(pipeline, "rasterizer", rasterizer);
        setField(pipeline, "textLayerProbe", probe);
        setField(pipeline, "sidecar", sidecar);
        setField(pipeline, "qdrant", qdrant);
        setField(pipeline, "imageStore", store);
        setField(pipeline, "prefetchMultiplier", 10);
        setField(pipeline, "multivectorUpsertBatchSize", 8);
        return pipeline;
    }

    private static FetchedFile pdfFixture(int numPages) throws IOException {
        try (PDDocument doc = new PDDocument(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            for (int i = 0; i < numPages; i++) {
                doc.addPage(new PDPage(PDRectangle.A6));
            }
            doc.save(out);
            return new FetchedFile("test.pdf", "application/pdf", out.toByteArray());
        }
    }

    private static Object readField(Object target, String name) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        return f.get(target);
    }

    private static void setField(Object target, String name, Object value) throws Exception {
        Class<?> c = target.getClass();
        while (c != null) {
            try {
                Field f = c.getDeclaredField(name);
                f.setAccessible(true);
                f.set(target, value);
                return;
            } catch (NoSuchFieldException e) {
                c = c.getSuperclass();
            }
        }
        throw new NoSuchFieldException(name);
    }

    private static void invokeInit(Object o) throws Exception {
        Method m = o.getClass().getDeclaredMethod("init");
        m.setAccessible(true);
        m.invoke(o);
    }
}
