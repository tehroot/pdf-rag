package org.hayden.search;

import com.github.tomakehurst.wiremock.WireMockServer;
import com.github.tomakehurst.wiremock.stubbing.ServeEvent;
import org.hayden.backend.qdrant.UuidV5;
import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;
import org.hayden.search.api.HealthBody;
import org.hayden.search.api.Hit;
import org.hayden.search.api.OverlayBody;
import org.hayden.search.api.SearchResponseBody;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import javax.imageio.ImageIO;
import java.io.ByteArrayInputStream;
import java.nio.file.Path;
import java.util.Base64;
import java.util.List;
import java.util.UUID;
import java.util.regex.Pattern;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.client.WireMock.urlPathEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** The search, overlay, page and health services end to end against WireMock. */
class ServiceTest {

    @TempDir
    Path tmp;

    WireMockServer mock;
    Fixture fx;

    @BeforeEach
    void start() throws Exception {
        mock = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        mock.start();
        fx = new Fixture(mock, tmp);
    }

    @AfterEach
    void stop() {
        // The no-write rule holds for every test in this class (gate: "no Qdrant write").
        assertReadOnly(mock);
        mock.stop();
    }

    /** Every request is a read: GETs, query embeds, and the Qdrant read calls. Never PUT/DELETE/PATCH. */
    static void assertReadOnly(WireMockServer mock) {
        Pattern allowedPost = Pattern.compile(
                "^/v1/embeddings$|^/embed_query$|^/collections/[^/]+/points/(search|query|query/batch)$|^/collections/[^/]+/points$");
        for (ServeEvent e : mock.getAllServeEvents()) {
            String method = e.getRequest().getMethod().getName();
            String url = e.getRequest().getUrl().replaceAll("\\?.*$", "");
            if (method.equals("GET")) continue;
            assertThat(method).as("request %s %s", method, url).isEqualTo("POST");
            assertThat(allowedPost.matcher(url).matches()).as("POST %s is a read call", url).isTrue();
            if (url.matches("^/collections/[^/]+/points$")) {
                // POST /points is "retrieve" only with an ids list and no points/vectors body.
                assertThat(e.getRequest().getBodyAsString()).contains("\"ids\"").doesNotContain("\"points\"");
            }
        }
    }

    static void assertCode(Runnable r, ErrorCode code) {
        assertThatThrownBy(r::run).isInstanceOf(ApiException.class)
                .extracting(e -> ((ApiException) e).code()).isEqualTo(code);
    }

    @Test
    void search_returnsPublicHits_withL1Page_internalEmbedding_andNoMapWhenNoneLoaded() {
        fx.stubAll(11);

        SearchResponseBody r = fx.search.search(Fixture.searchBody(",\"top_k\":5"));

        assertThat(r.requestId()).isEqualTo(Fixture.RID);
        assertThat(r.generation()).isEqualTo("2026-12-15");
        assertThat(r.mapGeneration()).isNull();
        assertThat(r.mode()).isEqualTo("fusion");
        assertThat(r.models().visual().name()).isEqualTo("TomoroAI/tomoro-colqwen3-embed-4b");
        assertThat(r.models().text().name()).isEqualTo("bge-small-en-v1.5");
        Hit first = r.hits().stream().filter(h -> h.docId().equals(Fixture.DOC)).findFirst().orElseThrow();
        assertThat(first.page()).isEqualTo(4);                      // matched page, not page_start 3
        assertThat(first.pageImage()).isEqualTo(new Hit.PageRef(Fixture.DOC, 4));
        assertThat(first.accession()).isEqualTo("ADA459530");
        assertThat(first.map()).isNull();
        assertThat(r.internal().embedding().visual().rows()).isEqualTo(11);
        assertThat(r.internal().embedding().visual().dim()).isEqualTo(4);
        assertThat(r.internal().embedding().visual().decode()[0][0]).isEqualTo(0.7f, org.assertj.core.data.Offset.offset(1e-3f));
        assertThat(r.internal().embedding().text().rows()).isEqualTo(1);
        assertThat(r.timings().totalMs()).isGreaterThanOrEqualTo(0);
        assertThat(r.visualDepth()).isPositive();                  // pages ranked by the visual side
    }

    @Test
    void search_withLoadedMap_returnsMapAndMapGeneration() throws Exception {
        LookupFixtureWriter.writeGeneration(tmp.resolve("map"), "g1", List.of(
                new LookupFixtureWriter.Entry(UUID.fromString(UuidV5.forPage(Fixture.DOC, 4)), 0.25, 0.75, 7)), true);
        MapLookupTest.refresh(fx.maps);
        fx.stubAll(11);

        SearchResponseBody r = fx.search.search(Fixture.searchBody(""));

        assertThat(r.mapGeneration()).isEqualTo("g1");
        Hit doc = r.hits().stream().filter(h -> h.docId().equals(Fixture.DOC)).findFirst().orElseThrow();
        assertThat(doc.map()).isNotNull();
        assertThat(doc.map().topic()).isEqualTo(7);
        Hit doc2 = r.hits().stream().filter(h -> h.docId().equals(Fixture.DOC2)).findFirst().orElseThrow();
        assertThat(doc2.map()).as("not on map").isNull();
        // Visual KB: a text hit with no page match still gets its page image (page_start).
        assertThat(doc2.pageImage()).isEqualTo(new Hit.PageRef(Fixture.DOC2, 1));
    }

    @Test
    void overlay_forAHitPage_scoresWordTokens_withInkMask() throws Exception {
        fx.stubAll(11);
        fx.storePage(Fixture.DOC, 4, Fixture.PAGE_PX, Fixture.PAGE_PX);
        fx.search.search(Fixture.searchBody(""));

        OverlayBody o = fx.overlay.overlay(Fixture.RID, Fixture.DOC, 4);

        assertThat(o.h()).isEqualTo(8);
        assertThat(o.w()).isEqualTo(8);
        byte[] v = Base64.getDecoder().decode(o.values());
        assertThat(v).hasSize(64);
        // Square 9 matches the word row: (0.7 − 0.3) / 0.6 · 254 + 1 = 170.
        assertThat(Byte.toUnsignedInt(v[9])).isEqualTo(170);
        // Every other square matches only the augmentation rows (left out) → 0.
        for (int j = 0; j < 64; j++) if (j != 9) assertThat(Byte.toUnsignedInt(v[j])).as("square %d", j).isZero();
        assertThat(o.scale().min()).isEqualTo(0.30);
        assertThat(o.wordsOnly()).isTrue();
        assertThat(o.inkMask()).isTrue();
        mock.verify(1, postRequestedFor(urlPathEqualTo("/collections/dtic_archive_pages/points")));
    }

    @Test
    void overlay_scope_changeA() throws Exception {
        fx.stubAll(11);
        fx.storePage(Fixture.DOC, 3, Fixture.PAGE_PX, Fixture.PAGE_PX);
        fx.search.search(Fixture.searchBody(""));

        // Valid request_id, page NOT the page of a hit (page 3 is page_start, the hit page is 4) → not_found.
        assertCode(() -> fx.overlay.overlay(Fixture.RID, Fixture.DOC, 3), ErrorCode.NOT_FOUND);
        // A document that is in no hit → the same not_found.
        assertCode(() -> fx.overlay.overlay(Fixture.RID, "11111111-2222-5333-8444-555555555555", 1),
                ErrorCode.NOT_FOUND);
        // Unknown (or expired) request_id → query_expired.
        assertCode(() -> fx.overlay.overlay("0193f6a2-7b5c-7d3e-9f10-000000000000", Fixture.DOC, 4),
                ErrorCode.QUERY_EXPIRED);
        // Malformed ids → not_found, no lookup.
        assertCode(() -> fx.overlay.overlay("x", Fixture.DOC, 4), ErrorCode.NOT_FOUND);
        // None of these read Qdrant.
        mock.verify(0, postRequestedFor(urlPathEqualTo("/collections/dtic_archive_pages/points")));
    }

    @Test
    void overlay_afterTextOnlySearch_isNotFound() {
        fx.stubAll(11);
        fx.search.search(Fixture.searchBody(",\"mode\":\"text_only\""));
        assertCode(() -> fx.overlay.overlay(Fixture.RID, Fixture.DOC2, 1), ErrorCode.NOT_FOUND);
        mock.verify(0, postRequestedFor(urlEqualTo("/embed_query")));
    }

    @Test
    void overlay_layoutMismatch_isInternal() throws Exception {
        fx.stubAll(11);
        // The stored page says 9 × 8 squares (288 px high) but the rows hold 8 × 8.
        mock.stubFor(post(urlPathEqualTo("/collections/dtic_archive_pages/points"))
                .willReturn(aResponse().withStatus(200).withBody(
                        Fixture.retrieveJson(0).replace("\"page_height\":256", "\"page_height\":288"))));
        fx.storePage(Fixture.DOC, 4, Fixture.PAGE_PX, 288);
        fx.search.search(Fixture.searchBody(""));
        assertCode(() -> fx.overlay.overlay(Fixture.RID, Fixture.DOC, 4), ErrorCode.INTERNAL);
    }

    @Test
    void search_tooManyColPaliRows_is400_beforeAnyQdrantSearch() {
        fx.stubAll(65);
        assertCode(() -> fx.search.search(Fixture.searchBody("")), ErrorCode.QUERY_TOO_MANY_ROWS);
        mock.verify(0, postRequestedFor(urlPathEqualTo("/collections/dtic_archive/points/search")));
        mock.verify(0, postRequestedFor(urlPathEqualTo("/collections/dtic_archive_pages/points/query")));
        // The slot is released after the refusal.
        assertThat(fx.state.searchSlots().availablePermits()).isEqualTo(2);
    }

    @Test
    void search_sidecarDown_fallsBack_withFixedWarningCode() {
        fx.stubAll(11);
        mock.stubFor(post(urlEqualTo("/embed_query")).willReturn(aResponse().withStatus(500)
                .withBody("Traceback at /srv/pdf-rag/sidecar/x.py")));

        SearchResponseBody r = fx.search.search(Fixture.searchBody(""));

        assertThat(r.mode()).isEqualTo("text_only_fallback");
        assertThat(r.visualDepth()).isZero();
        assertThat(r.warnings()).containsExactly("visual_unavailable");
        assertThat(r.internal().embedding().visual()).isNull();
        assertThat(r.timings().embedVisualMs()).isNull();
    }

    @Test
    void search_splitPrefetchDown_fallsBack_withFixedWarningCode_andHealthSaysFallback() throws Exception {
        fx.stubAll(11);
        // The pooled instance (here the same WireMock) fails; the main instance answers.
        mock.stubFor(post(urlEqualTo("/collections/dtic_archive_pages_pooled/points/query/batch"))
                .willReturn(aResponse().withStatus(500).withBody("pooled down")));
        var pagesField = HealthService.class.getDeclaredField("pages");
        pagesField.setAccessible(true);
        var pages = (org.hayden.backend.qdrant.ColPaliPipeline) pagesField.get(fx.health);
        var split = org.hayden.backend.qdrant.ColPaliPipeline.class.getDeclaredField("splitQuery");
        split.setAccessible(true);
        split.set(pages, true);
        var pooledField = org.hayden.backend.qdrant.ColPaliPipeline.class.getDeclaredField("pooled");
        pooledField.setAccessible(true);
        pooledField.set(pages, new org.hayden.backend.qdrant.PooledQdrant(
                new org.hayden.backend.qdrant.QdrantClient(("http://127.0.0.1:" + mock.port()), "", 5, 10,
                        new com.fasterxml.jackson.databind.ObjectMapper(), null, "rest"),
                java.time.Duration.ofSeconds(2)));
        assertThat(fx.health.health().splitQuery()).isEqualTo("on");

        SearchResponseBody r = fx.search.search(Fixture.searchBody(""));

        assertThat(r.mode()).isEqualTo("fusion");
        assertThat(r.warnings()).containsExactly("visual_split_fallback");
        assertThat(r.hits()).isNotEmpty();
        assertThat(fx.health.health().splitQuery()).isEqualTo("fallback");
    }

    @Test
    void search_qdrantDown_isBackendUnavailable() {
        fx.stubAll(11);
        mock.stubFor(post(urlPathEqualTo("/collections/dtic_archive/points/search"))
                .willReturn(aResponse().withStatus(500).withBody("boom")));
        assertCode(() -> fx.search.search(Fixture.searchBody(",\"mode\":\"text_only\"")),
                ErrorCode.BACKEND_UNAVAILABLE);
    }

    @Test
    void search_busy_deadline_andBodyCap() {
        fx.stubAll(11);
        fx.state.searchSlots().acquireUninterruptibly(2);
        try {
            assertCode(() -> fx.search.search(Fixture.searchBody("")), ErrorCode.BUSY);
        } finally {
            fx.state.searchSlots().release(2);
        }
        assertCode(() -> fx.search.search(Fixture.searchBody(",\"deadline_ms\":1000")), ErrorCode.DEADLINE_EXPIRED);
        assertCode(() -> fx.search.search(new byte[65537]), ErrorCode.BODY_TOO_LARGE);
        assertCode(() -> fx.search.search(Fixture.searchBody(",\"filter\":{\"doc_id\":\"x\"}")), ErrorCode.BAD_REQUEST);
        mock.verify(0, postRequestedFor(urlEqualTo("/v1/embeddings")));
    }

    @Test
    void page_scalesDown_setsEtag_andUnknownPageIsNotFound() throws Exception {
        fx.stubAll(11);
        fx.storePage(Fixture.DOC, 4, 2000, 1000);

        PageService.PageResult r = fx.page.page(Fixture.DOC, 4, 512);

        var img = ImageIO.read(new ByteArrayInputStream(r.bytes()));
        assertThat(img.getWidth()).isEqualTo(512);
        assertThat(img.getHeight()).isEqualTo(256);
        assertThat(r.etag()).isEqualTo(PageService.etag(r.bytes())).matches("^\"[0-9a-f]{64}\"$");
        assertCode(() -> fx.page.page(Fixture.DOC, 5, 512), ErrorCode.NOT_FOUND);
        assertCode(() -> fx.page.page("../../etc/passwd", 1, 512), ErrorCode.NOT_FOUND);
        assertCode(() -> fx.page.page(Fixture.DOC, 4, 300), ErrorCode.BAD_REQUEST);
        // A narrow stored page is sent as stored (no up-scale).
        fx.storePage(Fixture.DOC, 6, 200, 100);
        assertThat(ImageIO.read(new ByteArrayInputStream(fx.page.page(Fixture.DOC, 6, 1024).bytes())).getWidth())
                .isEqualTo(200);
    }

    @Test
    void page_waitsForAFreeSlot_andServesIt() throws Exception {
        fx.stubAll(11);
        fx.storePage(Fixture.DOC, 4, 400, 300);
        Fixture.set(fx.page, "slotWaitMs", 2_000L);
        fx.state.pageSlots().acquireUninterruptibly(2);           // both page slots busy
        var releaser = java.util.concurrent.Executors.newSingleThreadScheduledExecutor();
        try {
            releaser.schedule(() -> fx.state.pageSlots().release(), 300, java.util.concurrent.TimeUnit.MILLISECONDS);
            long t0 = System.nanoTime();
            PageService.PageResult r = fx.page.page(Fixture.DOC, 4, 256);
            long waitedMs = (System.nanoTime() - t0) / 1_000_000;
            assertThat(r.bytes()).isNotEmpty();
            assertThat(waitedMs).isBetween(250L, 1_900L);         // it waited for the slot, then served
        } finally {
            releaser.shutdownNow();
            fx.state.pageSlots().release();                      // the second held slot
        }
        assertThat(fx.state.pageSlots().availablePermits()).isEqualTo(2);
    }

    @Test
    void page_noSlotWithinTheWait_isBusy_andTheDeadlineShortensTheWait() throws Exception {
        fx.stubAll(11);
        fx.storePage(Fixture.DOC, 4, 400, 300);
        fx.state.pageSlots().acquireUninterruptibly(2);
        try {
            Fixture.set(fx.page, "slotWaitMs", 300L);
            long t0 = System.nanoTime();
            assertCode(() -> fx.page.page(Fixture.DOC, 4, 256), ErrorCode.BUSY);
            assertThat((System.nanoTime() - t0) / 1_000_000).isBetween(250L, 1_500L);

            // a deadline 150 ms away cuts a 5 s slot wait to about 150 ms
            Fixture.set(fx.page, "slotWaitMs", 5_000L);
            long t1 = System.nanoTime();
            assertCode(() -> fx.page.page(Fixture.DOC, 4, 256, System.currentTimeMillis() + 150), ErrorCode.BUSY);
            assertThat((System.nanoTime() - t1) / 1_000_000).isLessThan(1_000L);

            // a passed deadline does not wait at all
            assertCode(() -> fx.page.page(Fixture.DOC, 4, 256, System.currentTimeMillis() - 1), ErrorCode.DEADLINE_EXPIRED);
        } finally {
            fx.state.pageSlots().release(2);
        }
    }

    @Test
    void health_readyWhenSidecarAndCollectionAnswer() {
        fx.stubAll(11);
        HealthBody h = fx.health.health();
        assertThat(h.ready()).isTrue();
        assertThat(h.generation()).isEqualTo("2026-12-15");
        assertThat(h.mapGeneration()).isNull();

        mock.stubFor(com.github.tomakehurst.wiremock.client.WireMock.get(urlEqualTo("/healthz"))
                .willReturn(aResponse().withStatus(503)));
        assertThat(fx.health.health().ready()).isFalse();
    }
}
