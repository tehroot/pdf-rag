package org.hayden;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.SparseVector;
import org.hayden.ingest.IngestException;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.get;
import static com.github.tomakehurst.wiremock.client.WireMock.matchingJsonPath;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.put;
import static com.github.tomakehurst.wiremock.client.WireMock.putRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class QdrantClientSparseTest {

    private WireMockServer server;
    private QdrantClient client;

    @BeforeEach
    void start() {
        server = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        server.start();
        client = new QdrantClient("http://127.0.0.1:" + server.port(), "test-key",
                5, 30, new ObjectMapper(), null, "rest");
    }

    @AfterEach
    void stop() {
        server.stop();
    }

    @Test
    void createCollection_withSparse_sendsUnnamedDenseAndSparseBlock() {
        server.stubFor(put(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));

        client.createCollection("docs", 384, "text_bm25",
                new QdrantClient.SparseIndexConfig(true, false, 5000));

        server.verify(putRequestedFor(urlEqualTo("/collections/docs"))
                .withRequestBody(matchingJsonPath("$.vectors.size", com.github.tomakehurst.wiremock.client.WireMock.equalTo("384")))
                .withRequestBody(matchingJsonPath("$.vectors.distance", com.github.tomakehurst.wiremock.client.WireMock.equalTo("Cosine")))
                .withRequestBody(matchingJsonPath("$.sparse_vectors.text_bm25.modifier", com.github.tomakehurst.wiremock.client.WireMock.equalTo("idf")))
                .withRequestBody(matchingJsonPath("$.sparse_vectors.text_bm25.index.on_disk", com.github.tomakehurst.wiremock.client.WireMock.equalTo("false")))
                .withRequestBody(matchingJsonPath("$.sparse_vectors.text_bm25.index.full_scan_threshold", com.github.tomakehurst.wiremock.client.WireMock.equalTo("5000"))));
    }

    @Test
    void getCollection_detectsSparseCapability() {
        server.stubFor(get(urlEqualTo("/collections/hybrid"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "status":"green","points_count":10,
                          "config":{"params":{
                            "vectors":{"size":384,"distance":"Cosine"},
                            "sparse_vectors":{"text_bm25":{"modifier":"idf"}}
                          }}
                        }}""")));
        server.stubFor(get(urlEqualTo("/collections/dense"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "status":"green","points_count":10,
                          "config":{"params":{"vectors":{"size":384,"distance":"Cosine"}}}
                        }}""")));

        QdrantClient.CollectionInfo h = client.getCollection("hybrid");
        assertThat(h.hasSparseVectors()).isTrue();
        assertThat(h.sparseVectorNames()).containsExactly("text_bm25");
        assertThat(h.dim()).isEqualTo(384);

        QdrantClient.CollectionInfo d = client.getCollection("dense");
        assertThat(d.hasSparseVectors()).isFalse();
        assertThat(d.sparseVectorNames()).isEmpty();
    }

    @Test
    void ensureCollection_throwsOnForeignSparseName_butAllowsDenseOnly() {
        server.stubFor(get(urlEqualTo("/collections/splade_kb"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"config":{"params":{
                          "vectors":{"size":384,"distance":"Cosine"},
                          "sparse_vectors":{"text_splade":{}}
                        }}}}""")));
        server.stubFor(get(urlEqualTo("/collections/dense_kb"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"config":{"params":{
                          "vectors":{"size":384,"distance":"Cosine"}
                        }}}}""")));

        QdrantClient.SparseIndexConfig cfg = new QdrantClient.SparseIndexConfig(true, false, 5000);
        assertThatThrownBy(() -> client.ensureCollection("splade_kb", 384, "text_bm25", cfg))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("text_splade");

        QdrantClient.CollectionInfo info = client.ensureCollection("dense_kb", 384, "text_bm25", cfg);
        assertThat(info.hasSparseVectors()).isFalse();
    }

    @Test
    void upsertPoints_withSparse_usesMapFormWithEmptyKey_andBareArrayWhenEmpty() {
        server.stubFor(put(urlEqualTo("/collections/docs/points?wait=true"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"status\":\"completed\"}}")));

        QdrantClient.Point p1 = new QdrantClient.Point(
                "00000000-0000-5000-8000-000000000001",
                new float[]{1.0f, 0.0f},
                new SparseVector(new int[]{7, 42}, new float[]{1.2f, 0.9f}),
                Map.of("text", "alpha"));
        QdrantClient.Point p2 = new QdrantClient.Point(
                "00000000-0000-5000-8000-000000000002",
                new float[]{0.0f, 1.0f},
                null,
                Map.of("text", ""));

        client.upsertPoints("docs", List.of(p1, p2), "text_bm25");

        server.verify(putRequestedFor(urlEqualTo("/collections/docs/points?wait=true"))
                .withRequestBody(matchingJsonPath("$.points[0].vector[''][0]"))
                .withRequestBody(matchingJsonPath("$.points[0].vector.text_bm25.indices[0]",
                        com.github.tomakehurst.wiremock.client.WireMock.equalTo("7")))
                .withRequestBody(matchingJsonPath("$.points[1].vector[1]")));
    }

    @Test
    void queryHybrid_sendsFusionRrfAndDbsf_andParsesHits() {
        server.stubFor(post(urlEqualTo("/collections/docs/points/query"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"points":[
                          {"id":"p1","score":0.75,"payload":{"filename":"a.pdf","text":"hello"}},
                          {"id":"p2","score":0.5,"payload":{"filename":"b.pdf","text":"world"}}
                        ]}}""")));

        List<QdrantClient.SearchHitRaw> hits = client.queryHybrid(
                "docs", new float[]{0.1f, 0.2f},
                new SparseVector(new int[]{10}, new float[]{1.0f}),
                "text_bm25", 25, 5, "rrf", Map.of("filename", "a.pdf"));

        assertThat(hits).hasSize(2);
        assertThat(hits.get(0).id()).isEqualTo("p1");
        assertThat(hits.get(0).score()).isEqualTo(0.75);

        server.verify(postRequestedFor(urlEqualTo("/collections/docs/points/query"))
                .withRequestBody(matchingJsonPath("$.prefetch[0].query[0]"))
                .withRequestBody(matchingJsonPath("$.prefetch[0].limit",
                        com.github.tomakehurst.wiremock.client.WireMock.equalTo("25")))
                .withRequestBody(matchingJsonPath("$.prefetch[1].using",
                        com.github.tomakehurst.wiremock.client.WireMock.equalTo("text_bm25")))
                .withRequestBody(matchingJsonPath("$.query.fusion",
                        com.github.tomakehurst.wiremock.client.WireMock.equalTo("rrf")))
                .withRequestBody(matchingJsonPath("$.filter.must[0].key",
                        com.github.tomakehurst.wiremock.client.WireMock.equalTo("filename"))));

        client.queryHybrid("docs", new float[]{0.1f, 0.2f},
                new SparseVector(new int[]{10}, new float[]{1.0f}),
                "text_bm25", 25, 5, "dbsf", null);
        server.verify(postRequestedFor(urlEqualTo("/collections/docs/points/query"))
                .withRequestBody(matchingJsonPath("$.query.fusion",
                        com.github.tomakehurst.wiremock.client.WireMock.equalTo("dbsf"))));
    }

    @Test
    void scrollCountSnapshotAndRecover_sendExpectedPaths() {
        server.stubFor(post(urlEqualTo("/collections/docs/points/scroll"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "points":[{"id":"id-1","vector":[0.5,0.5],"payload":{"text":"hi"}}],
                          "next_page_offset":"id-2"
                        }}""")));
        server.stubFor(post(urlEqualTo("/collections/docs/points/count"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"count\":123}}")));
        server.stubFor(post(urlEqualTo("/collections/docs/snapshots?wait=true"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"name\":\"docs-snap.snapshot\"}}")));
        server.stubFor(put(urlEqualTo("/collections/docs_new/snapshots/recover?wait=true"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));

        QdrantClient.ScrollPage page = client.scroll("docs", 10, null, true, true);
        assertThat(page.points()).hasSize(1);
        assertThat(page.points().get(0).vector()).containsExactly(0.5f, 0.5f);
        assertThat(page.nextOffset()).isEqualTo("id-2");

        assertThat(client.countExact("docs")).isEqualTo(123L);
        String snap = client.createSnapshot("docs");
        assertThat(snap).isEqualTo("docs-snap.snapshot");
        client.recoverSnapshot("docs_new", "file:///qdrant/storage/snapshots/docs/" + snap);

        server.verify(putRequestedFor(urlEqualTo("/collections/docs_new/snapshots/recover?wait=true"))
                .withRequestBody(matchingJsonPath("$.location",
                        com.github.tomakehurst.wiremock.client.WireMock.equalTo(
                                "file:///qdrant/storage/snapshots/docs/docs-snap.snapshot"))));
    }
}
