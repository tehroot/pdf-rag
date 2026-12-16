package org.hayden;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.qdrant.ChunkPipeline;
import org.hayden.backend.qdrant.ColPaliClient;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.backend.qdrant.Embedder;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.fusion.ConfidenceCalculator;
import org.hayden.backend.qdrant.fusion.FusionEngine;
import org.hayden.backend.qdrant.fusion.ResultDeduper;
import org.hayden.backend.qdrant.fusion.RrfFusion;
import org.hayden.backend.qdrant.fusion.SearchTrace;
import org.hayden.ingest.SearchHit;
import org.hayden.ingest.SearchRequest;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.lang.reflect.Field;
import java.util.List;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.anyUrl;
import static com.github.tomakehurst.wiremock.client.WireMock.deleteRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.get;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.putRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.client.WireMock.urlPathEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * {@link FusionEngine#searchTraced}: the query vectors, the stage timings, the
 * L1 page of a hit, and the visual query check (public-search v1 §11, corpus
 * map L1). One WireMock server plays the embedder, the sidecar and Qdrant.
 */
class SearchTraceTest {

    private WireMockServer mock;
    private FusionEngine engine;

    @BeforeEach
    void start() throws Exception {
        mock = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        mock.start();
        engine = newEngine(("http://127.0.0.1:" + mock.port()));
    }

    @AfterEach
    void stop() {
        mock.stop();
    }

    private void stubVisualKb() {
        mock.stubFor(get(urlEqualTo("/collections/kb_pages"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"config":{"params":{"vectors":{}}}}}""")));
        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"data":[{"embedding":[0.1,0.2,0.3]}]}""")));
        mock.stubFor(post(urlPathEqualTo("/collections/kb/points/search"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[
                          {"id":"c1","score":0.9,"payload":{"doc_id":"d1","chunk_index":0,
                           "page_start":3,"page_end":4,"text":"alpha","filename":"a.pdf"}},
                          {"id":"c2","score":0.8,"payload":{"doc_id":"d2","chunk_index":0,
                           "page_start":1,"page_end":1,"text":"beta","filename":"b.pdf"}}
                        ]}""")));
        mock.stubFor(post(urlPathEqualTo("/collections/kb_pages/points/query"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"points":[
                          {"id":"p1","score":40.0,"payload":{"doc_id":"d1","page_number":4,"text_quality":2}},
                          {"id":"p2","score":30.0,"payload":{"doc_id":"d9","page_number":7,"text_quality":2}}
                        ]}}""")));
    }

    private static SearchRequest req(String mode) {
        return new SearchRequest("qdrant", "kb", "rate limiting", 5, null, mode, null);
    }

    @Test
    void fusion_returnsBothQueryVectors_andTheMatchedPage() {
        stubVisualKb();
        mock.stubFor(post(urlEqualTo("/embed_query"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"vectors":[[1.0,0.0],[0.0,1.0],[0.5,0.5]]}""")));

        SearchTrace t = engine.searchTraced(req("auto"), "qdrant", null);

        assertThat(t.response().fusionMode()).isEqualTo("fusion");
        assertThat(t.vectors().visual()).hasDimensions(3, 2);
        assertThat(t.vectors().text()).containsExactly(0.1f, 0.2f, 0.3f);
        assertThat(t.timings().embedTextMs()).isGreaterThanOrEqualTo(0);
        assertThat(t.visualDepth()).isEqualTo(2);       // the pages that the visual side ranked

        SearchHit d1 = t.response().hits().stream()
                .filter(h -> "d1".equals(h.docId())).findFirst().orElseThrow();
        assertThat(d1.page()).isEqualTo(4);            // matched page hit, not page_start 3
        assertThat(d1.effectivePage()).isEqualTo(4);

        SearchHit d2 = t.response().hits().stream()
                .filter(h -> "d2".equals(h.docId())).findFirst().orElseThrow();
        assertThat(d2.page()).isNull();                // no page hit for d2
        assertThat(d2.effectivePage()).isEqualTo(1);   // falls back to page_start

        SearchHit orphan = t.response().hits().stream()
                .filter(h -> "d9".equals(h.docId())).findFirst().orElseThrow();
        assertThat(orphan.page()).isEqualTo(7);        // visual-only hit carries its page

        // The search path writes nothing.
        mock.verify(0, putRequestedFor(anyUrl()));
        mock.verify(0, deleteRequestedFor(anyUrl()));
    }

    @Test
    void visualQueryCheck_refusal_propagates_beforeAnyQdrantSearch() {
        stubVisualKb();
        mock.stubFor(post(urlEqualTo("/embed_query"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"vectors":[[1.0,0.0],[0.0,1.0],[0.5,0.5]]}""")));

        assertThatThrownBy(() -> engine.searchTraced(req("auto"), "qdrant", qv -> {
            if (qv.length > 2) throw new IllegalArgumentException("too many rows: " + qv.length);
        })).isInstanceOf(IllegalArgumentException.class).hasMessageContaining("too many rows: 3");

        mock.verify(0, postRequestedFor(urlPathEqualTo("/collections/kb/points/search")));
        mock.verify(0, postRequestedFor(urlPathEqualTo("/collections/kb_pages/points/query")));
    }

    @Test
    void sidecarDown_fallsBackToText_withNoVisualVectors() {
        stubVisualKb();
        mock.stubFor(post(urlEqualTo("/embed_query"))
                .willReturn(aResponse().withStatus(500).withBody("boom")));

        SearchTrace t = engine.searchTraced(req("auto"), "qdrant", qv -> {
            throw new AssertionError("the check must not run when the embed failed");
        });

        assertThat(t.response().fusionMode()).isEqualTo("text_only_fallback");
        assertThat(t.response().warnings()).hasSize(1);
        assertThat(t.vectors().visual()).isNull();
        assertThat(t.vectors().text()).isNotNull();
        assertThat(t.visualDepth()).isZero();
        // One text embed only, also on the fallback path.
        mock.verify(1, postRequestedFor(urlEqualTo("/v1/embeddings")));
    }

    @Test
    void textOnly_hasNoVisualVectors_andNoSidecarCall() {
        stubVisualKb();

        SearchTrace t = engine.searchTraced(req("text_only"), "qdrant", null);

        assertThat(t.response().fusionMode()).isEqualTo("text_only");
        assertThat(t.vectors().visual()).isNull();
        assertThat(t.vectors().text()).hasSize(3);
        assertThat(t.visualDepth()).isZero();
        mock.verify(0, postRequestedFor(urlEqualTo("/embed_query")));
    }

    @Test
    void search_equalsTracedResponse() {
        stubVisualKb();
        mock.stubFor(post(urlEqualTo("/embed_query"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"vectors":[[1.0,0.0]]}""")));

        var plain = engine.search(req("auto"), "qdrant");
        var traced = engine.searchTraced(req("auto"), "qdrant", null).response();

        assertThat(plain).isEqualTo(traced);
    }

    // ---- wiring (plain JUnit, no CDI) -----------------------------------------

    static FusionEngine newEngine(String baseUrl) throws Exception {
        Embedder embedder = new Embedder();
        set(embedder, "baseUrl", baseUrl + "/v1");
        set(embedder, "apiKey", "");
        set(embedder, "model", "test-embed");
        set(embedder, "batchSize", 64);
        set(embedder, "connectTimeoutSeconds", 5L);
        set(embedder, "requestTimeoutSeconds", 10L);
        set(embedder, "objectMapper", new ObjectMapper());
        init(embedder);

        QdrantClient qdrant = new QdrantClient();
        set(qdrant, "baseUrl", baseUrl);
        set(qdrant, "apiKey", "");
        set(qdrant, "distance", "Cosine");
        set(qdrant, "connectTimeoutSeconds", 5L);
        set(qdrant, "requestTimeoutSeconds", 10L);
        set(qdrant, "objectMapper", new ObjectMapper());
        init(qdrant);

        ColPaliClient sidecar = new ColPaliClient();
        set(sidecar, "baseUrl", baseUrl);
        set(sidecar, "connectTimeoutSeconds", 5L);
        set(sidecar, "requestTimeoutSeconds", 10L);
        set(sidecar, "batchSize", 16);
        set(sidecar, "objectMapper", new ObjectMapper());
        init(sidecar);

        ChunkPipeline chunks = new ChunkPipeline();
        set(chunks, "embedder", embedder);
        set(chunks, "qdrant", qdrant);

        ColPaliPipeline pages = new ColPaliPipeline();
        set(pages, "sidecar", sidecar);
        set(pages, "qdrant", qdrant);
        set(pages, "prefetchMultiplier", 10);

        ConfidenceCalculator confidence = new ConfidenceCalculator();
        set(confidence, "weightText", 0.4);
        set(confidence, "weightVisual", 0.4);
        set(confidence, "weightAgreement", 0.2);
        set(confidence, "thresholdHigh", 0.7);
        set(confidence, "thresholdMedium", 0.4);
        set(confidence, "textScoreFloor", 1.0);
        set(confidence, "visualScoreFloor", 50.0);

        ResultDeduper deduper = new ResultDeduper();
        set(deduper, "enabled", true);

        FusionEngine e = new FusionEngine();
        set(e, "chunks", chunks);
        set(e, "pages", pages);
        set(e, "confidence", confidence);
        set(e, "deduper", deduper);
        set(e, "strategies", new ListInstance<>(List.of(new RrfFusion())));
        set(e, "defaultMode", "auto");
        set(e, "defaultStrategyName", "rrf");
        set(e, "rrfK", 60);
        set(e, "weightedText", 0.5);
        set(e, "weightedVisual", 0.5);
        set(e, "textScoreFloor", 1.0);
        set(e, "visualScoreFloor", 50.0);
        set(e, "nTextMultiplier", 4);
        set(e, "nPagesMultiplier", 2);
        set(e, "dedupHeadroom", 2);
        return e;
    }

    private static void set(Object target, String name, Object value) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        f.set(target, value);
    }

    private static void init(Object o) throws Exception {
        var m = o.getClass().getDeclaredMethod("init");
        m.setAccessible(true);
        m.invoke(o);
    }

    /** Minimal CDI Instance<T> over a list (iteration only). */
    static final class ListInstance<T> implements jakarta.enterprise.inject.Instance<T> {
        private final List<T> backing;

        ListInstance(List<T> backing) {
            this.backing = backing;
        }

        @Override public java.util.Iterator<T> iterator() { return backing.iterator(); }
        @Override public jakarta.enterprise.inject.Instance<T> select(java.lang.annotation.Annotation... a) { throw new UnsupportedOperationException(); }
        @Override public <U extends T> jakarta.enterprise.inject.Instance<U> select(Class<U> c, java.lang.annotation.Annotation... a) { throw new UnsupportedOperationException(); }
        @Override public <U extends T> jakarta.enterprise.inject.Instance<U> select(jakarta.enterprise.util.TypeLiteral<U> t, java.lang.annotation.Annotation... a) { throw new UnsupportedOperationException(); }
        @Override public boolean isUnsatisfied() { return backing.isEmpty(); }
        @Override public boolean isAmbiguous() { return false; }
        @Override public void destroy(T instance) { }
        @Override public jakarta.enterprise.inject.Instance.Handle<T> getHandle() { throw new UnsupportedOperationException(); }
        @Override public Iterable<? extends jakarta.enterprise.inject.Instance.Handle<T>> handles() { return java.util.Collections.emptyList(); }
        @Override public T get() { return backing.isEmpty() ? null : backing.get(0); }
    }
}
