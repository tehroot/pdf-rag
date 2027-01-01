package org.hayden;

import org.apache.pdfbox.cos.COSName;
import org.apache.pdfbox.cos.COSStream;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.pdmodel.PDPageContentStream;
import org.apache.pdfbox.pdmodel.common.PDRectangle;
import org.apache.pdfbox.pdmodel.font.PDType1Font;
import org.apache.pdfbox.pdmodel.font.Standard14Fonts;
import org.apache.pdfbox.pdmodel.graphics.image.JPEGFactory;
import org.apache.pdfbox.pdmodel.graphics.image.LosslessFactory;
import org.apache.pdfbox.pdmodel.graphics.image.PDImageXObject;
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
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import javax.imageio.ImageIO;
import java.awt.Color;
import java.awt.Graphics2D;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.lang.reflect.Field;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * Acceptance tests for {@link PageRasterizer} parallel page rendering
 * ({@code docs/improvements/parallel-page-render.md}).
 */
class ParallelPageRasterizerTest {

    @TempDir
    Path tmp;

    @Test
    void sameOutput_pngBytesAndInkFractionIdenticalFor1And8Threads() throws Exception {
        FetchedFile pdf = mixedContentPdf(12);
        PageRasterizer seq = rasterizer(100, "RGB", 0, 8, 8192);
        PageRasterizer par4 = rasterizer(100, "RGB", 4, 4, 8192);
        PageRasterizer par8 = rasterizer(100, "RGB", 8, 8, 8192);
        try {
            assertThat(ImageIO.getUseCache()).isFalse();

            List<PageRasterizer.RenderedPage> expected = seq.renderAll(pdf);
            List<PageRasterizer.RenderedPage> got4 = par4.renderAll(pdf);
            List<PageRasterizer.RenderedPage> got8 = par8.renderAll(pdf);

            assertThat(got4).hasSize(expected.size());
            assertThat(got8).hasSize(expected.size());
            for (int i = 0; i < expected.size(); i++) {
                var e = expected.get(i);
                var p4 = got4.get(i);
                var p8 = got8.get(i);
                assertThat(p4.pageNumber()).isEqualTo(e.pageNumber());
                assertThat(p8.pageNumber()).isEqualTo(e.pageNumber());
                assertThat(p4.width()).isEqualTo(e.width());
                assertThat(p4.height()).isEqualTo(e.height());
                assertThat(p8.width()).isEqualTo(e.width());
                assertThat(p8.height()).isEqualTo(e.height());
                assertThat(p4.inkFraction()).isEqualTo(e.inkFraction());
                assertThat(p8.inkFraction()).isEqualTo(e.inkFraction());
                assertThat(p4.pngBytes()).containsExactly(e.pngBytes());
                assertThat(p8.pngBytes()).containsExactly(e.pngBytes());
            }
            assertThat(par8.activeRenderTasks()).isZero();
            assertThat(par8.inUseBudgetBytes()).isZero();
        } finally {
            par4.shutdown();
            par8.shutdown();
        }
    }

    @Test
    void over24Pages_orderCountAndPerJobHandleCapHoldInColPaliPipeline() throws Exception {
        PageRasterizer par = rasterizer(72, "GRAY", 8, 4, 8192);
        try {
            FetchedFile pdf = mixedContentPdf(30);

            // Verify OpenPdf caps handles at renderPerJob=4 and closes them cleanly
            try (PageRasterizer.OpenPdf open = par.open(pdf)) {
                List<PageRasterizer.RenderedPage> w1 = open.render(1, 12);
                assertThat(w1).extracting(PageRasterizer.RenderedPage::pageNumber)
                        .containsExactly(1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12);
                assertThat(open.openDocumentCount()).isBetween(1, 4);
                List<PageRasterizer.RenderedPage> w2 = open.render(13, 30);
                assertThat(w2).hasSize(18);
                assertThat(w2.get(0).pageNumber()).isEqualTo(13);
                assertThat(w2.get(17).pageNumber()).isEqualTo(30);
                assertThat(open.openDocumentCount()).isBetween(1, 4);
            }

            // Full ColPaliPipeline pass with pageWindow=12 over 30 pages
            TextLayerProbe probe = new TextLayerProbe();
            set(probe, "thresholdLow", 50);
            set(probe, "thresholdFull", 500);
            FilesystemPageImageStore store = new FilesystemPageImageStore();
            set(store, "configuredImpl", "filesystem");
            set(store, "rootPath", tmp.toString());
            var init = FilesystemPageImageStore.class.getDeclaredMethod("init");
            init.setAccessible(true);
            init.invoke(store);

            TreeMap<Integer, String> upserted = new TreeMap<>();
            ColPaliPipeline pipeline = new ColPaliPipeline();
            set(pipeline, "rasterizer", par);
            set(pipeline, "textLayerProbe", probe);
            set(pipeline, "imageStore", store);
            set(pipeline, "multivectorUpsertBatchSize", 8);
            set(pipeline, "pageWindow", 12);
            set(pipeline, "sidecar", new ColPaliClient() {
                @Override public List<PageEmbedding> embedPages(List<PageInput> inputs) {
                    float[][] v = {{1f, 0f}};
                    return inputs.stream().map(p -> new PageEmbedding(p.pageId(), v, v, v)).toList();
                }
                @Override public SidecarInfo getInfo() {
                    SidecarInfo i = new SidecarInfo();
                    i.model_name = "fake";
                    return i;
                }
            });
            set(pipeline, "qdrant", new QdrantClient() {
                @Override public CollectionInfo getCollection(String name) { return null; }
                @Override public void ensureMultivectorCollection(String n, Map<String, MultiVectorConfig> v) { }
                @Override public void ensurePayloadIndexes(String c, Map<String, String> f) { }
                @Override public void upsertMultivectorPoints(String c, List<MultiVectorPoint> pts) {
                    for (MultiVectorPoint p : pts) {
                        upserted.put((Integer) p.payload().get("page_number"), p.id());
                    }
                }
                @Override public long countByDocId(String c, String docId) { return upserted.size(); }
            });

            var res = pipeline.ingestPages(
                    new IngestRequest(SourceType.PATH, "/tmp/30p.pdf", null, "dtic", null, 0L, "qdrant", null),
                    pdf, "doc-30");
            assertThat(res.pageCount()).isEqualTo(30);
            assertThat(upserted.keySet()).hasSize(30);
            assertThat(upserted.firstKey()).isEqualTo(1);
            assertThat(upserted.lastKey()).isEqualTo(30);
            assertThat(par.activeRenderTasks()).isZero();
            assertThat(par.inUseBudgetBytes()).isZero();
        } finally {
            par.shutdown();
        }
    }

    @Test
    void tightMemoryBudget_oversizedPageRunsSoloWithoutDeadlock() throws Exception {
        // 1 MiB budget is smaller than a single 150-DPI LETTER page (~7 MiB)
        PageRasterizer tight = rasterizer(150, "RGB", 4, 4, 1);
        try {
            FetchedFile pdf = mixedContentPdf(6);
            List<PageRasterizer.RenderedPage> pages = tight.renderAll(pdf);
            assertThat(pages).hasSize(6);
            assertThat(pages).extracting(PageRasterizer.RenderedPage::pageNumber)
                    .containsExactly(1, 2, 3, 4, 5, 6);
            assertThat(tight.activeRenderTasks()).isZero();
            assertThat(tight.inUseBudgetBytes()).isZero();
        } finally {
            tight.shutdown();
        }
    }

    @Test
    void failingPageMidWindow_cleansUpThreadsBudgetAndDocuments() throws Exception {
        FetchedFile badPdf = pdfWithCorruptPage(8, 4);
        PageRasterizer par = rasterizer(72, "RGB", 4, 4, 8192);
        try {
            try (PageRasterizer.OpenPdf open = par.open(badPdf)) {
                assertThatThrownBy(() -> open.render(1, 8))
                        .isInstanceOf(RuntimeException.class);
                assertThat(par.activeRenderTasks()).isZero();
                assertThat(par.inUseBudgetBytes()).isZero();
            }
            assertThat(par.activeRenderTasks()).isZero();
            assertThat(par.inUseBudgetBytes()).isZero();
        } finally {
            par.shutdown();
        }
    }

    @Test
    void concurrentJobsShareSinglePoolCleanly() throws Exception {
        PageRasterizer shared = rasterizer(72, "RGB", 8, 4, 512);
        ExecutorService callers = Executors.newFixedThreadPool(6);
        try {
            FetchedFile pdf = mixedContentPdf(8);
            List<Callable<List<PageRasterizer.RenderedPage>>> tasks = new ArrayList<>();
            for (int j = 0; j < 6; j++) {
                tasks.add(() -> shared.renderAll(pdf));
            }
            List<Future<List<PageRasterizer.RenderedPage>>> futs = callers.invokeAll(tasks);
            for (Future<List<PageRasterizer.RenderedPage>> f : futs) {
                List<PageRasterizer.RenderedPage> pages = f.get();
                assertThat(pages).extracting(PageRasterizer.RenderedPage::pageNumber)
                        .containsExactly(1, 2, 3, 4, 5, 6, 7, 8);
            }
            assertThat(shared.activeRenderTasks()).isZero();
            assertThat(shared.inUseBudgetBytes()).isZero();
        } finally {
            callers.shutdownNow();
            shared.shutdown();
        }
    }

    private static PageRasterizer rasterizer(int dpi, String imageType, int threads, int perJob, int budgetMb)
            throws Exception {
        PageRasterizer r = new PageRasterizer();
        set(r, "dpi", dpi);
        set(r, "imageType", imageType);
        set(r, "renderThreads", threads);
        set(r, "renderPerJob", perJob);
        set(r, "renderBudgetMb", budgetMb);
        return r;
    }

    /** Multi-page PDF mixing text pages, JPEG images, lossless grayscale images, and a blank page. */
    private static FetchedFile mixedContentPdf(int numPages) throws IOException {
        try (PDDocument doc = new PDDocument(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            PDType1Font font = new PDType1Font(Standard14Fonts.FontName.HELVETICA);
            BufferedImage rgbImg = new BufferedImage(120, 90, BufferedImage.TYPE_INT_RGB);
            Graphics2D g1 = rgbImg.createGraphics();
            g1.setColor(Color.WHITE);
            g1.fillRect(0, 0, 120, 90);
            g1.setColor(Color.BLUE);
            g1.fillOval(10, 10, 100, 70);
            g1.dispose();
            PDImageXObject jpeg = JPEGFactory.createFromImage(doc, rgbImg, 0.85f);

            BufferedImage grayImg = new BufferedImage(100, 80, BufferedImage.TYPE_BYTE_GRAY);
            Graphics2D g2 = grayImg.createGraphics();
            g2.setColor(Color.WHITE);
            g2.fillRect(0, 0, 100, 80);
            g2.setColor(Color.BLACK);
            g2.drawLine(0, 0, 99, 79);
            g2.drawLine(99, 0, 0, 79);
            g2.dispose();
            PDImageXObject lossless = LosslessFactory.createFromImage(doc, grayImg);

            for (int i = 1; i <= numPages; i++) {
                PDPage page = new PDPage(PDRectangle.LETTER);
                doc.addPage(page);
                if (i % 4 == 0) {
                    continue; // blank page
                }
                try (PDPageContentStream cs = new PDPageContentStream(doc, page)) {
                    cs.beginText();
                    cs.setFont(font, 12);
                    cs.newLineAtOffset(50, 720);
                    cs.showText("Technical test page " + i + " — supersonic Mach 2.5 flow");
                    cs.endText();
                    if (i % 3 == 1) {
                        cs.drawImage(jpeg, 60, 500, 180, 135);
                    } else if (i % 3 == 2) {
                        cs.drawImage(lossless, 60, 500, 160, 120);
                    }
                }
            }
            doc.save(out);
            return new FetchedFile("mixed-" + numPages + "p.pdf", "application/pdf", out.toByteArray());
        }
    }

    /** Builds a PDF whose {@code corruptPage} (1-based) carries an invalid Flate stream so PDFBox fails rendering it. */
    private static FetchedFile pdfWithCorruptPage(int numPages, int corruptPage) throws IOException {
        try (PDDocument doc = new PDDocument(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            PDType1Font font = new PDType1Font(Standard14Fonts.FontName.HELVETICA);
            for (int i = 1; i <= numPages; i++) {
                PDPage page = new PDPage(PDRectangle.LETTER);
                doc.addPage(page);
                if (i == corruptPage) {
                    page.setMediaBox(new PDRectangle(0, 0, 1_000_000f, 1_000_000f));
                } else {
                    try (PDPageContentStream cs = new PDPageContentStream(doc, page)) {
                        cs.beginText();
                        cs.setFont(font, 12);
                        cs.newLineAtOffset(50, 700);
                        cs.showText("Valid page " + i);
                        cs.endText();
                    }
                }
            }
            doc.save(out);
            return new FetchedFile("corrupt.pdf", "application/pdf", out.toByteArray());
        }
    }

    private static void set(Object target, String field, Object value) throws Exception {
        Field f = target.getClass().getDeclaredField(field);
        f.setAccessible(true);
        f.set(target, value);
    }
}
