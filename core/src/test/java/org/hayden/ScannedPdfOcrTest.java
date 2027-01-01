package org.hayden;

import org.apache.pdfbox.Loader;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.pdmodel.PDPageContentStream;
import org.apache.pdfbox.pdmodel.common.PDRectangle;
import org.apache.pdfbox.pdmodel.encryption.AccessPermission;
import org.apache.pdfbox.pdmodel.encryption.StandardProtectionPolicy;
import org.apache.pdfbox.pdmodel.font.PDType1Font;
import org.apache.pdfbox.pdmodel.font.Standard14Fonts;
import org.apache.pdfbox.pdmodel.graphics.image.LosslessFactory;
import org.apache.pdfbox.rendering.PDFRenderer;
import org.apache.pdfbox.text.PDFTextStripper;
import org.apache.pdfbox.text.TextPosition;
import org.hayden.ingest.DjvuConverter;
import org.hayden.ingest.FetchedFile;
import org.hayden.ingest.IngestException;
import org.hayden.ingest.ScannedPdfOcr;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.awt.Color;
import java.awt.Font;
import java.awt.Graphics2D;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.hayden.DjvuConverterTest.engine;
import static org.hayden.DjvuConverterTest.set;
import static org.hayden.DjvuConverterTest.text;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/** The OCR tests need tesseract; they are skipped without it. */
class ScannedPdfOcrTest {

    private static final String STAMP = "Approved For Release 2009/06/10 : CIA-RDP78T05929A001200040012-1";
    private static final String EN = "The guidance radar measures range";
    private static final String RU = "Станция наведения ракет работает";

    @Test
    void addsTextToScannedPagesOnly_andKeepsEveryPageImage() throws Exception {
        assumeTesseract();
        byte[] src = pdf(doc -> {
            scan(doc, EN, 0, 1);
            typed(doc, "Typed page with its own text. ".repeat(12));
            doc.addPage(new PDPage(PDRectangle.LETTER));
            stamp(doc, scan(doc, "Second scanned page bravo", 0, 1));
            stamp(doc, scan(doc, "Scan that is cut in strips", 0, 4));
        });
        ScannedPdfOcr o = ocr("eng");
        FetchedFile file = new FetchedFile("scan.pdf", "application/pdf", src);

        assertThat(o.needed(file)).isTrue();
        DjvuConverter.Converted r = o.addTextLayer(file, null);

        assertThat(r.file().filename()).isEqualTo("scan.pdf");
        assertThat(r.metadata()).containsEntry("text_layer", "mixed").containsEntry("ocr_lang", "eng")
                .doesNotContainKey("converted_from");
        try (PDDocument before = Loader.loadPDF(src); PDDocument after = Loader.loadPDF(r.file().content())) {
            assertThat(after.getNumberOfPages()).isEqualTo(5);
            assertThat(text(after, 1)).contains(EN);
            assertThat(text(after, 2)).isEqualTo(text(before, 2));
            assertThat(text(after, 3)).isBlank();
            assertThat(text(after, 4)).contains("Second scanned page bravo").contains(STAMP);
            assertThat(text(after, 5)).contains("cut in strips");
            for (int i = 0; i < 5; i++) {
                assertThat(pixels(after, i)).as("image of page %d", i + 1).isEqualTo(pixels(before, i));
            }
        }
        assertThat(o.needed(r.file())).as("a second run finds its own text").isFalse();
    }

    @ParameterizedTest
    @ValueSource(ints = {0, 90, 180, 270})
    void textLiesOnTheWords_forEveryPageRotationAndACropBox(int rotation) throws Exception {
        assumeTesseract();
        byte[] src = pdf(doc -> {
            PDPage p = scan(doc, EN, rotation, 1);
            PDRectangle m = p.getMediaBox();
            p.setMediaBox(new PDRectangle(-40, -30, m.getWidth() + 90, m.getHeight() + 70));
            p.setCropBox(new PDRectangle(0, 0, m.getWidth(), m.getHeight()));
        });
        byte[] out = ocr("eng").addTextLayer(new FetchedFile("r.pdf", "application/pdf", src), null).file().content();
        List<float[]> at = new ArrayList<>();
        try (PDDocument doc = Loader.loadPDF(out)) {
            PDFTextStripper s = new PDFTextStripper() {
                @Override protected void writeString(String t, List<TextPosition> pos) throws IOException {
                    for (TextPosition p : pos) {
                        at.add(new float[]{p.getX(), p.getY(), p.getDir()});
                    }
                    super.writeString(t, pos);
                }
            };
            assertThat(s.getText(doc)).contains(EN);
        }
        // scan() draws the line 0.1 of the width from the left and 0.2 of the height from the top.
        PDRectangle shown = rotation % 180 == 0 ? PDRectangle.LETTER
                : new PDRectangle(PDRectangle.LETTER.getHeight(), PDRectangle.LETTER.getWidth());
        // getX/getY are as displayed; getDir is relative to the unrotated page.
        assertThat(at.get(0)[2]).as("upright as displayed").isEqualTo(rotation);
        assertThat(at.get(0)[0]).isCloseTo(0.1f * shown.getWidth(), org.assertj.core.data.Offset.offset(8f));
        assertThat(at.get(0)[1]).isCloseTo(0.2f * shown.getHeight(), org.assertj.core.data.Offset.offset(8f));
    }

    @Test
    void aMixedDocumentGetsOneLanguagePerPage() throws Exception {
        assumeTesseract();
        assumeTrue(DjvuConverterTest.output("tesseract", "--list-langs").contains("rus"), "no Russian OCR data");
        byte[] src = pdf(doc -> {
            scan(doc, EN, 0, 1);
            scan(doc, RU, 0, 1);
        });
        DjvuConverter.Converted r = ocr("auto").addTextLayer(new FetchedFile("m.pdf", "application/pdf", src), null);
        assertThat(r.metadata()).containsEntry("ocr_lang", "rus+eng").containsEntry("text_layer", "tesseract");
        try (PDDocument doc = Loader.loadPDF(r.file().content())) {
            assertThat(text(doc, 1)).contains(EN);
            assertThat(text(doc, 2)).contains(RU);
        }
    }

    @Test
    void notNeeded_forTextPagesSmallImagesBlankPagesAndBrokenFiles() throws Exception {
        assumeTesseract();
        ScannedPdfOcr o = ocr("eng");
        assertThat(o.needed(new FetchedFile("t.pdf", "application/pdf",
                pdf(doc -> typed(doc, "Typed text"))))).isFalse();
        assertThat(o.needed(new FetchedFile("b.pdf", "application/pdf",
                pdf(doc -> doc.addPage(new PDPage()))))).isFalse();
        assertThat(o.needed(new FetchedFile("logo.pdf", "application/pdf", pdf(doc -> {
            PDPage p = new PDPage(PDRectangle.LETTER);
            doc.addPage(p);
            try (PDPageContentStream cs = new PDPageContentStream(doc, p)) {
                cs.drawImage(LosslessFactory.createFromImage(doc, new BufferedImage(50, 50, BufferedImage.TYPE_BYTE_GRAY)),
                        10, 10, 100, 100);
            }
        })))).isFalse();
        assertThat(o.needed(new FetchedFile("x.pdf", "application/pdf", new byte[]{1, 2, 3}))).isFalse();
        set(o, "enabled", false);
        assertThat(o.needed(new FetchedFile("s.pdf", "application/pdf", pdf(doc -> scan(doc, EN, 0, 1))))).isFalse();
    }

    @Test
    void notNeeded_whenOnlyAFewPagesOfAnEarlierOcrAreEmpty() throws Exception {
        assumeTesseract();
        ScannedPdfOcr o = ocr("eng");
        byte[] done = o.addTextLayer(new FetchedFile("s.pdf", "application/pdf", pdf(doc -> {
            for (int i = 0; i < 6; i++) {
                scan(doc, EN, 0, 1);
            }
        })), null).file().content();
        byte[] withBlank = more(done, 1);
        assertThat(o.needed(new FetchedFile("s.pdf", "application/pdf", withBlank))).isFalse();
        assertThat(o.needed(new FetchedFile("s.pdf", "application/pdf", more(done, 2)))).isTrue();
    }

    private static byte[] more(byte[] pdf, int blankScans) throws IOException {
        try (PDDocument doc = Loader.loadPDF(pdf); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            for (int i = 0; i < blankScans; i++) {
                scan(doc, "", 0, 1);
            }
            doc.save(out);
            return out.toByteArray();
        }
    }

    @Test
    void readsAProtectedPdfThatOpensWithoutAPassword() throws Exception {
        assumeTesseract();
        byte[] src = pdf(doc -> {
            scan(doc, EN, 0, 1);
            doc.protect(new StandardProtectionPolicy("owner", "", new AccessPermission()));
        });
        DjvuConverter.Converted r = ocr("eng").addTextLayer(new FetchedFile("p.pdf", "application/pdf", src), null);
        try (PDDocument doc = Loader.loadPDF(r.file().content())) {
            assertThat(text(doc, 1)).contains(EN);
        }
    }

    @Test
    void failsWhenNoPageCanBeRead_andUsesTheSavedPdfOnARetry(@TempDir Path dir) throws Exception {
        assumeTesseract();
        FetchedFile file = new FetchedFile("s.pdf", "application/pdf", pdf(doc -> scan(doc, EN, 0, 1)));
        assertThatThrownBy(() -> ocr("no-such-language").addTextLayer(file, null))
                .isInstanceOf(IngestException.class).hasMessageContaining("all 1 scanned pages");

        Path saved = dir.resolve("job/.derived/converted.pdf");
        byte[] first = ocr("eng").addTextLayer(file, saved).file().content();
        assertThat(Files.readAllBytes(saved)).isEqualTo(first);
        DjvuConverter.Converted again = ocr("no-such-language").addTextLayer(file, saved);
        assertThat(again.file().content()).isEqualTo(first);
        assertThat(again.metadata()).containsEntry("ocr_lang", "eng");

        ScannedPdfOcr tight = ocr("eng");
        set(tight, "maxOutputBytes", 10L);
        assertThatThrownBy(() -> tight.addTextLayer(file, saved))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("max-output-bytes");
    }

    // --- helpers ------------------------------------------------------------

    interface Build {
        void on(PDDocument doc) throws IOException;
    }

    static void assumeTesseract() throws Exception {
        try {
            DjvuConverterTest.output("tesseract", "--version");
        } catch (IOException e) {
            assumeTrue(false, "no tesseract");
        }
    }

    static ScannedPdfOcr ocr(String lang) throws Exception {
        ScannedPdfOcr o = new ScannedPdfOcr();
        set(o, "ocr", engine(lang));
        return o;
    }

    static byte[] pdf(Build b) throws IOException {
        try (PDDocument doc = new PDDocument(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            b.on(doc);
            doc.save(out);
            return out.toByteArray();
        }
    }

    /** A page that is only an image of {@code line}, upright when displayed with {@code rotation}. */
    static PDPage scan(PDDocument doc, String line, int rotation, int strips) throws IOException {
        PDPage page = new PDPage(PDRectangle.LETTER);
        page.setRotation(rotation);
        doc.addPage(page);
        boolean turned = rotation % 180 != 0;
        int w = turned ? 2200 : 1700;
        int h = turned ? 1700 : 2200;
        BufferedImage shown = new BufferedImage(w, h, BufferedImage.TYPE_BYTE_GRAY);
        Graphics2D g = shown.createGraphics();
        g.setColor(Color.WHITE);
        g.fillRect(0, 0, w, h);
        g.setColor(Color.BLACK);
        g.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON);
        g.setFont(new Font(Font.SANS_SERIF, Font.PLAIN, 50));
        g.drawString(line, w / 10, h / 5);
        g.dispose();
        BufferedImage stored = new BufferedImage(1700, 2200, BufferedImage.TYPE_BYTE_GRAY);
        for (int y = 0; y < h; y++) {
            for (int x = 0; x < w; x++) {
                int v = shown.getRaster().getSample(x, y, 0);
                switch (rotation) {          // undo the clockwise turn of the viewer
                    case 90 -> stored.getRaster().setSample(y, 2199 - x, 0, v);
                    case 180 -> stored.getRaster().setSample(1699 - x, 2199 - y, 0, v);
                    case 270 -> stored.getRaster().setSample(1699 - y, x, 0, v);
                    default -> stored.getRaster().setSample(x, y, 0, v);
                }
            }
        }
        float ph = PDRectangle.LETTER.getHeight() / strips;
        try (PDPageContentStream cs = new PDPageContentStream(doc, page)) {
            for (int s = 0; s < strips; s++) {
                cs.drawImage(LosslessFactory.createFromImage(doc,
                                stored.getSubimage(0, 2200 / strips * s, 1700, 2200 / strips)),
                        0, PDRectangle.LETTER.getHeight() - ph * (s + 1), PDRectangle.LETTER.getWidth(), ph);
            }
        }
        return page;
    }

    private static void stamp(PDDocument doc, PDPage page) throws IOException {
        write(doc, page, STAMP, 760);
    }

    private static void typed(PDDocument doc, String text) throws IOException {
        PDPage p = new PDPage(PDRectangle.LETTER);
        doc.addPage(p);
        write(doc, p, text, 700);
    }

    private static void write(PDDocument doc, PDPage page, String text, float y) throws IOException {
        try (PDPageContentStream cs = new PDPageContentStream(doc, page,
                PDPageContentStream.AppendMode.APPEND, true, true)) {
            cs.beginText();
            cs.setFont(new PDType1Font(Standard14Fonts.FontName.HELVETICA), 9);
            cs.newLineAtOffset(40, y);
            cs.showText(text);
            cs.endText();
        }
    }

    private static int[] pixels(PDDocument doc, int page) throws IOException {
        BufferedImage i = new PDFRenderer(doc).renderImageWithDPI(page, 60);
        return i.getRGB(0, 0, i.getWidth(), i.getHeight(), null, 0, i.getWidth());
    }
}
