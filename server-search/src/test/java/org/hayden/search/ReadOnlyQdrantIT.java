package org.hayden.search;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.UuidV5;
import org.hayden.ingest.IngestException;
import org.hayden.search.api.Hit;
import org.hayden.search.api.OverlayBody;
import org.hayden.search.api.SearchResponseBody;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.lang.reflect.Method;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/**
 * Gate "no Qdrant write with a read-only key" (corpus map §6, P2) against a REAL
 * Qdrant, never production: a throwaway local container started with
 * {@code QDRANT__SERVICE__API_KEY} (admin) and {@code QDRANT__SERVICE__READ_ONLY_API_KEY}.
 *
 * <p>Runs only when {@code P2_RO_QDRANT_URL}, {@code P2_RO_ADMIN_KEY} and
 * {@code P2_RO_READ_KEY} are set (an "IT" class: surefire does not pick it by
 * default). The admin key seeds two tiny collections; every service call then
 * uses the read-only key. The embedder and the sidecar stay on WireMock.
 */
class ReadOnlyQdrantIT {

    @TempDir
    Path tmp;

    String url = System.getenv("P2_RO_QDRANT_URL");
    String adminKey = System.getenv("P2_RO_ADMIN_KEY");
    String readKey = System.getenv("P2_RO_READ_KEY");

    WireMockServer mock;
    QdrantClient admin;
    QdrantClient reader;

    @BeforeEach
    void start() throws Exception {
        assumeTrue(url != null && adminKey != null && readKey != null, "local read-only Qdrant not configured");
        mock = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        mock.start();
        admin = client(adminKey);
        reader = client(readKey);
        seed();
    }

    @AfterEach
    void stop() {
        if (mock != null) mock.stop();
        if (admin != null) {
            admin.deleteCollection(Fixture.KB);
            admin.deleteCollection(Fixture.KB + "_pages");
        }
    }

    QdrantClient client(String key) throws Exception {
        QdrantClient c = new QdrantClient();
        Fixture.set(c, "baseUrl", url);
        Fixture.set(c, "apiKey", key);
        Fixture.set(c, "distance", "Cosine");
        Fixture.set(c, "connectTimeoutSeconds", 5L);
        Fixture.set(c, "requestTimeoutSeconds", 30L);
        Fixture.set(c, "upsertTransport", "rest");
        Fixture.set(c, "objectMapper", new ObjectMapper());
        Method init = QdrantClient.class.getDeclaredMethod("init");
        init.setAccessible(true);
        init.invoke(c);
        return c;
    }

    /** The same data as the WireMock {@link Fixture}: chunks of DOC (pages 3–4) and DOC2 (page 1), page (DOC, 4). */
    void seed() {
        admin.deleteCollection(Fixture.KB);
        admin.deleteCollection(Fixture.KB + "_pages");
        admin.createCollection(Fixture.KB, 3);
        admin.upsertPoints(Fixture.KB, List.of(
                new QdrantClient.Point(UuidV5.forChunk(Fixture.DOC, 0), new float[]{0.1f, 0.2f, 0.3f}, Map.of(
                        "doc_id", Fixture.DOC, "chunk_index", 0, "page_start", 3, "page_end", 4,
                        "text", "rate limiting in the control loop", "filename", "DTIC_ADA459530.pdf",
                        "source", "/host/tank/documents/archive-org-dtic/x/DTIC_ADA459530.pdf")),
                new QdrantClient.Point(UuidV5.forChunk(Fixture.DOC2, 5), new float[]{0.3f, 0.2f, 0.1f}, Map.of(
                        "doc_id", Fixture.DOC2, "chunk_index", 5, "page_start", 1, "page_end", 1,
                        "text", "other text", "filename", "notes.pdf", "source", "/host/x/notes.pdf"))));

        Map<String, QdrantClient.MultiVectorConfig> named = new LinkedHashMap<>();
        named.put("original", QdrantClient.MultiVectorConfig.originalRerankOnly(Fixture.DIM));
        named.put("pooled_rows", QdrantClient.MultiVectorConfig.pooled(Fixture.DIM));
        named.put("pooled_cols", QdrantClient.MultiVectorConfig.pooled(Fixture.DIM));
        admin.createMultivectorCollection(Fixture.KB + "_pages", named);

        // original: 2 zero rows + 4 prompt rows + 8 × 8 squares + 7 prompt rows (plan §4.4 layout).
        List<float[]> rows = new ArrayList<>();
        for (int i = 0; i < 2; i++) rows.add(new float[]{0, 0, 0, 0});
        for (int i = 0; i < 4; i++) rows.add(new float[]{0, 0.2f, 0, 0});
        for (int j = 0; j < 64; j++) rows.add(j == 9 ? new float[]{1, 0, 0, 0} : new float[]{0, 0, 0, 1});
        for (int i = 0; i < 7; i++) rows.add(new float[]{0, 0, 0.2f, 0});
        Map<String, float[][]> vectors = new LinkedHashMap<>();
        vectors.put("original", rows.toArray(new float[0][]));
        vectors.put("pooled_rows", new float[][]{{1, 0, 0, 0}, {0, 0, 0, 1}});
        vectors.put("pooled_cols", new float[][]{{1, 0, 0, 0}, {0, 0, 0, 1}});
        admin.upsertMultivectorPoints(Fixture.KB + "_pages", List.of(new QdrantClient.MultiVectorPoint(
                UuidV5.forPage(Fixture.DOC, 4), vectors, Map.of(
                        "doc_id", Fixture.DOC, "page_number", 4, "text_quality", 2,
                        "page_width", Fixture.PAGE_PX, "page_height", Fixture.PAGE_PX,
                        "filename", "DTIC_ADA459530.pdf"))));
    }

    @Test
    void readOnlyKey_refusesWrites() {
        assertThatThrownBy(() -> reader.upsertPoints(Fixture.KB, List.of(new QdrantClient.Point(
                UuidV5.forChunk(Fixture.DOC, 9), new float[]{1, 0, 0}, Map.of()))))
                .isInstanceOf(IngestException.class).hasMessageContaining("403");
        assertThatThrownBy(() -> reader.deleteByDocId(Fixture.KB, Fixture.DOC))
                .isInstanceOf(IngestException.class).hasMessageContaining("403");
        assertThatThrownBy(() -> reader.createCollection("p2_ro_should_not_exist", 3))
                .isInstanceOf(IngestException.class).hasMessageContaining("403");
        assertThat(admin.getCollection("p2_ro_should_not_exist")).isNull();
    }

    @Test
    void searchOverlayAndHealth_workWithTheReadOnlyKey() throws Exception {
        Fixture fx = new Fixture(mock, tmp, url, readKey);
        fx.stubAll(11);                       // embedder + sidecar on WireMock (its Qdrant stubs are unused)
        fx.storePage(Fixture.DOC, 4, Fixture.PAGE_PX, Fixture.PAGE_PX);
        long before = admin.getCollection(Fixture.KB).points_count;

        SearchResponseBody r = fx.search.search(Fixture.searchBody(""));

        assertThat(r.mode()).isEqualTo("fusion");
        Hit doc = r.hits().stream().filter(h -> h.docId().equals(Fixture.DOC)).findFirst().orElseThrow();
        assertThat(doc.page()).isEqualTo(4);
        assertThat(doc.pageImage()).isNotNull();

        OverlayBody o = fx.overlay.overlay(Fixture.RID, Fixture.DOC, 4);
        byte[] v = Base64.getDecoder().decode(o.values());
        assertThat(o.h()).isEqualTo(8);
        assertThat(Byte.toUnsignedInt(v[9])).isEqualTo(170);   // the real stored rows keep the layout

        assertThat(fx.health.health().ready()).isTrue();
        assertThat(admin.getCollection(Fixture.KB).points_count).isEqualTo(before);
        // No request went to WireMock's Qdrant paths: the real Qdrant served them.
        assertThat(mock.getAllServeEvents()).noneMatch(e -> e.getRequest().getUrl().startsWith("/collections"));
    }
}
