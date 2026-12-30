package org.hayden.search;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.qdrant.QdrantClient;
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
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class AccessPolicyTest {

    @TempDir
    Path tmp;

    private WireMockServer mock;
    private Fixture fx;
    private QdrantClient qdrant;

    @BeforeEach
    void setUp() throws Exception {
        mock = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        mock.start();
        fx = new Fixture(mock, tmp);

        qdrant = new QdrantClient();
        set(qdrant, "baseUrl", "http://127.0.0.1:" + mock.port());
        set(qdrant, "apiKey", "");
        set(qdrant, "distance", "Cosine");
        set(qdrant, "connectTimeoutSeconds", 5L);
        set(qdrant, "requestTimeoutSeconds", 10L);
        set(qdrant, "objectMapper", new ObjectMapper());
        var init = QdrantClient.class.getDeclaredMethod("init");
        init.setAccessible(true);
        init.invoke(qdrant);
    }

    @AfterEach
    void tearDown() {
        mock.stop();
    }

    private AccessPolicy newPolicy(Path file) throws Exception {
        AccessPolicy p = new AccessPolicy();
        set(p, "qdrant", qdrant);
        set(p, "objectMapper", new ObjectMapper());
        set(p, "publicKbs", List.of(Fixture.KB));
        set(p, "policyFile", file == null ? Optional.empty() : Optional.of(file.toString()));
        set(p, "pollSeconds", 0L);
        p.start();
        set(fx.search, "accessPolicy", p);
        set(fx.page, "accessPolicy", p);
        set(fx.overlay, "accessPolicy", p);
        return p;
    }

    @Test
    void specificDocAndCategoryRules_gatePublicSearchPageAndOverlay_butAllowAuthenticated() throws Exception {
        Path policyFile = tmp.resolve("access-policy.json");
        Files.writeString(policyFile, """
                {
                  "default_tier": "public",
                  "tiers": {
                    "public": {
                      "exclude_doc_ids": ["%s"],
                      "exclude_sources": ["soviet-sam"],
                      "exclude_visibility": ["restricted", "private"]
                    },
                    "authenticated": {
                      "exclude_visibility": ["private"]
                    }
                  }
                }
                """.formatted(Fixture.DOC));

        // Facet resolves DOC2 as belonging to category "soviet-sam"
        mock.stubFor(post(urlEqualTo("/collections/dtic_archive/facet"))
                .withRequestBody(containing("\"soviet-sam\""))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"result\":{\"hits\":[{\"value\":\"" + Fixture.DOC2 + "\",\"count\":3}]}}")));
        mock.stubFor(post(urlEqualTo("/collections/dtic_archive_pages/facet"))
                .withRequestBody(containing("\"soviet-sam\""))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"result\":{\"hits\":[]}}")));
        mock.stubFor(post(urlEqualTo("/collections/dtic_archive/facet"))
                .withRequestBody(containing("\"visibility\""))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"result\":{\"hits\":[]}}")));
        mock.stubFor(post(urlEqualTo("/collections/dtic_archive_pages/facet"))
                .withRequestBody(containing("\"visibility\""))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"result\":{\"hits\":[]}}")));

        AccessPolicy policy = newPolicy(policyFile);
        fx.stubAll(11);
        fx.storePage(Fixture.DOC, 4, Fixture.PAGE_PX, Fixture.PAGE_PX);
        fx.storePage(Fixture.DOC2, 1, Fixture.PAGE_PX, Fixture.PAGE_PX);

        // 1. Public search: Qdrant receives must_not AND post-filter blocks both DOC and DOC2
        SearchResponseBody pub = fx.search.search(Fixture.searchBody(",\"top_k\":5"));
        assertThat(pub.hits()).isEmpty();
        mock.verify(postRequestedFor(urlEqualTo("/collections/dtic_archive/points/search"))
                .withRequestBody(containing("\"must_not\""))
                .withRequestBody(containing(Fixture.DOC))
                .withRequestBody(containing("\"soviet-sam\"")));

        // 2. Public /v1/page returns 404 for both explicit DOC and category-resolved DOC2
        assertThatThrownBy(() -> fx.page.page(Fixture.DOC, 4, 512, null, "public"))
                .isInstanceOf(ApiException.class)
                .extracting(e -> ((ApiException) e).code()).isEqualTo(ErrorCode.NOT_FOUND);
        assertThatThrownBy(() -> fx.page.page(Fixture.DOC2, 1, 512, null, null))
                .isInstanceOf(ApiException.class)
                .extracting(e -> ((ApiException) e).code()).isEqualTo(ErrorCode.NOT_FOUND);

        // 3. Authenticated search + /v1/page succeed for both DOC and DOC2
        SearchResponseBody auth = fx.search.search(Fixture.searchBody(",\"top_k\":5,\"access_tier\":\"authenticated\""));
        assertThat(auth.hits()).isNotEmpty();
        assertThat(fx.page.page(Fixture.DOC, 4, 512, null, "authenticated").bytes()).isNotEmpty();
        assertThat(fx.page.page(Fixture.DOC2, 1, 512, null, "authenticated").bytes()).isNotEmpty();

        // 4. Authenticated overlay works; public overlay on same request_id is rejected 404
        assertThat(policy.isDocBlocked(Fixture.KB, Fixture.DOC, "public")).isTrue();
        assertThat(policy.isDocBlocked(Fixture.KB, Fixture.DOC, "authenticated")).isFalse();
        assertThatThrownBy(() -> fx.overlay.overlay(Fixture.RID, Fixture.DOC, 4, "public"))
                .isInstanceOf(ApiException.class)
                .extracting(e -> ((ApiException) e).code()).isEqualTo(ErrorCode.NOT_FOUND);
    }

    @Test
    void initialLoadFailure_failsClosed_andInvalidAccessTierRejected() throws Exception {
        Path missing = tmp.resolve("does-not-exist.json");
        AccessPolicy policy = newPolicy(missing);

        assertThat(policy.isDocBlocked(Fixture.KB, Fixture.DOC, "public")).isTrue();
        assertThat(policy.isDocBlocked(Fixture.KB, Fixture.DOC, "authenticated")).isTrue();
        assertThatThrownBy(() -> fx.search.search(Fixture.searchBody(",\"top_k\":5")))
                .isInstanceOf(ApiException.class)
                .extracting(e -> ((ApiException) e).code()).isEqualTo(ErrorCode.BACKEND_UNAVAILABLE);

        // Invalid access_tier rejected at validation layer (400)
        assertThatThrownBy(() -> fx.search.search(Fixture.searchBody(",\"access_tier\":\"superadmin\"")))
                .isInstanceOf(ApiException.class)
                .extracting(e -> ((ApiException) e).code()).isEqualTo(ErrorCode.BAD_REQUEST);
    }

    @Test
    void hotReload_updatesBlockedSet_andMalformedReloadKeepsPreviousSnapshot() throws Exception {
        Path policyFile = tmp.resolve("hot-policy.json");
        Files.writeString(policyFile, """
                {"default_tier":"public","tiers":{"public":{"exclude_doc_ids":["%s"]}}}
                """.formatted(Fixture.DOC));

        AccessPolicy policy = newPolicy(policyFile);
        assertThat(policy.isDocBlocked(Fixture.KB, Fixture.DOC, "public")).isTrue();
        assertThat(policy.isDocBlocked(Fixture.KB, Fixture.DOC2, "public")).isFalse();

        // Malformed edit -> retains previous snapshot (still blocks DOC!)
        Thread.sleep(20);
        Files.writeString(policyFile, "{not valid json");
        policy.reload(false);
        assertThat(policy.isDocBlocked(Fixture.KB, Fixture.DOC, "public")).isTrue();

        // Valid edit switching block to DOC2 -> takes effect immediately on reload
        Thread.sleep(20);
        Files.writeString(policyFile, """
                {"default_tier":"public","tiers":{"public":{"exclude_doc_ids":["%s"]}}}
                """.formatted(Fixture.DOC2));
        policy.reload(false);
        assertThat(policy.isDocBlocked(Fixture.KB, Fixture.DOC, "public")).isFalse();
        assertThat(policy.isDocBlocked(Fixture.KB, Fixture.DOC2, "public")).isTrue();
    }

    private static void set(Object target, String name, Object value) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        f.set(target, value);
    }
}
