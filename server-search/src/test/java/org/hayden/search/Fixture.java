package org.hayden.search;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import jakarta.enterprise.inject.Instance;
import org.hayden.backend.qdrant.ChunkPipeline;
import org.hayden.backend.qdrant.ColPaliClient;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.backend.qdrant.Embedder;
import org.hayden.backend.qdrant.FilesystemPageImageStore;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.fusion.ConfidenceCalculator;
import org.hayden.backend.qdrant.fusion.FusionEngine;
import org.hayden.backend.qdrant.fusion.ResultDeduper;
import org.hayden.backend.qdrant.fusion.RrfFusion;
import org.hayden.search.map.MapLookupHolder;

import javax.imageio.ImageIO;
import java.awt.Color;
import java.awt.Graphics2D;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.get;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.client.WireMock.urlPathEqualTo;

/**
 * server-search wired by hand (plain JUnit, no CDI; the repo's test style).
 * One WireMock server plays the text embedder, the ColPali sidecar and Qdrant.
 *
 * <p>Scenario: KB {@code dtic_archive} with a visual index. The text side
 * returns a chunk of DOC on pages 3–4 and a chunk of DOC2 on page 1; the visual
 * side returns DOC page 4. So the hit pages are (DOC, 4) and (DOC2, 1).
 */
final class Fixture {

    static final String KB = "dtic_archive";
    static final String DOC = "6f1c0c3e-1111-5222-8333-444455556666";
    static final String DOC2 = "0a0b0c0d-1111-5222-8333-444455556666";
    static final String RID = "0193f6a2-7b5c-7d3e-9f10-123456789abc";
    static final int DIM = 4;
    /** 256 × 256 px page → 8 × 8 squares. */
    static final int PAGE_PX = 256;

    final WireMockServer mock;
    final Path root;
    final PublicSearchService search = new PublicSearchService();
    final OverlayService overlay = new OverlayService();
    final PageService page = new PageService();
    final HealthService health = new HealthService();
    final SearchState state = new SearchState();
    final MapLookupHolder maps = new MapLookupHolder();
    final FilesystemPageImageStore store = new FilesystemPageImageStore();

    Fixture(WireMockServer mock, Path root) throws Exception {
        this(mock, root, ("http://127.0.0.1:" + mock.port()), "");
    }

    /** Qdrant at {@code qdrantUrl} with {@code qdrantKey}; the embedder and the sidecar stay on WireMock. */
    Fixture(WireMockServer mock, Path root, String qdrantUrl, String qdrantKey) throws Exception {
        this.mock = mock;
        this.root = root;
        String base = ("http://127.0.0.1:" + mock.port());

        Embedder embedder = new Embedder();
        set(embedder, "baseUrl", base + "/v1");
        set(embedder, "apiKey", "");
        set(embedder, "model", "bge-small-en-v1.5");
        set(embedder, "batchSize", 64);
        set(embedder, "connectTimeoutSeconds", 5L);
        set(embedder, "requestTimeoutSeconds", 10L);
        set(embedder, "objectMapper", new ObjectMapper());
        init(embedder);

        QdrantClient qdrant = new QdrantClient();
        set(qdrant, "baseUrl", qdrantUrl);
        set(qdrant, "apiKey", qdrantKey);
        set(qdrant, "distance", "Cosine");
        set(qdrant, "connectTimeoutSeconds", 5L);
        set(qdrant, "requestTimeoutSeconds", 10L);
        set(qdrant, "objectMapper", new ObjectMapper());
        init(qdrant);

        ColPaliClient sidecar = new ColPaliClient();
        set(sidecar, "baseUrl", base);
        set(sidecar, "connectTimeoutSeconds", 5L);
        set(sidecar, "requestTimeoutSeconds", 10L);
        set(sidecar, "batchSize", 16);
        set(sidecar, "objectMapper", new ObjectMapper());
        init(sidecar);

        set(store, "configuredImpl", "filesystem");
        set(store, "rootPath", root.resolve("page-images").toString());
        init(store);

        ChunkPipeline chunks = new ChunkPipeline();
        set(chunks, "embedder", embedder);
        set(chunks, "qdrant", qdrant);

        ColPaliPipeline pages = new ColPaliPipeline();
        set(pages, "sidecar", sidecar);
        set(pages, "qdrant", qdrant);
        set(pages, "imageStore", store);
        set(pages, "prefetchMultiplier", 10);

        ConfidenceCalculator confidence = new ConfidenceCalculator();
        set(confidence, "weightText", 0.4);
        set(confidence, "weightVisual", 0.4);
        set(confidence, "weightAgreement", 0.2);
        set(confidence, "thresholdHigh", 0.7);
        set(confidence, "thresholdMedium", 0.4);
        set(confidence, "textScoreFloor", 1.0);
        set(confidence, "visualScoreFloor", 50.0);
        ResultDeduper deduper = new ResultDeduper();
        set(deduper, "enabled", true);

        FusionEngine fusion = new FusionEngine();
        set(fusion, "chunks", chunks);
        set(fusion, "pages", pages);
        set(fusion, "confidence", confidence);
        set(fusion, "deduper", deduper);
        set(fusion, "strategies", new ListInstance<>(List.of(new RrfFusion())));
        set(fusion, "defaultMode", "auto");
        set(fusion, "defaultStrategyName", "rrf");
        set(fusion, "rrfK", 60);
        set(fusion, "weightedText", 0.5);
        set(fusion, "weightedVisual", 0.5);
        set(fusion, "textScoreFloor", 1.0);
        set(fusion, "visualScoreFloor", 50.0);
        set(fusion, "nTextMultiplier", 4);
        set(fusion, "nPagesMultiplier", 2);
        set(fusion, "dedupHeadroom", 2);

        set(state, "cacheTtlSeconds", 600L);
        set(state, "cacheMaxEntries", 100);
        set(state, "searchSlots", 2);
        set(state, "pageSlots", 2);
        init(state);

        set(maps, "root", root.resolve("map").toString());
        set(maps, "pollSeconds", 0);
        init(maps);

        ModelInfo models = new ModelInfo();
        set(models, "sidecar", sidecar);
        set(models, "chunks", chunks);
        set(models, "visualRevision", "bf790bd8780b098b86453444632a184bb770be1a");

        set(search, "fusion", fusion);
        set(search, "maps", maps);
        set(search, "models", models);
        set(search, "state", state);
        set(search, "pages", pages);
        set(search, "publicKbs", List.of(KB));
        set(search, "queryMaxChars", 300);
        set(search, "topKMax", 100);
        set(search, "topKDefault", 5);
        set(search, "colpaliMaxRows", 64);
        set(search, "bodyMaxBytes", 65536);
        set(search, "indexGeneration", "2026-12-15");
        init(search);

        set(overlay, "state", state);
        set(overlay, "qdrant", qdrant);
        set(overlay, "pages", pages);
        set(overlay, "augRows", 10);
        set(overlay, "inkMin", 0.02);
        set(overlay, "scaleMin", 0.30);
        set(overlay, "scaleMax", 0.90);

        set(page, "pages", pages);
        set(page, "state", state);
        set(page, "publicKbs", List.of(KB));
        init(page);

        set(health, "pages", pages);
        set(health, "qdrant", qdrant);
        set(health, "models", models);
        set(health, "maps", maps);
        set(health, "publicKbs", List.of(KB));
        set(health, "indexGeneration", "2026-12-15");
    }

    // ---- stubs ------------------------------------------------------------------

    /** The whole happy path: embedder, sidecar (query rows), Qdrant search, query and retrieve. */
    void stubAll(int queryRows) {
        mock.stubFor(get(urlEqualTo("/healthz"))
                .willReturn(aResponse().withStatus(200).withBody("{\"status\":\"ok\",\"ready\":true}")));
        mock.stubFor(get(urlEqualTo("/info")).willReturn(aResponse().withStatus(200).withBody("""
                {"model_name":"TomoroAI/tomoro-colqwen3-embed-4b","vector_dim":4,"max_batch_size":12,"device":"cpu"}""")));
        mock.stubFor(get(urlEqualTo("/collections/" + KB)).willReturn(aResponse().withStatus(200).withBody("""
                {"result":{"config":{"params":{"vectors":{"size":3,"distance":"Cosine"}}}}}""")));
        mock.stubFor(get(urlEqualTo("/collections/" + KB + "_pages")).willReturn(aResponse().withStatus(200)
                .withBody("{\"result\":{\"config\":{\"params\":{\"vectors\":{}}}}}")));
        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200).withBody("{\"data\":[{\"embedding\":[0.1,0.2,0.3]}]}")));
        mock.stubFor(post(urlEqualTo("/embed_query"))
                .willReturn(aResponse().withStatus(200).withBody("{\"vectors\":" + queryJson(queryRows) + "}")));
        mock.stubFor(post(urlPathEqualTo("/collections/" + KB + "/points/search"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[
                          {"id":"c1","score":0.9,"payload":{"doc_id":"%s","chunk_index":0,"page_start":3,"page_end":4,
                           "text":"rate limiting in the control loop","filename":"DTIC_ADA459530.pdf",
                           "source":"/host/tank/documents/archive-org-dtic/ingest/r/s20260918T101010-0042/DTIC_ADA459530.pdf",
                           "batch":"s20260918T101010-0042"}},
                          {"id":"c2","score":0.8,"payload":{"doc_id":"%s","chunk_index":5,"page_start":1,"page_end":1,
                           "text":"other text","filename":"notes.pdf","source":"/host/x/notes.pdf"}}
                        ]}""".formatted(DOC, DOC2))));
        mock.stubFor(post(urlPathEqualTo("/collections/" + KB + "_pages/points/query"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"points":[
                          {"id":"p1","score":40.0,"payload":{"doc_id":"%s","page_number":4,"text_quality":2,
                           "source":"/host/tank/x.pdf","page_image_key":"dtic_archive/%s/4.png"}}
                        ]}}""".formatted(DOC, DOC))));
        mock.stubFor(post(urlPathEqualTo("/collections/" + KB + "_pages/points"))
                .willReturn(aResponse().withStatus(200).withBody(retrieveJson(2))));
    }

    /** Query rows: row 0 is the one word token (matches square 9), the rest are augmentation rows. */
    static String queryJson(int rows) {
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < rows; i++) {
            if (i > 0) sb.append(',');
            sb.append(i == 0 ? "[0.7,0.0,0.0,0.0]" : "[0.0,0.0,0.0,0.9]");
        }
        return sb.append(']').toString();
    }

    /**
     * Stored {@code original} of (DOC, 4): {@code lead} zero rows + 4 prompt rows
     * + 64 squares + 7 prompt rows. Square 9 = e0 (matches the word row);
     * every other square = e3 (matches only the augmentation rows).
     */
    static String retrieveJson(int lead) {
        List<String> rows = new ArrayList<>();
        for (int i = 0; i < lead; i++) rows.add("[0,0,0,0]");
        for (int i = 0; i < 4; i++) rows.add("[0,0.2,0,0]");
        for (int j = 0; j < 64; j++) rows.add(j == 9 ? "[1,0,0,0]" : "[0,0,0,1]");
        for (int i = 0; i < 7; i++) rows.add("[0,0,0.2,0]");
        return String.format(Locale.ROOT, """
                {"result":[{"id":"%s","payload":{"page_width":%d,"page_height":%d},
                  "vector":{"original":[%s]}}]}""",
                org.hayden.backend.qdrant.UuidV5.forPage(DOC, 4), PAGE_PX, PAGE_PX, String.join(",", rows));
    }

    /** Store a page PNG: ink everywhere except the right half (blank). */
    void storePage(String doc, int pageNo, int w, int h) throws IOException {
        BufferedImage img = new BufferedImage(w, h, BufferedImage.TYPE_INT_RGB);
        Graphics2D g = img.createGraphics();
        g.setColor(Color.DARK_GRAY);
        g.fillRect(0, 0, w, h);
        g.setColor(Color.WHITE);
        g.fillRect(w / 2, 0, w - w / 2, h);
        g.dispose();
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        ImageIO.write(img, "png", bos);
        store.store(KB, doc, pageNo, bos.toByteArray());
    }

    static byte[] searchBody(String extra) {
        return ("{\"request_id\":\"" + RID + "\",\"query\":\"rate limiting\"" + extra + "}").getBytes();
    }

    // ---- reflection helpers ----------------------------------------------------

    static void set(Object target, String name, Object value) throws Exception {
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

    static void init(Object o) throws Exception {
        Method m = o.getClass().getDeclaredMethod("init");
        m.setAccessible(true);
        m.invoke(o);
    }

    /** Minimal CDI Instance over a list (iteration only). */
    static final class ListInstance<T> implements Instance<T> {
        private final List<T> backing;

        ListInstance(List<T> backing) {
            this.backing = backing;
        }

        @Override public java.util.Iterator<T> iterator() { return backing.iterator(); }
        @Override public Instance<T> select(java.lang.annotation.Annotation... a) { throw new UnsupportedOperationException(); }
        @Override public <U extends T> Instance<U> select(Class<U> c, java.lang.annotation.Annotation... a) { throw new UnsupportedOperationException(); }
        @Override public <U extends T> Instance<U> select(jakarta.enterprise.util.TypeLiteral<U> t, java.lang.annotation.Annotation... a) { throw new UnsupportedOperationException(); }
        @Override public boolean isUnsatisfied() { return backing.isEmpty(); }
        @Override public boolean isAmbiguous() { return false; }
        @Override public void destroy(T instance) { }
        @Override public Instance.Handle<T> getHandle() { throw new UnsupportedOperationException(); }
        @Override public Iterable<? extends Instance.Handle<T>> handles() { return java.util.Collections.emptyList(); }
        @Override public T get() { return backing.isEmpty() ? null : backing.get(0); }
    }
}
