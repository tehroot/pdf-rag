package org.hayden;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.KnowledgeBaseSummary;
import org.hayden.backend.qdrant.Bm25SparseEncoder;
import org.hayden.backend.qdrant.ChunkPipeline;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.ingest.SearchRequest;
import org.hayden.ingest.SearchResponse;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.lang.reflect.Field;
import java.util.List;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.equalTo;
import static com.github.tomakehurst.wiremock.client.WireMock.get;
import static com.github.tomakehurst.wiremock.client.WireMock.matchingJsonPath;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.within;

class ChunkPipelineHybridTest {

    private WireMockServer server;
    private ChunkPipeline pipeline;

    @BeforeEach
    void start() throws Exception {
        server = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        server.start();
        QdrantClient qdrant = new QdrantClient("http://127.0.0.1:" + server.port(), "",
                5, 30, new ObjectMapper(), null, "rest");
        pipeline = new ChunkPipeline();
        set(pipeline, "qdrant", qdrant);
        set(pipeline, "sparse", new Bm25SparseEncoder(true, "text_bm25", 1.5, 0.75, 90.0, 2));
        set(pipeline, "sparseFusion", "rrf");
        set(pipeline, "sparsePrefetchMultiplier", 5);
        set(pipeline, "sparsePrefetchMax", 400);
        set(pipeline, "upsertBatchSize", 128);
    }

    @AfterEach
    void stop() {
        server.stop();
    }

    @Test
    void hybridSearchNormalizesMaxScoreToOneAndCapsPrefetch() {
        server.stubFor(get(urlEqualTo("/collections/dtic"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"points_count":100,"config":{"params":{
                          "vectors":{"size":4,"distance":"Cosine"},
                          "sparse_vectors":{"text_bm25":{"modifier":"idf"}}
                        }}}}""")));
        server.stubFor(post(urlEqualTo("/collections/dtic/points/query"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"points":[
                          {"id":"1","score":0.50,"payload":{"text":"AN/APG-68 radar","filename":"a.pdf","doc_id":"d1","chunk_index":0,"page_start":1,"page_end":1}},
                          {"id":"2","score":0.25,"payload":{"text":"other","filename":"b.pdf","doc_id":"d2","chunk_index":0,"page_start":2,"page_end":2}}
                        ]}}""")));

        // topK=200 * mult=5 = 1000, must be capped at sparsePrefetchMax=400
        SearchRequest req = new SearchRequest("qdrant", "dtic", "AN/APG-68 radar", 200, null, "text_only", null, true);
        SearchResponse resp = pipeline.searchChunks(req, new float[]{1f, 0f, 0f, 0f});

        assertThat(resp.hits()).hasSize(2);
        assertThat(resp.hits().get(0).score()).isCloseTo(1.0, within(1e-6));
        assertThat(resp.hits().get(0).textScore()).isCloseTo(1.0, within(1e-6));
        assertThat(resp.hits().get(1).score()).isCloseTo(0.5, within(1e-6));

        server.verify(postRequestedFor(urlEqualTo("/collections/dtic/points/query"))
                .withRequestBody(matchingJsonPath("$.prefetch[0].limit", equalTo("400")))
                .withRequestBody(matchingJsonPath("$.prefetch[1].using", equalTo("text_bm25"))));
    }

    @Test
    void useLexicalFalseForcesDensePointsSearch() {
        server.stubFor(post(urlEqualTo("/collections/dtic/points/search"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[
                          {"id":"1","score":0.82,"payload":{"text":"hi","filename":"a.pdf","doc_id":"d1","chunk_index":0,"page_start":1,"page_end":1}}
                        ]}""")));

        SearchRequest req = new SearchRequest("qdrant", "dtic", "radar", 5, null, "text_only", null, false);
        SearchResponse resp = pipeline.searchChunks(req, new float[]{1f, 0f, 0f, 0f});

        assertThat(resp.hits()).hasSize(1);
        assertThat(resp.hits().get(0).score()).isCloseTo(0.82, within(1e-6));
        server.verify(0, postRequestedFor(urlEqualTo("/collections/dtic/points/query")));
        server.verify(1, postRequestedFor(urlEqualTo("/collections/dtic/points/search")));
    }

    @Test
    void foreignSparseNameDegradesToDenseSearch() {
        server.stubFor(get(urlEqualTo("/collections/splade"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"points_count":10,"config":{"params":{
                          "vectors":{"size":4,"distance":"Cosine"},
                          "sparse_vectors":{"text_splade":{}}
                        }}}}""")));
        server.stubFor(post(urlEqualTo("/collections/splade/points/search"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[
                          {"id":"1","score":0.77,"payload":{"text":"hi","filename":"a.pdf","doc_id":"d1","chunk_index":0,"page_start":1,"page_end":1}}
                        ]}""")));

        SearchRequest req = new SearchRequest("qdrant", "splade", "radar", 5, null, "text_only", null, true);
        SearchResponse resp = pipeline.searchChunks(req, new float[]{1f, 0f, 0f, 0f});

        assertThat(resp.hits()).hasSize(1);
        assertThat(resp.hits().get(0).score()).isCloseTo(0.77, within(1e-6));
        server.verify(0, postRequestedFor(urlEqualTo("/collections/splade/points/query")));
    }

    @Test
    void listKbCollectionsReportsLexicalIndexFlag() {
        server.stubFor(get(urlEqualTo("/collections"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"collections":[{"name":"kb_lex"},{"name":"kb_dense"}]}}""")));
        server.stubFor(get(urlEqualTo("/collections/kb_lex"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"points_count":5,"config":{"params":{
                          "vectors":{"size":384,"distance":"Cosine"},
                          "sparse_vectors":{"text_bm25":{"modifier":"idf"}}
                        }}}}""")));
        server.stubFor(get(urlEqualTo("/collections/kb_dense"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"points_count":7,"config":{"params":{
                          "vectors":{"size":384,"distance":"Cosine"}
                        }}}}""")));

        List<KnowledgeBaseSummary> kbs = pipeline.listKbCollections();
        assertThat(kbs).hasSize(2);
        assertThat(kbs.get(0).lexicalIndexEnabled()).isTrue();
        assertThat(kbs.get(1).lexicalIndexEnabled()).isFalse();
    }

    private static void set(Object target, String field, Object val) throws Exception {
        Field f = target.getClass().getDeclaredField(field);
        f.setAccessible(true);
        f.set(target, val);
    }
}
