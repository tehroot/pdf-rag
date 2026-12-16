package org.hayden;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.qdrant.QdrantAuthException;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.QdrantGrpcUpserter;
import org.hayden.ingest.IngestException;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.lang.reflect.Field;
import java.util.List;
import java.util.Map;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.equalTo;
import static com.github.tomakehurst.wiremock.client.WireMock.equalToJson;
import static com.github.tomakehurst.wiremock.client.WireMock.get;
import static com.github.tomakehurst.wiremock.client.WireMock.matchingJsonPath;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.put;
import static com.github.tomakehurst.wiremock.client.WireMock.putRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.client.WireMock.urlPathEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class QdrantClientTest {

    private WireMockServer server;
    private QdrantClient client;

    @BeforeEach
    void start() throws Exception {
        server = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        server.start();
        client = newClient(("http://127.0.0.1:" + server.port()), "Cosine", "");
    }

    @AfterEach
    void stop() {
        server.stop();
    }

    @Test
    void listCollections_parsesNames() {
        server.stubFor(get(urlEqualTo("/collections"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("""
                                {"result":{"collections":[
                                  {"name":"docs"},
                                  {"name":"reports"}
                                ]}}""")));

        List<QdrantClient.CollectionSummary> out = client.listCollections();

        assertThat(out).extracting(QdrantClient.CollectionSummary::name)
                .containsExactly("docs", "reports");
    }

    @Test
    void getCollection_returnsNullOn404() {
        server.stubFor(get(urlEqualTo("/collections/missing"))
                .willReturn(aResponse().withStatus(404).withBody("{}")));

        assertThat(client.getCollection("missing")).isNull();
    }

    @Test
    void getCollection_parsesDimAndCounts() {
        // vectors_count is null on real 1.10+ Qdrant (deprecated); points_count
        // is the reliable population metric. The null must parse without error.
        server.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("""
                                {"result":{
                                  "points_count": 42,
                                  "vectors_count": null,
                                  "config":{"params":{"vectors":{"size":384,"distance":"Cosine"}}}
                                }}""")));

        QdrantClient.CollectionInfo info = client.getCollection("docs");
        assertThat(info).isNotNull();
        assertThat(info.dim()).isEqualTo(384);
        assertThat(info.points_count).isEqualTo(42);
        assertThat(info.vectors_count).isZero();   // null → 0 on the primitive field
    }

    @Test
    void ensurePayloadIndexes_createsOnlyMissing() {
        // doc_id is already indexed; filename + chunk_index are not.
        server.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "config":{"params":{"vectors":{"size":3,"distance":"Cosine"}}},
                          "payload_schema":{"doc_id":{"data_type":"keyword","points":42}}
                        }}""")));
        server.stubFor(put(urlPathEqualTo("/collections/docs/index"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

        Map<String, String> fields = new java.util.LinkedHashMap<>();
        fields.put("doc_id", "keyword");
        fields.put("filename", "keyword");
        fields.put("chunk_index", "integer");
        client.ensurePayloadIndexes("docs", fields);

        server.verify(2, putRequestedFor(urlPathEqualTo("/collections/docs/index")));
        server.verify(putRequestedFor(urlPathEqualTo("/collections/docs/index"))
                .withRequestBody(matchingJsonPath("$.field_name", equalTo("filename")))
                .withRequestBody(matchingJsonPath("$.field_schema", equalTo("keyword"))));
        server.verify(putRequestedFor(urlPathEqualTo("/collections/docs/index"))
                .withRequestBody(matchingJsonPath("$.field_name", equalTo("chunk_index")))
                .withRequestBody(matchingJsonPath("$.field_schema", equalTo("integer"))));
    }

    @Test
    void ensurePayloadIndexes_noopWhenAllPresent() {
        server.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "payload_schema":{
                            "doc_id":{"data_type":"keyword"},
                            "filename":{"data_type":"keyword"}
                          }
                        }}""")));

        client.ensurePayloadIndexes("docs", Map.of(
                "doc_id", "keyword", "filename", "keyword"));

        server.verify(0, putRequestedFor(urlPathEqualTo("/collections/docs/index")));
    }

    @Test
    void ensurePayloadIndexes_noopWhenCollectionMissing() {
        server.stubFor(get(urlEqualTo("/collections/gone"))
                .willReturn(aResponse().withStatus(404)));

        client.ensurePayloadIndexes("gone", Map.of("doc_id", "keyword"));

        server.verify(0, putRequestedFor(urlPathEqualTo("/collections/gone/index")));
    }

    @Test
    void ensurePayloadIndexes_toleratesAlreadyExists() {
        server.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"payload_schema":{}}}""")));
        server.stubFor(put(urlPathEqualTo("/collections/docs/index"))
                .willReturn(aResponse().withStatus(400).withBody("""
                        {"status":{"error":"index for field doc_id already exists"}}""")));

        // Must not throw.
        client.ensurePayloadIndexes("docs", Map.of("doc_id", "keyword"));
    }

    @Test
    void ensurePayloadIndexes_throwsOnOtherErrors() {
        server.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"payload_schema":{}}}""")));
        server.stubFor(put(urlPathEqualTo("/collections/docs/index"))
                .willReturn(aResponse().withStatus(500).withBody("boom")));

        assertThatThrownBy(() -> client.ensurePayloadIndexes("docs", Map.of("doc_id", "keyword")))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("HTTP 500");
    }

    @Test
    void deleteByDocId_issuesFilteredDelete() {
        server.stubFor(post(urlPathEqualTo("/collections/docs/points/delete"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

        boolean existed = client.deleteByDocId("docs", "d-1");

        assertThat(existed).isTrue();
        server.verify(postRequestedFor(urlPathEqualTo("/collections/docs/points/delete"))
                .withRequestBody(matchingJsonPath("$.filter.must[0].key", equalTo("doc_id")))
                .withRequestBody(matchingJsonPath("$.filter.must[0].match.value", equalTo("d-1"))));
    }

    @Test
    void deleteByDocId_returnsFalseOn404() {
        server.stubFor(post(urlPathEqualTo("/collections/gone/points/delete"))
                .willReturn(aResponse().withStatus(404)));

        assertThat(client.deleteByDocId("gone", "d-1")).isFalse();
    }

    @Test
    void countDocuments_facetsOnDocId_andCountsDistinctHits() {
        server.stubFor(post(urlPathEqualTo("/collections/docs/facet"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"hits":[
                          {"value":"doc-a","count":47},
                          {"value":"doc-b","count":12},
                          {"value":"doc-c","count":3}
                        ]}}""")));

        assertThat(client.countDocuments("docs")).isEqualTo(3L);
        server.verify(postRequestedFor(urlPathEqualTo("/collections/docs/facet"))
                .withRequestBody(matchingJsonPath("$.key", equalTo("doc_id")))
                .withRequestBody(matchingJsonPath("$.exact", equalTo("true"))));
    }

    @Test
    void countDocuments_returnsNullOn404_andZeroOnEmpty() {
        server.stubFor(post(urlPathEqualTo("/collections/gone/facet"))
                .willReturn(aResponse().withStatus(404)));
        server.stubFor(post(urlPathEqualTo("/collections/empty/facet"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"hits\":[]}}")));

        assertThat(client.countDocuments("gone")).isNull();
        assertThat(client.countDocuments("empty")).isZero();
    }

    @Test
    void ensureCollection_createsWhenMissing() {
        server.stubFor(get(urlEqualTo("/collections/new"))
                .willReturn(aResponse().withStatus(404)));
        server.stubFor(put(urlEqualTo("/collections/new"))
                .withRequestBody(matchingJsonPath("$.vectors.size", equalTo("8")))
                .withRequestBody(matchingJsonPath("$.vectors.distance", equalTo("Cosine")))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));

        client.ensureCollection("new", 8);

        server.verify(putRequestedFor(urlEqualTo("/collections/new")));
    }

    @Test
    void ensureCollection_rejectsDimMismatch() {
        server.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "config":{"params":{"vectors":{"size":768,"distance":"Cosine"}}}
                        }}""")));

        assertThatThrownBy(() -> client.ensureCollection("docs", 384))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("dim=768");
    }

    @Test
    void upsertPoints_sendsExpectedBody() {
        server.stubFor(put(urlPathEqualTo("/collections/docs/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

        client.upsertPoints("docs", List.of(
                new QdrantClient.Point("11111111-1111-1111-1111-111111111111",
                        new float[]{0.1f, 0.2f}, Map.of("text", "chunk-0"))));

        var captured = server.getAllServeEvents().get(0).getRequest();
        String body = new String(captured.getBody());
        assertThat(body).contains("11111111-1111-1111-1111-111111111111");
        assertThat(body).contains("\"text\":\"chunk-0\"");
        assertThat(captured.getUrl()).contains("wait=true");
    }

    @Test
    void search_passesFilterAndParsesHits() {
        server.stubFor(post(urlEqualTo("/collections/docs/points/search"))
                .withRequestBody(equalToJson("""
                        {"vector":[0.1,0.2],
                         "limit":3,
                         "with_payload":true,
                         "filter":{"must":[{"key":"source","match":{"value":"a.pdf"}}]}}"""))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[
                          {"id":"id-1","score":0.91,"payload":{"text":"hello"}},
                          {"id":"id-2","score":0.71,"payload":{"text":"world"}}
                        ]}""")));

        List<QdrantClient.SearchHitRaw> hits = client.search("docs",
                new float[]{0.1f, 0.2f}, 3,
                Map.of("source", "a.pdf"));

        assertThat(hits).hasSize(2);
        assertThat(hits.get(0).id()).isEqualTo("id-1");
        assertThat(hits.get(0).score()).isCloseTo(0.91, org.assertj.core.data.Offset.offset(1e-6));
        assertThat(hits.get(0).payload()).containsEntry("text", "hello");
    }

    // ---- multivector --------------------------------------------------------

    @Test
    void createMultivectorCollection_sendsExpectedBody() {
        server.stubFor(put(urlEqualTo("/collections/pages"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));

        Map<String, QdrantClient.MultiVectorConfig> namedVectors = new java.util.LinkedHashMap<>();
        namedVectors.put("original", QdrantClient.MultiVectorConfig.originalRerankOnly(128));
        namedVectors.put("pooled_rows", QdrantClient.MultiVectorConfig.pooled(128));
        namedVectors.put("pooled_cols", QdrantClient.MultiVectorConfig.pooled(128));
        client.createMultivectorCollection("pages", namedVectors);

        var captured = server.getAllServeEvents().get(0).getRequest();
        String body = new String(captured.getBody());
        assertThat(body).contains("\"original\"");
        assertThat(body).contains("\"pooled_rows\"");
        assertThat(body).contains("\"pooled_cols\"");
        assertThat(body).contains("\"max_sim\"");
        assertThat(body).contains("\"size\":128");
        // original is rerank-only → hnsw disabled, binary quantization on,
        // and full vectors on disk (mmap-served — RAM holds only the BQ codes).
        assertThat(body).contains("\"hnsw_config\":{\"m\":0}");
        assertThat(body).contains("\"quantization_config\"");
        assertThat(body).contains("\"binary\"");
        assertThat(body).contains("\"always_ram\":true");
        assertThat(body).contains("\"on_disk\":true");
        // pooled vectors stay RAM-resident: on_disk appears exactly once.
        assertThat(body.split("\"on_disk\":true", -1)).hasSize(2);
    }

    @Test
    void ensureMultivectorCollection_createsWhenMissing() {
        server.stubFor(get(urlEqualTo("/collections/pages"))
                .willReturn(aResponse().withStatus(404)));
        server.stubFor(put(urlEqualTo("/collections/pages"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));

        client.ensureMultivectorCollection("pages",
                Map.of("original", QdrantClient.MultiVectorConfig.originalRerankOnly(128),
                       "pooled_rows", QdrantClient.MultiVectorConfig.pooled(128)));

        server.verify(putRequestedFor(urlEqualTo("/collections/pages")));
    }

    @Test
    void ensureCollection_toleratesConcurrentCreateRace() {
        // Two ingests race: both GET 404, both PUT create, the loser gets a
        // conflict. The loser must re-GET and accept the winner's collection.
        server.stubFor(get(urlEqualTo("/collections/docs"))
                .inScenario("create-race")
                .whenScenarioStateIs(com.github.tomakehurst.wiremock.stubbing.Scenario.STARTED)
                .willReturn(aResponse().withStatus(404).withBody("{}")));
        server.stubFor(put(urlEqualTo("/collections/docs"))
                .inScenario("create-race")
                .willSetStateTo("created")
                .willReturn(aResponse().withStatus(409)
                        .withBody("{\"status\":{\"error\":\"already exists\"}}")));
        server.stubFor(get(urlEqualTo("/collections/docs"))
                .inScenario("create-race")
                .whenScenarioStateIs("created")
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "config":{"params":{"vectors":{"size":384,"distance":"Cosine"}}}
                        }}""")));

        client.ensureCollection("docs", 384);   // must not throw

        server.verify(putRequestedFor(urlEqualTo("/collections/docs")));
    }

    @Test
    void ensureCollection_concurrentCreateRace_stillRejectsDimMismatch() {
        // Same race, but the winner created the collection with a different
        // dim — the loser must still surface the mismatch, not swallow it.
        server.stubFor(get(urlEqualTo("/collections/docs"))
                .inScenario("race-dim")
                .whenScenarioStateIs(com.github.tomakehurst.wiremock.stubbing.Scenario.STARTED)
                .willReturn(aResponse().withStatus(404).withBody("{}")));
        server.stubFor(put(urlEqualTo("/collections/docs"))
                .inScenario("race-dim")
                .willSetStateTo("created")
                .willReturn(aResponse().withStatus(409)
                        .withBody("{\"status\":{\"error\":\"already exists\"}}")));
        server.stubFor(get(urlEqualTo("/collections/docs"))
                .inScenario("race-dim")
                .whenScenarioStateIs("created")
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "config":{"params":{"vectors":{"size":512,"distance":"Cosine"}}}
                        }}""")));

        assertThatThrownBy(() -> client.ensureCollection("docs", 384))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("dim=512");
    }

    @Test
    void ensureMultivectorCollection_toleratesConcurrentCreateRace() {
        // Same race on the <kb>_pages collection (two visual queue workers, or
        // eager creation from parallel directory ingests).
        server.stubFor(get(urlEqualTo("/collections/pages"))
                .inScenario("mv-race")
                .whenScenarioStateIs(com.github.tomakehurst.wiremock.stubbing.Scenario.STARTED)
                .willReturn(aResponse().withStatus(404).withBody("{}")));
        server.stubFor(put(urlEqualTo("/collections/pages"))
                .inScenario("mv-race")
                .willSetStateTo("created")
                .willReturn(aResponse().withStatus(409)
                        .withBody("{\"status\":{\"error\":\"already exists\"}}")));
        server.stubFor(get(urlEqualTo("/collections/pages"))
                .inScenario("mv-race")
                .whenScenarioStateIs("created")
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "config":{"params":{"vectors":{
                            "original":{"size":128},
                            "pooled_rows":{"size":128}
                          }}}
                        }}""")));

        client.ensureMultivectorCollection("pages",
                Map.of("original", QdrantClient.MultiVectorConfig.originalRerankOnly(128),
                       "pooled_rows", QdrantClient.MultiVectorConfig.pooled(128)));   // must not throw

        server.verify(putRequestedFor(urlEqualTo("/collections/pages")));
    }

    @Test
    void ensureMultivectorCollection_rejectsExistingSingleVectorCollection() {
        // A single-vector collection at the same name → shape mismatch error.
        server.stubFor(get(urlEqualTo("/collections/pages"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "config":{"params":{"vectors":{"size":1024,"distance":"Cosine"}}}
                        }}""")));

        assertThatThrownBy(() -> client.ensureMultivectorCollection("pages",
                Map.of("original", QdrantClient.MultiVectorConfig.originalRerankOnly(128))))
                .isInstanceOf(org.hayden.ingest.IngestException.class)
                .hasMessageContaining("single-vector");
    }

    @Test
    void ensureMultivectorCollection_existingMultivector_noOps() {
        // Multivector collection: CollectionInfo.dim() returns null because the
        // nested "vectors" field is a map, not a single object Jackson can parse.
        server.stubFor(get(urlEqualTo("/collections/pages"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "config":{"params":{}}
                        }}""")));

        client.ensureMultivectorCollection("pages",
                Map.of("original", QdrantClient.MultiVectorConfig.originalRerankOnly(128)));

        // Should NOT have called PUT to create.
        server.verify(0, putRequestedFor(urlEqualTo("/collections/pages")));
    }

    @Test
    void upsertMultivectorPoints_sendsNamedVectorBody() {
        server.stubFor(put(urlPathEqualTo("/collections/pages/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

        QdrantClient.MultiVectorPoint point = new QdrantClient.MultiVectorPoint(
                "11111111-1111-1111-1111-111111111111",
                Map.of(
                        "original", new float[][]{{0.1f, 0.2f}, {0.3f, 0.4f}},
                        "pooled_rows", new float[][]{{0.5f, 0.6f}}
                ),
                Map.of("doc_id", "d-1", "page_number", 7));
        client.upsertMultivectorPoints("pages", List.of(point));

        var captured = server.getAllServeEvents().get(0).getRequest();
        String body = new String(captured.getBody());
        assertThat(body).contains("11111111-1111-1111-1111-111111111111");
        assertThat(body).contains("\"original\":[[0.1,0.2],[0.3,0.4]]");
        assertThat(body).contains("\"pooled_rows\":[[0.5,0.6]]");
        assertThat(body).contains("\"doc_id\":\"d-1\"");
        assertThat(captured.getUrl()).contains("wait=true");
    }

    /** A gRPC upserter that always fails with the given exception. */
    private static QdrantGrpcUpserter failingUpserter(IngestException e) {
        return new QdrantGrpcUpserter() {
            @Override
            public void upsert(String collection, List<QdrantClient.MultiVectorPoint> points) {
                throw e;
            }
        };
    }

    private static QdrantClient.MultiVectorPoint onePagePoint() {
        return new QdrantClient.MultiVectorPoint(
                "11111111-1111-1111-1111-111111111111",
                Map.of("pooled_rows", new float[][]{{0.5f, 0.6f}}),
                Map.of("doc_id", "d-1", "page_number", 7));
    }

    @Test
    void upsertMultivectorPoints_grpcTransportFault_fallsBackToRest() throws Exception {
        server.stubFor(put(urlPathEqualTo("/collections/pages/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
        setField(client, "upsertTransport", "grpc");
        setField(client, "grpcUpserter", failingUpserter(new IngestException("UNAVAILABLE")));

        client.upsertMultivectorPoints("pages", List.of(onePagePoint()));

        server.verify(1, putRequestedFor(urlPathEqualTo("/collections/pages/points")));
    }

    @Test
    void upsertMultivectorPoints_grpcAuthFault_failsWithoutRestFallback() throws Exception {
        server.stubFor(put(urlPathEqualTo("/collections/pages/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
        setField(client, "upsertTransport", "grpc");
        QdrantAuthException auth = new QdrantAuthException("PERMISSION_DENIED",
                io.grpc.Status.PERMISSION_DENIED.asRuntimeException());
        setField(client, "grpcUpserter", failingUpserter(auth));

        assertThatThrownBy(() -> client.upsertMultivectorPoints("pages", List.of(onePagePoint())))
                .isSameAs(auth);

        // The key fault must not hide behind a REST write.
        server.verify(0, putRequestedFor(urlPathEqualTo("/collections/pages/points")));
    }

    @Test
    void queryMultistage_sendsExpectedShape_andParsesHits() throws Exception {
        server.stubFor(post(urlEqualTo("/collections/pages/points/query"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"points":[
                          {"id":"id-1","score":0.93,"payload":{"doc_id":"d-1","page_number":3}},
                          {"id":"id-2","score":0.81,"payload":{"doc_id":"d-2","page_number":1}}
                        ]}}""")));

        float[][] queryVecs = new float[][]{{0.1f, 0.2f}, {0.3f, 0.4f}, {0.5f, 0.6f}};
        List<QdrantClient.PrefetchSpec> prefetches = List.of(
                new QdrantClient.PrefetchSpec("pooled_rows", queryVecs, 100, 256, 2.0),
                new QdrantClient.PrefetchSpec("pooled_cols", queryVecs, 100));
        List<QdrantClient.SearchHitRaw> hits = client.queryMultistage(
                "pages", prefetches, "original", queryVecs, 10,
                Map.of("doc_id", "d-1"));

        assertThat(hits).hasSize(2);
        assertThat(hits.get(0).id()).isEqualTo("id-1");
        assertThat(hits.get(0).score()).isCloseTo(0.93, org.assertj.core.data.Offset.offset(1e-6));
        assertThat(hits.get(0).payload()).containsEntry("doc_id", "d-1");

        var captured = server.getAllServeEvents().get(0).getRequest();
        String body = new String(captured.getBody());
        assertThat(body).contains("\"prefetch\"");
        assertThat(body).contains("\"using\":\"pooled_rows\"");
        assertThat(body).contains("\"using\":\"pooled_cols\"");
        assertThat(body).contains("\"using\":\"original\"");
        assertThat(body).contains("\"limit\":100");
        assertThat(body).contains("\"limit\":10");
        assertThat(body).contains("\"with_payload\":true");
        assertThat(body).contains("\"filter\"");
        assertThat(body).contains("\"must\"");
        // hnsw_ef goes only on the stage that set it
        assertThat(body).containsOnlyOnce("\"hnsw_ef\":256");
        assertThat(body).containsOnlyOnce("\"oversampling\":2.0");
        assertThat(body).contains("\"rescore\":true");
        // the 6-arg overload sends no rerank params: the server default applies
        assertThat(new com.fasterxml.jackson.databind.ObjectMapper().readTree(body).has("params")).isFalse();
    }

    @Test
    void queryMultistage_pinsRerankRescore_atTopLevelOnly() throws Exception {
        server.stubFor(post(urlEqualTo("/collections/pages/points/query"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"points\":[]}}")));
        float[][] q = new float[][]{{0.1f, 0.2f}};
        List<QdrantClient.PrefetchSpec> prefetches = List.of(
                new QdrantClient.PrefetchSpec("pooled_rows", q, 50, 128, 2.0));

        for (boolean rescore : new boolean[]{false, true}) {
            server.resetRequests();
            client.queryMultistage("pages", prefetches, "original", q, 5, null, rescore);

            var body = new com.fasterxml.jackson.databind.ObjectMapper().readTree(
                    server.getAllServeEvents().get(0).getRequest().getBody());
            var pin = body.path("params").path("quantization").path("rescore");
            assertThat(pin.isBoolean()).isTrue();
            assertThat(pin.booleanValue()).isEqualTo(rescore);
            // the rerank pin leaves the prefetch stage's own rescore + oversampling alone
            var stage = body.path("prefetch").get(0).path("params").path("quantization");
            assertThat(stage.path("rescore").booleanValue()).isTrue();
            assertThat(stage.path("oversampling").doubleValue()).isEqualTo(2.0);
        }
    }

    @Test
    void queryMultistage_emptyPrefetch_omitsField() {
        server.stubFor(post(urlEqualTo("/collections/pages/points/query"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"points\":[]}}")));

        client.queryMultistage("pages", List.of(), "original",
                new float[][]{{0.1f, 0.2f}}, 5, null);

        var captured = server.getAllServeEvents().get(0).getRequest();
        String body = new String(captured.getBody());
        assertThat(body).doesNotContain("\"prefetch\"");
        assertThat(body).doesNotContain("\"filter\"");
    }

    @Test
    void queryMultistage_invalidParams_throws() {
        assertThatThrownBy(() -> client.queryMultistage("pages", List.of(),
                null, new float[][]{{0.1f}}, 5, null))
                .isInstanceOf(org.hayden.ingest.IngestException.class)
                .hasMessageContaining("rerankUsing");
        assertThatThrownBy(() -> client.queryMultistage("pages", List.of(),
                "original", new float[0][], 5, null))
                .isInstanceOf(org.hayden.ingest.IngestException.class)
                .hasMessageContaining("rerankQuery");
    }

    @Test
    void multiVectorConfig_presets_haveExpectedShape() {
        QdrantClient.MultiVectorConfig pooled = QdrantClient.MultiVectorConfig.pooled(128);
        assertThat(pooled.size()).isEqualTo(128);
        assertThat(pooled.comparator()).isEqualTo("max_sim");
        assertThat(pooled.hnswEnabled()).isTrue();
        assertThat(pooled.binaryQuantize()).isFalse();

        QdrantClient.MultiVectorConfig orig = QdrantClient.MultiVectorConfig.originalRerankOnly(128);
        assertThat(orig.hnswEnabled()).isFalse();
        assertThat(orig.binaryQuantize()).isTrue();
    }

    @Test
    void retrieveMultivector_readsOneNamedVector_withPayloadKeys() {
        server.stubFor(post(urlPathEqualTo("/collections/kb_pages/points"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[{"id":"6f1c0c3e-0000-5000-8000-000000000001",
                          "payload":{"page_width":1275,"page_height":1649},
                          "vector":{"original":[[0.0,0.0],[0.5,-1.5],[2.0,3.0]]}}]}""")));

        QdrantClient.RetrievedPoint p = client.retrieveMultivector("kb_pages",
                "6f1c0c3e-0000-5000-8000-000000000001", "original", List.of("page_width", "page_height"));

        assertThat(p.vector()).hasDimensions(3, 2);
        assertThat(p.vector()[1]).containsExactly(0.5f, -1.5f);
        assertThat(p.payload()).containsEntry("page_width", 1275);
        server.verify(postRequestedFor(urlPathEqualTo("/collections/kb_pages/points"))
                .withRequestBody(equalToJson("""
                        {"ids":["6f1c0c3e-0000-5000-8000-000000000001"],
                         "with_vector":["original"],
                         "with_payload":{"include":["page_width","page_height"]}}""")));
    }

    @Test
    void retrieveMultivector_missingPointOrCollection_returnsNull() {
        server.stubFor(post(urlPathEqualTo("/collections/kb_pages/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":[]}")));
        server.stubFor(post(urlPathEqualTo("/collections/nope_pages/points"))
                .willReturn(aResponse().withStatus(404).withBody("{}")));

        assertThat(client.retrieveMultivector("kb_pages", "x", "original", List.of())).isNull();
        assertThat(client.retrieveMultivector("nope_pages", "x", "original", List.of())).isNull();
    }

    @Test
    void sendsApiKeyHeader_whenConfigured() throws Exception {
        QdrantClient withKey = newClient(("http://127.0.0.1:" + server.port()), "Cosine", "secret-key");
        server.stubFor(get(urlEqualTo("/collections"))
                .withHeader("api-key", equalTo("secret-key"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"collections\":[]}}")));

        withKey.listCollections();
    }

    // ---- split query (P5 5f) ------------------------------------------------

    @Test
    void secondInstanceCtor_sendsItsOwnKey() {
        QdrantClient second = new QdrantClient(("http://127.0.0.1:" + server.port()), "second-key", 5, 10,
                new ObjectMapper(), null, "rest");
        server.stubFor(get(urlEqualTo("/collections"))
                .withHeader("api-key", equalTo("second-key"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"collections\":[]}}")));

        second.listCollections();
    }

    @Test
    void queryBatchIds_parsesIdsPerSearch_andRejectsAShortResult() {
        server.stubFor(post(urlEqualTo("/collections/p/points/query/batch"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[{"points":[{"id":"a","score":1.0},{"id":7,"score":0.5}]},{"points":[]}]}""")));
        var specs = List.of(
                new QdrantClient.PrefetchSpec("pooled_rows", new float[][]{{1f}}, 4),
                new QdrantClient.PrefetchSpec("pooled_cols", new float[][]{{1f}}, 4));

        assertThat(client.queryBatchIds("p", specs, null, null))
                .containsExactly(List.of("a", "7"), List.of());

        server.stubFor(post(urlEqualTo("/collections/q/points/query/batch"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":[{\"points\":[]}]}")));
        assertThatThrownBy(() -> client.queryBatchIds("q", specs, null, null))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("1 results for 2 searches");
    }

    @Test
    void queryByIds_noIds_makesNoCall() {
        assertThat(client.queryByIds("pages", "original", new float[][]{{1f}}, List.of(), null, 5, false))
                .isEmpty();
        assertThat(server.getAllServeEvents()).isEmpty();
    }

    @Test
    void multiVectorConfig_binaryAndInt8_areExclusive() {
        assertThatThrownBy(() -> new QdrantClient.MultiVectorConfig(4, "Cosine", "max_sim",
                true, true, true, true, 16))
                .isInstanceOf(IllegalArgumentException.class);
    }

    static QdrantClient newClient(String baseUrl, String distance, String apiKey) throws Exception {
        QdrantClient c = new QdrantClient();
        setField(c, "baseUrl", baseUrl);
        setField(c, "apiKey", apiKey);
        setField(c, "distance", distance);
        setField(c, "connectTimeoutSeconds", 5L);
        setField(c, "requestTimeoutSeconds", 10L);
        setField(c, "objectMapper", new ObjectMapper());
        var init = QdrantClient.class.getDeclaredMethod("init");
        init.setAccessible(true);
        init.invoke(c);
        return c;
    }

    private static void setField(Object target, String name, Object value) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        f.set(target, value);
    }
}
