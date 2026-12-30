package org.hayden;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.qdrant.Embedder;
import org.hayden.ingest.IngestException;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.lang.reflect.Field;
import java.util.List;
import java.util.Optional;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.equalTo;
import static com.github.tomakehurst.wiremock.client.WireMock.matchingJsonPath;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class EmbedderTest {

    private WireMockServer server;
    private Embedder embedder;

    @BeforeEach
    void start() throws Exception {
        server = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        server.start();
        embedder = newEmbedder(("http://127.0.0.1:" + server.port()) + "/v1", "bge-large", 3, "test-key");
    }

    @AfterEach
    void stop() {
        server.stop();
    }

    @Test
    void embed_singleBatch_returnsVectorsInOrder() {
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .withHeader("Authorization", equalTo("Bearer test-key"))
                .withRequestBody(matchingJsonPath("$.model", equalTo("bge-large")))
                .willReturn(aResponse().withStatus(200)
                        .withHeader("Content-Type", "application/json")
                        .withBody("""
                                {"data":[
                                  {"embedding":[1.0, 2.0, 3.0]},
                                  {"embedding":[4.0, 5.0, 6.0]}
                                ]}""")));

        List<float[]> out = embedder.embed(List.of("alpha", "beta"));

        assertThat(out).hasSize(2);
        assertThat(out.get(0)).containsExactly(1.0f, 2.0f, 3.0f);
        assertThat(out.get(1)).containsExactly(4.0f, 5.0f, 6.0f);
    }

    @Test
    void embed_splitsBatches_byBatchSize() {
        // batchSize=3; 6 inputs → exactly 2 batches of 3, both matching the same stub.
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[0.1]},{\"embedding\":[0.2]},{\"embedding\":[0.3]}]}")));

        List<float[]> out = embedder.embed(List.of("a", "b", "c", "d", "e", "f"));

        assertThat(out).hasSize(6);
        server.verify(2, postRequestedFor(urlEqualTo("/v1/embeddings")));
    }

    @Test
    void stripUnpairedSurrogates_replacesLoneOnes_keepsPairs() {
        String pair = "a\uD83D\uDE00b";                       // valid pair (😀)
        assertThat(Embedder.stripUnpairedSurrogates(pair)).isSameAs(pair);
        assertThat(Embedder.stripUnpairedSurrogates("x\uD800y")).isEqualTo("x\uFFFDy");
        assertThat(Embedder.stripUnpairedSurrogates("x\uDC00")).isEqualTo("x\uFFFD");
        assertThat(Embedder.stripUnpairedSurrogates("\uD800\uD83D\uDE00")).isEqualTo("\uFFFD\uD83D\uDE00");
        assertThat(Embedder.stripUnpairedSurrogates("plain")).isSameAs("plain");
    }

    @Test
    void embed_loneSurrogate_isCleanedBeforeSerialization() {
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .withRequestBody(matchingJsonPath("$.input[0]", equalTo("x\uFFFDy")))
                .willReturn(aResponse().withStatus(200)
                        .withHeader("Content-Type", "application/json")
                        .withBody("{\"data\":[{\"embedding\":[1.0]}]}")));

        List<float[]> out = embedder.embed(List.of("x\uD800y"));

        assertThat(out).hasSize(1);
    }

    @Test
    void embed_emptyList_returnsEmpty_withoutCallingHttp() {
        List<float[]> out = embedder.embed(List.of());
        assertThat(out).isEmpty();
        server.verify(0, postRequestedFor(urlEqualTo("/v1/embeddings")));
    }

    @Test
    void omitsAuthorizationHeader_whenApiKeyBlank() throws Exception {
        Embedder anon = newEmbedder(("http://127.0.0.1:" + server.port()) + "/v1", "m", 4, "");

        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[0.9]}]}")));

        anon.embed(List.of("hello"));

        var captured = server.getAllServeEvents().get(0).getRequest();
        assertThat(captured.getHeader("Authorization")).isNull();
    }

    @Test
    void non2xx_throwsIngestException() {
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(503).withBody("backend overloaded")));

        assertThatThrownBy(() -> embedder.embed(List.of("a")))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("503");
    }

    @Test
    void mismatchedResultSize_throws() {
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[1.0]}]}")));

        assertThatThrownBy(() -> embedder.embed(List.of("a", "b")))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("vectors for");
    }

    @Test
    void embed_isolatesAndTruncatesOverlargeInput_restOfBatchUnaffected() {
        // Any request whose body carries the 700+ char run of X's is "too
        // large" (llama-server's token-cap rejection); everything else embeds.
        String tooLong = "X".repeat(1000);
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .withRequestBody(com.github.tomakehurst.wiremock.client.WireMock.matching(".*X{700,}.*"))
                .atPriority(1)
                .willReturn(aResponse().withStatus(500).withBody(
                        "{\"error\":{\"code\":500,\"message\":\"input (612 tokens) is too large to process. increase the physical batch size\"}}")));
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .atPriority(5)
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[0.5]}]}")));

        List<float[]> out = embedder.embed(List.of("short-a", tooLong, "short-b"));

        // Batch rejected once, then per-input: short-a ok, X1000 → X750 (still
        // too large) → X562 ok, short-b ok. 6 requests, 3 vectors, order kept.
        assertThat(out).hasSize(3);
        assertThat(out.get(1)).containsExactly(0.5f);
        server.verify(6, postRequestedFor(urlEqualTo("/v1/embeddings")));
    }

    @Test
    void embed_overflowThatNeverFits_throwsAtFloor() {
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(500).withBody(
                        "{\"error\":{\"message\":\"input (9999 tokens) is too large to process\"}}")));

        assertThatThrownBy(() -> embedder.embed(List.of("Y".repeat(120))))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("still rejected as too large");
    }

    @Test
    void embed_nonOverflowServerError_throwsWithoutRetrying() {
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(500)
                        .withBody("{\"error\":{\"message\":\"model failed to load\"}}")));

        assertThatThrownBy(() -> embedder.embed(List.of("alpha")))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("HTTP 500");
        server.verify(1, postRequestedFor(urlEqualTo("/v1/embeddings")));
    }

    @Test
    void embedQueryAndDocuments_prependConfiguredPrefixes() throws Exception {
        setField(embedder, "queryPrefix", Optional.of("task: search result | query: "));
        setField(embedder, "documentPrefix", Optional.of("title: none | text: "));

        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .withRequestBody(matchingJsonPath("$.input[0]", equalTo("task: search result | query: S-200 radar")))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[1.0, 0.0]}]}")));
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .withRequestBody(matchingJsonPath("$.input[0]", equalTo("title: none | text: chunk one")))
                .withRequestBody(matchingJsonPath("$.input[1]", equalTo("title: none | text: chunk two")))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[0.5, 0.5]},{\"embedding\":[0.2, 0.8]}]}")));

        float[] qv = embedder.embedQuery("S-200 radar");
        List<float[]> dvs = embedder.embedDocuments(List.of("chunk one", "chunk two"));

        assertThat(qv).containsExactly(1.0f, 0.0f);
        assertThat(dvs).hasSize(2);
    }

    @Test
    void matryoshkaDim_truncatesAndL2Normalizes() throws Exception {
        setField(embedder, "matryoshkaDim", 2);
        server.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[3.0, 4.0, 99.0, -50.0]}]}")));

        float[] v = embedder.embedQuery("hello");

        assertThat(v).hasSize(2);
        assertThat(v[0]).isCloseTo(0.6f, org.assertj.core.data.Offset.offset(1e-5f));
        assertThat(v[1]).isCloseTo(0.8f, org.assertj.core.data.Offset.offset(1e-5f));
    }

    private static Embedder newEmbedder(String baseUrl, String model, int batchSize, String apiKey)
            throws Exception {
        Embedder e = new Embedder();
        setField(e, "baseUrl", baseUrl);
        setField(e, "apiKey", apiKey);
        setField(e, "model", model);
        setField(e, "batchSize", batchSize);
        setField(e, "connectTimeoutSeconds", 5L);
        setField(e, "requestTimeoutSeconds", 10L);
        setField(e, "objectMapper", new ObjectMapper());
        var init = Embedder.class.getDeclaredMethod("init");
        init.setAccessible(true);
        init.invoke(e);
        return e;
    }

    private static void setField(Object target, String name, Object value) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        f.set(target, value);
    }
}
