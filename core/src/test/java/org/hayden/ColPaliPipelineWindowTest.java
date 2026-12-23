package org.hayden;

import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.pdmodel.common.PDRectangle;
import org.hayden.backend.qdrant.ColPaliClient;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.backend.qdrant.FilesystemPageImageStore;
import org.hayden.backend.qdrant.PageRasterizer;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.TextLayerProbe;
import org.hayden.ingest.FetchedFile;
import org.hayden.ingest.IngestException;
import org.hayden.ingest.IngestRequest;
import org.hayden.ingest.IngestRequest.SourceType;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** The page window of the visual ingest: groups, order, the count check and the cleanup. */
class ColPaliPipelineWindowTest {

    @TempDir
    Path tmp;

    /** What happened, in order: "embed 1-3", "upsert 1-3", "count", "delete". */
    private final List<String> events = new ArrayList<>();
    /** The fake collection: page number to point id. */
    private final TreeMap<Integer, String> points = new TreeMap<>();
    private int failEmbedAtPage = -1;
    private int losePage = -1;
    private ColPaliPipeline pipeline;

    @BeforeEach
    void setUp() throws Exception {
        PageRasterizer rasterizer = new PageRasterizer();
        set(rasterizer, "dpi", 36);
        set(rasterizer, "imageType", "GRAY");
        TextLayerProbe probe = new TextLayerProbe();
        set(probe, "thresholdLow", 50);
        set(probe, "thresholdFull", 500);
        FilesystemPageImageStore store = new FilesystemPageImageStore();
        set(store, "configuredImpl", "filesystem");
        set(store, "rootPath", tmp.toString());
        var init = FilesystemPageImageStore.class.getDeclaredMethod("init");
        init.setAccessible(true);
        init.invoke(store);

        pipeline = new ColPaliPipeline();
        set(pipeline, "rasterizer", rasterizer);
        set(pipeline, "textLayerProbe", probe);
        set(pipeline, "sidecar", new FakeSidecar());
        set(pipeline, "qdrant", new FakeQdrant());
        set(pipeline, "imageStore", store);
        set(pipeline, "multivectorUpsertBatchSize", 100);
        set(pipeline, "pageWindow", 3);
    }

    @Test
    void eachWindowIsStoredBeforeTheNextOneIsEmbedded() throws Exception {
        var result = pipeline.ingestPages(req(), pdf(7), "d-1");

        assertThat(events).containsExactly("embed 1-3", "upsert 1-3", "embed 4-6", "upsert 4-6",
                "embed 7-7", "upsert 7-7", "count");
        assertThat(result.pageCount()).isEqualTo(7);
        assertThat(result.vectorDim()).isEqualTo(2);
        assertThat(points.keySet()).containsExactly(1, 2, 3, 4, 5, 6, 7);
        assertThat(points.values()).doesNotHaveDuplicates();
        assertThat(images()).isEqualTo(7);
    }

    @Test
    void exactMultipleOfTheWindow_hasNoEmptyLastWindow() throws Exception {
        pipeline.ingestPages(req(), pdf(6), "d-1");

        assertThat(events).containsExactly("embed 1-3", "upsert 1-3", "embed 4-6", "upsert 4-6", "count");
    }

    @Test
    void shortDocument_doesNotWaitForMorePages() throws Exception {
        pipeline.ingestPages(req(), pdf(2), "d-1");

        assertThat(events).containsExactly("embed 1-2", "upsert 1-2", "count");
    }

    @Test
    void windowZero_isTheWholeDocument() throws Exception {
        set(pipeline, "pageWindow", 0);

        pipeline.ingestPages(req(), pdf(7), "d-1");

        assertThat(events).containsExactly("embed 1-7", "upsert 1-7", "count");
    }

    @Test
    void theWindowDoesNotChangeThePoints() throws Exception {
        pipeline.ingestPages(req(), pdf(7), "d-1");
        var windowed = new TreeMap<>(points);
        points.clear();
        set(pipeline, "pageWindow", 0);
        pipeline.ingestPages(req(), pdf(7), "d-1");

        assertThat(points).isEqualTo(windowed);
    }

    @Test
    void failureInALaterWindow_removesThePartialDocument_andKeepsTheCause() throws Exception {
        failEmbedAtPage = 5;

        assertThatThrownBy(() -> pipeline.ingestPages(req(), pdf(7), "d-1"))
                .isInstanceOf(IngestException.class).hasMessageContaining("gpu down");

        assertThat(events).containsExactly("embed 1-3", "upsert 1-3", "delete");
        assertThat(points).isEmpty();
        assertThat(images()).isZero();
    }

    @Test
    void lostPage_failsTheJob() throws Exception {
        losePage = 4;

        assertThatThrownBy(() -> pipeline.ingestPages(req(), pdf(7), "d-1"))
                .isInstanceOf(IngestException.class).hasMessageContaining("has 6 pages")
                .hasMessageContaining("expected 7");
        assertThat(points).isEmpty();
    }

    @Test
    void render_rangeOutsideTheDocument_throws() throws Exception {
        PageRasterizer r = new PageRasterizer();
        set(r, "dpi", 36);
        set(r, "imageType", "GRAY");
        try (var open = r.open(pdf(3))) {
            assertThat(open.render(2, 3)).extracting(PageRasterizer.RenderedPage::pageNumber).containsExactly(2, 3);
            assertThatThrownBy(() -> open.render(3, 4)).isInstanceOf(IngestException.class);
            assertThatThrownBy(() -> open.render(0, 1)).isInstanceOf(IngestException.class);
        }
    }

    private long images() throws IOException {
        try (var walk = Files.walk(tmp)) {
            return walk.filter(p -> p.toString().endsWith(".png")).count();
        }
    }

    private class FakeSidecar extends ColPaliClient {
        @Override
        public List<PageEmbedding> embedPages(List<PageInput> pages) {
            List<Integer> n = pages.stream()
                    .map(p -> Integer.parseInt(p.pageId().substring(p.pageId().lastIndexOf(':') + 1))).toList();
            if (n.contains(failEmbedAtPage)) {
                throw new IngestException("gpu down");
            }
            events.add("embed " + n.get(0) + "-" + n.get(n.size() - 1));
            float[][] v = {{0.1f, 0.2f}};
            return pages.stream().map(p -> new PageEmbedding(p.pageId(), v, v, v)).toList();
        }

        @Override
        public SidecarInfo getInfo() {
            SidecarInfo i = new SidecarInfo();
            i.model_name = "fake";
            return i;
        }
    }

    private class FakeQdrant extends QdrantClient {
        @Override
        public CollectionInfo getCollection(String name) {
            return null;
        }

        @Override
        public void ensureMultivectorCollection(String name, Map<String, MultiVectorConfig> vectors) {
        }

        @Override
        public void ensurePayloadIndexes(String collection, Map<String, String> fields) {
        }

        @Override
        public void upsertMultivectorPoints(String collection, List<MultiVectorPoint> batch) {
            List<Integer> n = batch.stream().map(p -> (Integer) p.payload().get("page_number")).toList();
            events.add("upsert " + n.get(0) + "-" + n.get(n.size() - 1));
            for (int i = 0; i < n.size(); i++) {
                if (n.get(i) != losePage) {
                    points.put(n.get(i), batch.get(i).id());
                }
            }
        }

        @Override
        public long countByDocId(String collection, String docId) {
            events.add("count");
            return points.size();
        }

        @Override
        public boolean deleteByDocId(String collection, String docId) {
            events.add("delete");
            points.clear();
            return true;
        }
    }

    private static IngestRequest req() {
        return new IngestRequest(SourceType.PATH, "/tmp/test.pdf", null, "docs", null, 0L, "qdrant", null);
    }

    private static FetchedFile pdf(int pages) throws IOException {
        try (PDDocument doc = new PDDocument()) {
            for (int i = 0; i < pages; i++) {
                doc.addPage(new PDPage(PDRectangle.LETTER));
            }
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            doc.save(out);
            return new FetchedFile("test.pdf", "application/pdf", out.toByteArray());
        }
    }

    private static void set(Object target, String name, Object value) throws Exception {
        Class<?> c = target.getClass();
        Field f = c.getDeclaredField(name);
        f.setAccessible(true);
        f.set(target, value);
    }
}
