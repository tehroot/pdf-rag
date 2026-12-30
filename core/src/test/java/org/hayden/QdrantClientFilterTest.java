package org.hayden;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.SparseVector;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.lang.reflect.Field;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.containing;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;

class QdrantClientFilterTest {

    private WireMockServer qdrantMock;
    private QdrantClient client;

    @BeforeEach
    void setUp() throws Exception {
        qdrantMock = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        qdrantMock.start();
        client = new QdrantClient();
        setField(client, "baseUrl", "http://127.0.0.1:" + qdrantMock.port());
        setField(client, "apiKey", "ro-key");
        setField(client, "distance", "Cosine");
        setField(client, "connectTimeoutSeconds", 5L);
        setField(client, "requestTimeoutSeconds", 10L);
        setField(client, "objectMapper", new ObjectMapper());
        var init = QdrantClient.class.getDeclaredMethod("init");
        init.setAccessible(true);
        init.invoke(client);
    }

    @AfterEach
    void tearDown() {
        qdrantMock.stop();
    }

    @Test
    void toQdrantFilter_supportsMustAndMustNotWithScalarsAndCollections() {
        Map<String, Object> excl = new LinkedHashMap<>();
        excl.put("doc_id", List.of("d1", "d2"));
        excl.put("visibility", "private");
        excl.put("empty_list", List.of());

        Map<String, Object> filter = new LinkedHashMap<>();
        filter.put("source", List.of("dtic"));
        filter.put(QdrantClient.MUST_NOT_KEY, excl);

        Map<String, Object> qf = QdrantClient.toQdrantFilter(filter);

        assertThat(qf).containsKeys("must", "must_not");
        assertThat((List<?>) qf.get("must")).hasSize(1);
        assertThat((List<?>) qf.get("must_not")).hasSize(2);
    }

    @Test
    void queryHybrid_attachesMustNotToPrefetchesAndTopLevel() {
        qdrantMock.stubFor(post(urlEqualTo("/collections/dtic_archive/points/query"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"result\":{\"points\":[]}}")));

        Map<String, Object> filter = QdrantClient.mustNotFilter(Map.of(
                "source", List.of("soviet-sam"),
                "visibility", List.of("restricted")));

        client.queryHybrid("dtic_archive", new float[]{1f, 0f},
                new SparseVector(new int[]{42}, new float[]{1f}),
                "text_bm25", 25, 5, "rrf", filter);

        qdrantMock.verify(postRequestedFor(urlEqualTo("/collections/dtic_archive/points/query"))
                .withRequestBody(containing("\"must_not\""))
                .withRequestBody(containing("\"soviet-sam\""))
                .withRequestBody(containing("\"restricted\"")));
    }

    @Test
    void queryByIds_preservesMustNotAlongsideHasId() {
        qdrantMock.stubFor(post(urlEqualTo("/collections/dtic_archive_pages/points/query"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"result\":{\"points\":[]}}")));

        Map<String, Object> filter = QdrantClient.mustNotFilter(Map.of("doc_id", List.of("blocked-doc")));
        client.queryByIds("dtic_archive_pages", "original", new float[][]{{1f, 0f}},
                List.of("pt-1", "pt-2"), filter, 5, false);

        qdrantMock.verify(postRequestedFor(urlEqualTo("/collections/dtic_archive_pages/points/query"))
                .withRequestBody(containing("\"has_id\""))
                .withRequestBody(containing("\"must_not\""))
                .withRequestBody(containing("\"blocked-doc\"")));
    }

    @Test
    void facetValues_resolvesMatchingDocIds() {
        qdrantMock.stubFor(post(urlEqualTo("/collections/dtic_archive/facet"))
                .withRequestBody(containing("\"key\":\"doc_id\""))
                .withRequestBody(containing("\"soviet-sam\""))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"result\":{\"hits\":[{\"value\":\"doc-a\",\"count\":12},{\"value\":\"doc-b\",\"count\":4}]}}")));

        Set<String> ids = client.facetValues("dtic_archive", "doc_id",
                Map.of("source", List.of("soviet-sam")), 10000);

        assertThat(ids).containsExactly("doc-a", "doc-b");
    }

    @Test
    void filterFitsPooled_allowsMustNotOnPooledFieldsAndRejectsCategoryFields() {
        assertThat(org.hayden.backend.qdrant.ColPaliPipeline.filterFitsPooled(
                QdrantClient.mustNotFilter(Map.of("doc_id", List.of("d1"), "filename", List.of("a.pdf")))))
                .isTrue();
        assertThat(org.hayden.backend.qdrant.ColPaliPipeline.filterFitsPooled(
                QdrantClient.mustNotFilter(Map.of("doc_id", List.of("d1"), "source", List.of("soviet-sam")))))
                .isFalse();
        assertThat(org.hayden.backend.qdrant.ColPaliPipeline.filterFitsPooled(
                QdrantClient.mustNotFilter(Map.of("visibility", List.of("restricted")))))
                .isFalse();
    }

    private static void setField(Object target, String name, Object value) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        f.set(target, value);
    }
}
