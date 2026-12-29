package org.hayden;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.qdrant.Bm25SparseEncoder;
import org.hayden.backend.qdrant.ChunkPipeline;
import org.hayden.backend.qdrant.LexicalBackfillService;
import org.hayden.backend.qdrant.QdrantClient;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.lang.reflect.Field;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.equalTo;
import static com.github.tomakehurst.wiremock.client.WireMock.get;
import static com.github.tomakehurst.wiremock.client.WireMock.matchingJsonPath;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.put;
import static com.github.tomakehurst.wiremock.client.WireMock.putRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.client.WireMock.urlPathEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;

class LexicalBackfillServiceTest {

    private WireMockServer server;
    private LexicalBackfillService service;

    @BeforeEach
    void start() throws Exception {
        server = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        server.start();
        QdrantClient qdrant = new QdrantClient("http://127.0.0.1:" + server.port(), "",
                5, 30, new ObjectMapper(), null, "rest");
        Bm25SparseEncoder sparse = new Bm25SparseEncoder(true, "text_bm25", 1.5, 0.75, 90.0, 2);
        ChunkPipeline chunks = new ChunkPipeline();
        set(chunks, "qdrant", qdrant);
        set(chunks, "sparse", sparse);

        service = new LexicalBackfillService();
        set(service, "qdrant", qdrant);
        set(service, "chunks", chunks);
        set(service, "sparse", sparse);
        set(service, "pageSize", 2);
        set(service, "workers", 1);
        set(service, "upsertBatchSize", 2);
    }

    @AfterEach
    void stop() {
        server.stop();
    }

    @Test
    void runSync_scrollsTwoPages_encodesText_preservesEmptyTextDenseOnly_andVerifiesCounts() {
        server.stubFor(get(urlEqualTo("/collections/dtic"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"status":"green","points_count":3,"config":{"params":{
                          "vectors":{"size":2,"distance":"Cosine"}
                        }}}}""")));
        // Staging doesn't exist initially, then exists after PUT
        server.stubFor(get(urlEqualTo("/collections/dtic__lex"))
                .inScenario("staging").whenScenarioStateIs("Started")
                .willReturn(aResponse().withStatus(404).withBody("{}"))
                .willSetStateTo("Created"));
        server.stubFor(put(urlEqualTo("/collections/dtic__lex"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
        server.stubFor(get(urlEqualTo("/collections/dtic__lex"))
                .inScenario("staging").whenScenarioStateIs("Created")
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"status":"green","points_count":3,
                          "config":{"params":{
                            "vectors":{"size":2,"distance":"Cosine"},
                            "sparse_vectors":{"text_bm25":{"modifier":"idf"}}
                          }},
                          "payload_schema":{"doc_id":{},"filename":{},"page_start":{},"page_end":{},"chunk_index":{}}
                        }}""")));
        server.stubFor(post(urlEqualTo("/collections/dtic/points/count"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"count\":3}}")));
        server.stubFor(post(urlEqualTo("/collections/dtic__lex/points/count"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"count\":3}}")));

        // Page 1 (no offset)
        server.stubFor(post(urlEqualTo("/collections/dtic/points/scroll"))
                .inScenario("scroll").whenScenarioStateIs("Started")
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "points":[
                            {"id":"00000000-0000-5000-8000-000000000001","vector":[1.0,0.0],"payload":{"text":"supersonic missile","doc_id":"d1"}},
                            {"id":"00000000-0000-5000-8000-000000000002","vector":[0.0,1.0],"payload":{"text":"","doc_id":"d1"}}
                          ],
                          "next_page_offset":"00000000-0000-5000-8000-000000000003"
                        }}"""))
                .willSetStateTo("Page2"));
        // Page 2 (with offset)
        server.stubFor(post(urlEqualTo("/collections/dtic/points/scroll"))
                .inScenario("scroll").whenScenarioStateIs("Page2")
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "points":[
                            {"id":"00000000-0000-5000-8000-000000000003","vector":[0.5,0.5],"payload":{"text":"AN/APG-68","doc_id":"d2"}}
                          ],
                          "next_page_offset":null
                        }}""")));
        server.stubFor(put(urlPathEqualTo("/collections/dtic__lex/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"status\":\"completed\"}}")));

        LexicalBackfillService.BackfillStatus status = service.runSync("dtic");

        assertThat(status.phase()).isEqualTo("COMPLETED");
        assertThat(status.error()).isNull();
        assertThat(status.sourceCount()).isEqualTo(3L);
        assertThat(status.pointsRead()).isEqualTo(3L);
        assertThat(status.pointsWritten()).isEqualTo(3L);
        assertThat(status.stagingCount()).isEqualTo(3L);

        // First upsert batch: point 0 has map vector ("" + text_bm25), point 1 (empty text) has bare dense array
        server.verify(putRequestedFor(urlEqualTo("/collections/dtic__lex/points?wait=true"))
                .withRequestBody(matchingJsonPath("$.points[0].vector.text_bm25.indices[0]"))
                .withRequestBody(matchingJsonPath("$.points[1].vector[1]")));
        // Staging collection created with sparse_vectors.text_bm25
        server.verify(putRequestedFor(urlEqualTo("/collections/dtic__lex"))
                .withRequestBody(matchingJsonPath("$.sparse_vectors.text_bm25.modifier", equalTo("idf"))));
    }

    private static void set(Object target, String field, Object val) throws Exception {
        Field f = target.getClass().getDeclaredField(field);
        f.setAccessible(true);
        f.set(target, val);
    }
}
