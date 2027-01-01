package org.hayden;

import org.apache.pdfbox.Loader;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.text.PDFTextStripper;
import org.hayden.backend.qdrant.TextExtractor;
import org.hayden.ingest.DjvuConverter;
import org.hayden.ingest.FetchedFile;
import org.hayden.ingest.IngestException;
import org.hayden.ingest.OcrEngine;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.List;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/** The conversion tests need ddjvu, djvused and tesseract; they are skipped without them. */
class DjvuConverterTest {

    @Test
    void isDjvu_readsTheContent_notTheName() throws Exception {
        byte[] djvu = resource("three.djvu");
        assertThat(DjvuConverter.isDjvu(new FetchedFile("a.djvu", "application/octet-stream", djvu))).isTrue();
        assertThat(DjvuConverter.isDjvu(new FetchedFile("download", "text/html", djvu))).isTrue();
        assertThat(DjvuConverter.isDjvu(new FetchedFile("a.pdf", "application/pdf",
                "%PDF-1.7 and more text".getBytes(StandardCharsets.US_ASCII)))).isFalse();
        assertThat(DjvuConverter.isDjvu(new FetchedFile("a.txt", "text/plain", new byte[0]))).isFalse();
    }

    @Test
    void isDjvu_rejectsAMislabeledFile() {
        assertThatThrownBy(() -> DjvuConverter.isDjvu(new FetchedFile("a.DJVU", null,
                "<html>not found</html>".getBytes(StandardCharsets.US_ASCII))))
                .isInstanceOf(IngestException.class).hasMessageContaining("no DjVu header");
    }

    @Test
    void langFor_countsTheLetters() throws Exception {
        assertThat(langFor("Станция наведения ракет СНР-75 type Fan Song")).isEqualTo("rus");
        assertThat(langFor("Станция наведения ракет: missile guidance radar")).isEqualTo("rus+eng");
        assertThat(langFor("The guidance radar measures the range оf the target")).isEqualTo("eng");
        assertThat(langFor("12 34 --")).isEqualTo("rus+eng");
    }

    @Test
    void convert_makesOnePdfPagePerPage_withSearchableText() throws Exception {
        assumeTools();
        Set<String> before = tempDirs();
        DjvuConverter c = converter("eng");

        DjvuConverter.Converted r = c.convert(
                new FetchedFile("book.djvu", "application/octet-stream", resource("three.djvu")), null);

        assertThat(r.file().filename()).isEqualTo("book.djvu");
        assertThat(r.file().contentType()).isEqualTo("application/pdf");
        assertThat(r.metadata()).containsEntry("converted_from", "djvu")
                .containsEntry("text_layer", "tesseract").containsEntry("ocr_lang", "eng");
        try (PDDocument doc = Loader.loadPDF(r.file().content())) {
            assertThat(doc.getNumberOfPages()).isEqualTo(3);
            // 1000 x 700 pixels at 300 dpi
            assertThat(doc.getPage(0).getMediaBox().getWidth()).isBetween(238f, 242f);
            assertThat(text(doc, 1)).contains("Alpha page one").doesNotContain("Bravo");
            assertThat(text(doc, 2)).contains("Bravo page two");
            assertThat(text(doc, 3)).isBlank();
        }
        TextExtractor extractor = new TextExtractor();
        set(extractor, "maxChars", 1_000_000);
        assertThat(extractor.extractPerPage(r.file())).hasSize(3);
        assertThat(tempDirs()).as("temporary directories left").isEqualTo(before);
    }

    @Test
    void convert_detectsRussian() throws Exception {
        assumeTools();
        assumeTrue(output("tesseract", "--list-langs").contains("rus"), "no Russian OCR data");
        DjvuConverter.Converted r = converter("auto").convert(
                new FetchedFile("r.djvu", null, resource("rus.djvu")), null);
        assertThat(r.metadata()).containsEntry("ocr_lang", "rus");
        try (PDDocument doc = Loader.loadPDF(r.file().content())) {
            assertThat(text(doc, 2)).contains("Станция наведения ракет");
        }
    }

    @Test
    void convert_usesTheSavedPdfOfAnEarlierAttempt(@TempDir Path dir) throws Exception {
        assumeTools();
        Path saved = dir.resolve("job/.derived/converted.pdf");
        FetchedFile src = new FetchedFile("book.djvu", null, resource("three.djvu"));
        byte[] first = converter("eng").convert(src, saved).file().content();
        assertThat(Files.readAllBytes(saved)).isEqualTo(first);

        DjvuConverter noOcr = converter("no-such-language");
        set(noOcr, "maxPages", 1);   // a second conversion would fail
        assertThat(noOcr.convert(src, saved).file().content()).isEqualTo(first);
    }

    @Test
    void convert_failsOnADamagedFile_andOnTooManyPages() throws Exception {
        assumeTools();
        byte[] cut = Arrays.copyOf(resource("three.djvu"), 300);
        assertThatThrownBy(() -> converter("eng").convert(new FetchedFile("cut.djvu", null, cut), null))
                .isInstanceOf(IngestException.class).hasMessageContaining("cut.djvu");

        DjvuConverter small = converter("eng");
        set(small, "maxPages", 2);
        assertThatThrownBy(() -> small.convert(new FetchedFile("b.djvu", null, resource("three.djvu")), null))
                .isInstanceOf(IngestException.class).hasMessageContaining("max-pages");
    }

    @Test
    void convert_keepsThePageImage_whenOnlyTheOcrFails() throws Exception {
        assumeTools();
        DjvuConverter.Converted r = converter("no-such-language").convert(
                new FetchedFile("b.djvu", null, resource("three.djvu")), null);
        try (PDDocument doc = Loader.loadPDF(r.file().content())) {
            assertThat(doc.getNumberOfPages()).isEqualTo(3);
            assertThat(new PDFTextStripper().getText(doc)).isBlank();
        }
    }

    @Test
    void requireAvailable_failsWhenTheFeatureIsOff() throws Exception {
        DjvuConverter c = new DjvuConverter();
        set(c, "enabled", false);
        assertThatThrownBy(c::requireAvailable).isInstanceOf(IngestException.class)
                .hasMessageContaining("ingest.djvu.enabled");
    }

    @Test
    void savedPdfRetry_preservesOcrLangAndEnforcesMaxOutputBytes(@TempDir Path dir) throws Exception {
        Path saved = dir.resolve("job/.derived/converted.pdf");
        Files.createDirectories(saved.getParent());
        byte[] fakePdf = "%PDF-1.7 fake converted payload bytes".getBytes(StandardCharsets.US_ASCII);
        Files.write(saved, fakePdf);
        Files.writeString(saved.resolveSibling("ocr_lang.txt"), "rus", StandardCharsets.UTF_8);

        FetchedFile src = new FetchedFile("book.djvu", null, resource("three.djvu"));
        DjvuConverter c = converter("auto");
        DjvuConverter.Converted res = c.convert(src, saved);
        assertThat(res.file().content()).isEqualTo(fakePdf);
        assertThat(res.metadata()).containsEntry("ocr_lang", "rus")
                .containsEntry("converted_from", "djvu");

        set(c, "maxOutputBytes", 10L);
        assertThatThrownBy(() -> c.convert(src, saved))
                .isInstanceOf(IngestException.class)
                .hasMessageContaining("max-output-bytes");
    }

    @Test
    void runAll_waitsForCancelledTasksToExitBeforeReturning() throws Exception {
        OcrEngine c = engine("eng");
        java.util.concurrent.CountDownLatch started = new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.atomic.AtomicBoolean cleanedUp = new java.util.concurrent.atomic.AtomicBoolean(false);
        List<java.util.concurrent.Callable<String>> tasks = List.of(
                () -> {
                    started.await(5, TimeUnit.SECONDS);
                    throw new IOException("page 1 failed");
                },
                () -> {
                    started.countDown();
                    try {
                        Thread.sleep(5_000);
                    } catch (InterruptedException e) {
                        // Simulate subprocess destroyForcibly cleanup before exit
                        Thread.sleep(80);
                    } finally {
                        cleanedUp.set(true);
                    }
                    return "ok";
                }
        );
        Method runAll = OcrEngine.class.getDeclaredMethod("runAll", List.class);
        runAll.setAccessible(true);
        assertThatThrownBy(() -> runAll.invoke(c, tasks))
                .hasCauseInstanceOf(IOException.class);
        // Must NOT return before the cancelled sibling task has run its finally cleanup
        assertThat(cleanedUp.get()).isTrue();
    }

    @Test
    void addText_rejectsZeroDimensionBox(@TempDir Path dir) throws Exception {
        Path imgPdf = dir.resolve("img.pdf");
        Path txtPdf = dir.resolve("txt.pdf");
        try (PDDocument d1 = new PDDocument()) {
            d1.addPage(new org.apache.pdfbox.pdmodel.PDPage(org.apache.pdfbox.pdmodel.common.PDRectangle.LETTER));
            d1.save(imgPdf.toFile());
        }
        try (PDDocument d2 = new PDDocument()) {
            org.apache.pdfbox.pdmodel.PDPage bad = new org.apache.pdfbox.pdmodel.PDPage(
                    new org.apache.pdfbox.pdmodel.common.PDRectangle(0, 0, 0, 0));
            d2.addPage(bad);
            d2.save(txtPdf.toFile());
        }
        Method addText = OcrEngine.class.getDeclaredMethod("addText", Path.class, Path.class);
        addText.setAccessible(true);
        assertThatThrownBy(() -> addText.invoke(null, imgPdf, txtPdf))
                .hasCauseInstanceOf(IOException.class);
    }

    // --- helpers ------------------------------------------------------------

    static byte[] resource(String name) throws IOException {
        try (InputStream in = DjvuConverterTest.class.getResourceAsStream("/djvu/" + name)) {
            return in.readAllBytes();
        }
    }

    static void assumeTools() {
        try {
            new DjvuConverter().requireAvailable();
        } catch (IngestException e) {
            assumeTrue(false, e.getMessage());
        }
    }

    private static DjvuConverter converter(String lang) throws Exception {
        DjvuConverter c = new DjvuConverter();
        set(c, "ocr", engine(lang));
        return c;
    }

    static OcrEngine engine(String lang) throws Exception {
        OcrEngine e = new OcrEngine();
        set(e, "lang", lang);
        set(e, "threads", 2);
        return e;
    }

    private static String langFor(String text) throws Exception {
        Method m = OcrEngine.class.getDeclaredMethod("langFor", String.class);
        m.setAccessible(true);
        return (String) m.invoke(null, text);
    }

    static String text(PDDocument doc, int page) throws IOException {
        PDFTextStripper s = new PDFTextStripper();
        s.setStartPage(page);
        s.setEndPage(page);
        return s.getText(doc);
    }

    private static Set<String> tempDirs() throws IOException {
        try (Stream<Path> l = Files.list(Path.of(System.getProperty("java.io.tmpdir")))) {
            return l.map(p -> p.getFileName().toString()).filter(n -> n.startsWith("djvu-"))
                    .collect(Collectors.toSet());
        }
    }

    static String output(String... cmd) throws Exception {
        Process p = new ProcessBuilder(List.of(cmd)).redirectErrorStream(true).start();
        String s = new String(p.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
        p.waitFor(20, TimeUnit.SECONDS);
        return s;
    }

    static void set(Object target, String name, Object value) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        f.set(target, value);
    }
}
