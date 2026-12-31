package org.hayden;

import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.pdmodel.PDPageContentStream;
import org.apache.pdfbox.pdmodel.common.PDRectangle;
import org.apache.pdfbox.pdmodel.font.PDType1Font;
import org.apache.pdfbox.pdmodel.font.Standard14Fonts;
import org.hayden.backend.qdrant.ChunkPipeline;
import org.hayden.backend.qdrant.Chunker;
import org.hayden.backend.qdrant.ColPaliClient;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.backend.qdrant.Embedder;
import org.hayden.backend.qdrant.FilesystemPageImageStore;
import org.hayden.backend.qdrant.NuisancePageFilter;
import org.hayden.backend.qdrant.PageRasterizer;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.TextExtractor;
import org.hayden.backend.qdrant.TextLayerProbe;
import org.hayden.ingest.FetchedFile;
import org.hayden.ingest.IngestRequest;
import org.hayden.ingest.IngestRequest.SourceType;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.awt.Color;
import java.awt.Graphics2D;
import java.awt.image.BufferedImage;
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

class NuisancePageFilterTest {

    @TempDir
    Path tmp;

    @Test
    void modeParsing() {
        assertThat(NuisancePageFilter.Mode.parse("off")).isEqualTo(NuisancePageFilter.Mode.OFF);
        assertThat(NuisancePageFilter.Mode.parse("blank_only")).isEqualTo(NuisancePageFilter.Mode.BLANK_ONLY);
        assertThat(NuisancePageFilter.Mode.parse("blank_and_admin")).isEqualTo(NuisancePageFilter.Mode.BLANK_AND_ADMIN);
        assertThatThrownBy(() -> NuisancePageFilter.Mode.parse("bogus"))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void inkFraction_handlesWhiteDarkBordersAndContent() {
        // Pure white page
        BufferedImage white = new BufferedImage(400, 500, BufferedImage.TYPE_INT_RGB);
        Graphics2D g1 = white.createGraphics();
        g1.setColor(Color.WHITE);
        g1.fillRect(0, 0, 400, 500);
        g1.dispose();
        assertThat(NuisancePageFilter.computeInkFraction(white)).isZero();

        // Solid dark microfilm separator page
        BufferedImage dark = new BufferedImage(400, 500, BufferedImage.TYPE_INT_RGB);
        Graphics2D g2 = dark.createGraphics();
        g2.setColor(new Color(40, 40, 40));
        g2.fillRect(0, 0, 400, 500);
        g2.dispose();
        assertThat(NuisancePageFilter.computeInkFraction(dark)).isZero();

        // White page with dark scan border in outer 5% margin only -> still blank
        BufferedImage bordered = new BufferedImage(400, 500, BufferedImage.TYPE_INT_RGB);
        Graphics2D g3 = bordered.createGraphics();
        g3.setColor(Color.WHITE);
        g3.fillRect(0, 0, 400, 500);
        g3.setColor(Color.BLACK);
        g3.fillRect(0, 0, 15, 500);
        g3.fillRect(385, 0, 15, 500);
        g3.dispose();
        assertThat(NuisancePageFilter.computeInkFraction(bordered)).isZero();

        // Page with interior diagram/text -> above threshold
        BufferedImage content = new BufferedImage(400, 500, BufferedImage.TYPE_INT_RGB);
        Graphics2D g4 = content.createGraphics();
        g4.setColor(Color.WHITE);
        g4.fillRect(0, 0, 400, 500);
        g4.setColor(Color.BLACK);
        g4.fillRect(60, 80, 260, 20);
        g4.fillRect(60, 130, 260, 20);
        g4.dispose();
        assertThat(NuisancePageFilter.computeInkFraction(content)).isGreaterThan(0.01);
    }

    @Test
    void classifyText_intentionallyLeftBlankVsTechnicalMention() throws Exception {
        NuisancePageFilter filter = newFilter("blank_only");

        assertThat(filter.classifyText("UNCLASSIFIED\n\nThis page intentionally left blank.\n\niv"))
                .isEqualTo(NuisancePageFilter.Reason.INTENTIONALLY_BLANK);
        assertThat(filter.classifyText("INTENTIONALLY LEFT BLANK"))
                .isEqualTo(NuisancePageFilter.Reason.INTENTIONALLY_BLANK);

        // Technical page merely mentioning "left blank" in prose must NOT be skipped
        assertThat(filter.classifyText(
                "Section 4.2 Telemetry Packet Format. Field 12 is intentionally left blank when the "
                        + "doppler tracker operates in passive acquisition mode; bits 13-24 encode "
                        + "range gate offset in microseconds."))
                .isEqualTo(NuisancePageFilter.Reason.NONE);
    }

    @Test
    void classifyText_adminFormsSkippedOnlyInBlankAndAdmin_valuablePagesPreserved() throws Exception {
        NuisancePageFilter adminFilter = newFilter("blank_and_admin");
        NuisancePageFilter blankFilter = newFilter("blank_only");

        String destroyNotice = "Destroy this report when it is no longer needed. "
                + "Do not return it to the originator. Approved for public release; distribution unlimited.";
        String accessionForm = "Accession For\nNTIS GRA&I\nDTIC TAB\nUnannounced\nJustification\n"
                + "By Distribution / Availability Codes\nDist Avail and/or Special";
        String distList = "DISTRIBUTION LIST\nDefense Technical Information Center\nCameron Station\n"
                + "Alexandria, VA 22314   No. of Copies: 12\nCommander, ATTN: DRXMR-L   2 copies";

        // Skipped in blank_and_admin, kept in blank_only
        assertThat(adminFilter.classifyText(destroyNotice)).isEqualTo(NuisancePageFilter.Reason.ADMIN_FORM);
        assertThat(adminFilter.classifyText(accessionForm)).isEqualTo(NuisancePageFilter.Reason.ADMIN_FORM);
        assertThat(adminFilter.classifyText(distList)).isEqualTo(NuisancePageFilter.Reason.ADMIN_FORM);
        assertThat(blankFilter.classifyText(destroyNotice)).isEqualTo(NuisancePageFilter.Reason.NONE);
        assertThat(blankFilter.classifyText(accessionForm)).isEqualTo(NuisancePageFilter.Reason.NONE);
        assertThat(blankFilter.classifyText(distList)).isEqualTo(NuisancePageFilter.Reason.NONE);

        // DD Form 1473 / SF 298 WITH Abstract -> ALWAYS KEPT
        String dd1473WithAbstract = "REPORT DOCUMENTATION PAGE\nDD Form 1473\n"
                + "Approved for public release; distribution unlimited.\n"
                + "ABSTRACT: This study investigates supersonic boundary-layer transition on a 7-degree cone "
                + "at Mach 3.5 using hot-wire anemometry and schlieren photography.";
        assertThat(adminFilter.classifyText(dd1473WithAbstract)).isEqualTo(NuisancePageFilter.Reason.NONE);

        // References, TOC, Acknowledgments, Preface -> ALWAYS KEPT
        assertThat(adminFilter.classifyText(
                "TABLE OF CONTENTS\n1. Introduction .... 1\n2. Aerodynamic Model .... 12\nApproved for public release"))
                .isEqualTo(NuisancePageFilter.Reason.NONE);
        assertThat(adminFilter.classifyText(
                "ACKNOWLEDGMENTS\nThe authors thank the Defense Technical Information Center and wind tunnel crew."))
                .isEqualTo(NuisancePageFilter.Reason.NONE);
        assertThat(adminFilter.classifyText(
                "REFERENCES\n[1] Smith, J. Supersonic Flow, Cameron Station Report, 1984.\n[2] Jones, R. Wind Tunnel."))
                .isEqualTo(NuisancePageFilter.Reason.NONE);
        assertThat(adminFilter.classifyText(
                "LIST OF FIGURES\nFigure 1. Pressure distribution across supersonic nozzle .... 14"))
                .isEqualTo(NuisancePageFilter.Reason.NONE);
    }

    @Test
    void colpaliPipeline_skipsNuisancePagesWithoutRenumbering() throws Exception {
        PageRasterizer rasterizer = new PageRasterizer();
        set(rasterizer, "dpi", 72);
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

        TreeMap<Integer, String> upsertedPages = new TreeMap<>();
        List<String> embeddedIds = new ArrayList<>();

        ColPaliPipeline pipeline = new ColPaliPipeline();
        set(pipeline, "rasterizer", rasterizer);
        set(pipeline, "textLayerProbe", probe);
        set(pipeline, "nuisanceFilter", newFilter("blank_and_admin"));
        set(pipeline, "imageStore", store);
        set(pipeline, "multivectorUpsertBatchSize", 100);
        set(pipeline, "pageWindow", 10);
        set(pipeline, "sidecar", new ColPaliClient() {
            @Override public List<PageEmbedding> embedPages(List<PageInput> inputs) {
                List<PageEmbedding> out = new ArrayList<>();
                for (PageInput in : inputs) {
                    embeddedIds.add(in.pageId());
                    out.add(new PageEmbedding(in.pageId(),
                            new float[][]{{1f, 0f}}, new float[][]{{1f, 0f}}, new float[][]{{1f, 0f}}));
                }
                return out;
            }
            @Override public SidecarInfo getInfo() {
                SidecarInfo info = new SidecarInfo();
                info.model_name = "fake";
                return info;
            }
        });
        set(pipeline, "qdrant", new QdrantClient() {
            @Override public CollectionInfo getCollection(String name) { return null; }
            @Override public void ensureMultivectorCollection(String name, Map<String, MultiVectorConfig> vectors) { }
            @Override public void ensurePayloadIndexes(String c, Map<String, String> f) { }
            @Override public void upsertMultivectorPoints(String c, List<MultiVectorPoint> pts) {
                for (MultiVectorPoint p : pts) {
                    upsertedPages.put((Integer) p.payload().get("page_number"), p.id());
                }
            }
            @Override public long countByDocId(String c, String docId) { return upsertedPages.size(); }
        });

        FetchedFile pdf = buildTestPdf(List.of(
                "Section 1. Supersonic airfoil drag measurements across Mach 1.5 to 3.0 in wind tunnel.",
                "", // visually blank
                "This page intentionally left blank.",
                "Destroy this report when it is no longer needed. Do not return it to the originator.",
                "REFERENCES\n[1] Anderson, J. Modern Compressible Flow, 1990."
        ));

        ColPaliPipeline.PagesIngestResult res = pipeline.ingestPages(
                new IngestRequest(SourceType.PATH, "/tmp/test.pdf", null, "dtic", null, 0L, "qdrant", null),
                pdf, "doc-1");

        // Only pages 1 and 5 indexed, preserving true 1-based PDF page numbers
        assertThat(res.pageCount()).isEqualTo(2);
        assertThat(upsertedPages.keySet()).containsExactly(1, 5);
        assertThat(embeddedIds).containsExactly("doc-1:1", "doc-1:5");
        // All 5 PNGs still stored on disk so viewer navigation never 404s
        try (var s = Files.walk(tmp)) {
            assertThat(s.filter(p -> p.toString().endsWith(".png")).count()).isEqualTo(5);
        }
    }

    @Test
    void chunkPipeline_stripsNuisancePagesBeforeChunking() throws Exception {
        TextExtractor extractor = new TextExtractor();
        set(extractor, "maxChars", 10_000_000);
        Chunker chunker = new Chunker();
        set(chunker, "sizeChars", 700);
        set(chunker, "overlapChars", 100);

        List<QdrantClient.Point> upserted = new ArrayList<>();
        ChunkPipeline pipeline = new ChunkPipeline();
        set(pipeline, "extractor", extractor);
        set(pipeline, "chunker", chunker);
        set(pipeline, "chunkStrategy", "sliding");
        set(pipeline, "upsertBatchSize", 100);
        set(pipeline, "nuisanceFilter", newFilter("blank_and_admin"));
        set(pipeline, "embedder", new Embedder() {
            @Override public List<float[]> embedDocuments(List<String> texts) {
                return texts.stream().map(t -> new float[]{1f, 0f}).toList();
            }
            @Override public String model() { return "fake"; }
        });
        set(pipeline, "qdrant", new QdrantClient() {
            @Override public void ensureCollection(String c, int d) { }
            @Override public void ensurePayloadIndexes(String c, Map<String, String> f) { }
            @Override public void upsertPoints(String c, List<Point> pts, String s) { upserted.addAll(pts); }
        });

        FetchedFile pdf = buildTestPdf(List.of(
                "Section 1. Supersonic boundary layer transition on sharp cones.",
                "This page intentionally left blank.",
                "Destroy this report when it is no longer needed. Do not return it to the originator.",
                "TABLE OF CONTENTS\n1. Introduction .... 1\n2. Results .... 5"
        ));

        pipeline.ingestChunks(
                new IngestRequest(SourceType.PATH, "/tmp/test.pdf", null, "dtic", null, 0L, "qdrant", null),
                pdf, "doc-2");

        String combinedText = upserted.stream()
                .map(p -> String.valueOf(p.payload().get("text")))
                .reduce("", (a, b) -> a + "\n" + b);
        assertThat(combinedText).contains("Supersonic boundary layer");
        assertThat(combinedText).contains("TABLE OF CONTENTS");
        assertThat(combinedText).doesNotContain("intentionally left blank");
        assertThat(combinedText).doesNotContain("Destroy this report");
    }

    private static NuisancePageFilter newFilter(String mode) throws Exception {
        NuisancePageFilter f = new NuisancePageFilter();
        set(f, "configuredMode", mode);
        set(f, "storeSkippedImage", true);
        set(f, "blankMaxInkFraction", 0.0015);
        set(f, "blankMaxChars", 30);
        return f;
    }

    private static FetchedFile buildTestPdf(List<String> pageTexts) throws IOException {
        try (PDDocument doc = new PDDocument(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            PDType1Font font = new PDType1Font(Standard14Fonts.FontName.HELVETICA);
            for (String text : pageTexts) {
                PDPage page = new PDPage(PDRectangle.LETTER);
                doc.addPage(page);
                if (!text.isEmpty()) {
                    try (PDPageContentStream cs = new PDPageContentStream(doc, page)) {
                        cs.beginText();
                        cs.setFont(font, 12);
                        cs.setLeading(15f);
                        cs.newLineAtOffset(50, 720);
                        for (String line : text.split("\n")) {
                            cs.showText(line);
                            cs.newLine();
                        }
                        cs.endText();
                    }
                }
            }
            doc.save(out);
            return new FetchedFile("test.pdf", "application/pdf", out.toByteArray());
        }
    }

    private static void set(Object target, String field, Object value) throws Exception {
        Field f = target.getClass().getDeclaredField(field);
        f.setAccessible(true);
        f.set(target, value);
    }
}
