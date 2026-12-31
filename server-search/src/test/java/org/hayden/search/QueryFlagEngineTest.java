package org.hayden.search;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.qdrant.Embedder;
import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;
import org.hayden.search.api.SearchResponseBody;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Optional;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.containing;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.client.WireMock.urlPathEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class QueryFlagEngineTest {

    @TempDir
    Path tmp;

    private WireMockServer mock;
    private Fixture fx;
    private Embedder embedder;
    private ObjectMapper om;

    @BeforeEach
    void setUp() throws Exception {
        om = new ObjectMapper();
        mock = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        mock.start();
        fx = new Fixture(mock, tmp);

        embedder = new Embedder();
        set(embedder, "baseUrl", "http://127.0.0.1:" + mock.port() + "/v1");
        set(embedder, "apiKey", "");
        set(embedder, "model", "embeddinggemma-2");
        set(embedder, "batchSize", 64);
        set(embedder, "connectTimeoutSeconds", 5L);
        set(embedder, "requestTimeoutSeconds", 10L);
        set(embedder, "objectMapper", om);
        var init = Embedder.class.getDeclaredMethod("init");
        init.setAccessible(true);
        init.invoke(embedder);
    }

    @AfterEach
    void tearDown() {
        mock.stop();
    }

    private QueryFlagEngine newEngine(Path policyFile, Path auditLog, Path ipCsv) throws Exception {
        GeoRegionMapper geo = new GeoRegionMapper();
        if (ipCsv != null) {
            geo.loadIpCsv(ipCsv);
        }
        QueryFlagEngine eng = new QueryFlagEngine();
        set(eng, "embedder", embedder);
        set(eng, "objectMapper", om);
        set(eng, "geo", geo);
        set(eng, "policyFile", policyFile == null ? Optional.empty() : Optional.of(policyFile.toString()));
        set(eng, "pollSeconds", 0L);
        set(eng, "auditLogPath", auditLog == null ? Optional.empty() : Optional.of(auditLog.toString()));
        eng.start();
        set(fx.search, "queryFlagEngine", eng);
        return eng;
    }

    @Test
    void semanticFlag_blocksPublicBeforeQdrantAndColpali_butAllowsAndAuditsAuthenticatedWithGeo() throws Exception {
        fx.stubAll(11);
        // Specific embedding stubs registered AFTER fx.stubAll(11) so they take priority
        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .withRequestBody(containing("phased array dwell scheduler"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"index\":0,\"embedding\":[1.0,0.0,0.0]}]}")));
        // Flagged query embeds close to [1, 0, 0] (cos ~0.98)
        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .withRequestBody(containing("spy-1 radar beam scheduling"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"index\":0,\"embedding\":[0.98,0.19,0.0]}]}")));
        // Benign query embeds orthogonal [0, 1, 0] (cos = 0.0)
        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .withRequestBody(containing("axial compressor surge"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"index\":0,\"embedding\":[0.0,1.0,0.0]}]}")));

        Path policy = tmp.resolve("query-flag-policy.json");
        Files.writeString(policy, """
                {
                  "default_threshold": 0.72,
                  "audit_all_queries": true,
                  "categories": [
                    {
                      "name": "radar_scheduling",
                      "threshold": 0.72,
                      "block_public": true,
                      "exemplars": ["phased array dwell scheduler"],
                      "keywords": ["\\\\bDTIC_ADA178187\\\\b"]
                    }
                  ]
                }
                """);
        Path audit = tmp.resolve("audit.jsonl");
        Path ipCsv = tmp.resolve("ip.csv");
        Files.writeString(ipCsv, "198.51.100.0,198.51.100.255,DE,BE,Berlin\n");

        newEngine(policy, audit, ipCsv);

        // 1. Public flagged query -> 403 AUTH_REQUIRED, Qdrant & ColPali NEVER called!
        byte[] flaggedPub = ("{\"request_id\":\"" + Fixture.RID
                + "\",\"query\":\"spy-1 radar beam scheduling\",\"top_k\":5,\"client_ip\":\"198.51.100.42\"}").getBytes();
        assertThatThrownBy(() -> fx.search.search(flaggedPub))
                .isInstanceOf(ApiException.class)
                .extracting(e -> ((ApiException) e).code())
                .isEqualTo(ErrorCode.AUTH_REQUIRED);

        mock.verify(0, postRequestedFor(urlPathEqualTo("/collections/dtic_archive/points/search")));
        mock.verify(0, postRequestedFor(urlEqualTo("/embed_query")));

        // 2. Authenticated same query -> ALLOWED (200), still flagged & audited with CloudFront origin!
        byte[] flaggedAuth = ("{\"request_id\":\"" + Fixture.RID
                + "\",\"query\":\"spy-1 radar beam scheduling\",\"top_k\":5,\"access_tier\":\"authenticated\"}").getBytes();
        SearchResponseBody authResp = fx.search.search(flaggedAuth,
                new GeoRegionMapper.RawOrigin("US", "VA", "Reston", "203.0.113.5"));
        assertThat(authResp.hits()).isNotEmpty();

        // 3. Benign public query -> ALLOWED (200) and audited as flagged=false
        byte[] benignPub = ("{\"request_id\":\"" + Fixture.RID
                + "\",\"query\":\"axial compressor surge\",\"top_k\":5,\"mode\":\"text_only\",\"client_country\":\"JP\"}").getBytes();
        SearchResponseBody benignResp = fx.search.search(benignPub);
        assertThat(benignResp.hits()).isNotEmpty();

        List<String> lines = Files.readAllLines(audit);
        assertThat(lines).hasSize(3);

        JsonNode e0 = om.readTree(lines.get(0));
        assertThat(e0.get("flagged").asBoolean()).isTrue();
        assertThat(e0.get("blocked").asBoolean()).isTrue();
        assertThat(e0.get("action").asText()).isEqualTo("blocked_public");
        assertThat(e0.get("top_category").asText()).isEqualTo("radar_scheduling");
        assertThat(e0.get("country").asText()).isEqualTo("DE");
        assertThat(e0.get("city").asText()).isEqualTo("Berlin");
        assertThat(e0.get("geo_region").asText()).isEqualTo("Western Europe");

        JsonNode e1 = om.readTree(lines.get(1));
        assertThat(e1.get("flagged").asBoolean()).isTrue();
        assertThat(e1.get("blocked").asBoolean()).isFalse();
        assertThat(e1.get("action").asText()).isEqualTo("flagged_authenticated_allowed");
        assertThat(e1.get("country").asText()).isEqualTo("US");
        assertThat(e1.get("region").asText()).isEqualTo("VA");
        assertThat(e1.get("geo_region").asText()).isEqualTo("North America");

        JsonNode e2 = om.readTree(lines.get(2));
        assertThat(e2.get("flagged").asBoolean()).isFalse();
        assertThat(e2.get("blocked").asBoolean()).isFalse();
        assertThat(e2.get("country").asText()).isEqualTo("JP");
        assertThat(e2.get("geo_region").asText()).isEqualTo("East Asia");
    }

    @Test
    void initialLoadFailure_failsClosedForPublic_butAllowsAuthenticated() throws Exception {
        fx.stubAll(11);
        Path missing = tmp.resolve("missing-policy.json");
        Path audit = tmp.resolve("audit-fc.jsonl");
        newEngine(missing, audit, null);

        byte[] pub = ("{\"request_id\":\"" + Fixture.RID
                + "\",\"query\":\"rate limiting\",\"top_k\":5,\"mode\":\"text_only\"}").getBytes();
        assertThatThrownBy(() -> fx.search.search(pub))
                .isInstanceOf(ApiException.class)
                .extracting(e -> ((ApiException) e).code())
                .isEqualTo(ErrorCode.BACKEND_UNAVAILABLE);

        byte[] auth = ("{\"request_id\":\"" + Fixture.RID
                + "\",\"query\":\"rate limiting\",\"top_k\":5,\"mode\":\"text_only\",\"access_tier\":\"authenticated\"}").getBytes();
        assertThat(fx.search.search(auth).hits()).isNotEmpty();
    }

    private static void set(Object target, String name, Object value) throws Exception {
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
}
