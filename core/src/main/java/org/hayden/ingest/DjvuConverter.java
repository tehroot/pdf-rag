package org.hayden.ingest;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.apache.pdfbox.Loader;
import org.apache.pdfbox.io.IOUtils;
import org.apache.pdfbox.multipdf.PDFMergerUtility;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.IntStream;

/**
 * Converts a DjVu file to a PDF with a searchable text layer, so that the rest
 * of the ingest (text extraction, page images) handles it as any other PDF.
 *
 * <p>Per page, as one task on the shared pool of {@link OcrEngine}:
 * {@code ddjvu} makes the page image, Tesseract makes an invisible text layer
 * from the full-resolution image, PDFBox puts the two together. Bitonal pages
 * keep their resolution; color pages become a JPEG of at most
 * {@code ingest.djvu.color-dpi} (the visual side renders at 150 dpi). The text
 * layer that a DjVu file can hold is not used.
 *
 * <p>The result is complete or the conversion fails: a page that
 * {@code ddjvu} cannot decode fails the document. A page where only the OCR
 * fails stays in the PDF without text, and the log names it.
 *
 * <p>Needs {@code ddjvu}, {@code djvused} and {@code tesseract} on the PATH;
 * the server-http image installs them. See docs/components/djvu-converter.md.
 */
@ApplicationScoped
public class DjvuConverter {

    private static final Logger LOG = Logger.getLogger(DjvuConverter.class);

    private static final Pattern DPI = Pattern.compile("(\\d+) dpi");

    @ConfigProperty(name = "ingest.djvu.enabled", defaultValue = "true")
    boolean enabled = true;

    @ConfigProperty(name = "ingest.djvu.max-pages", defaultValue = "5000")
    int maxPages = 5000;

    @ConfigProperty(name = "ingest.djvu.color-dpi", defaultValue = "200")
    int colorDpi = 200;

    /** Maximum allowed converted PDF size in bytes (prevents OOM on huge color DjVu). */
    @ConfigProperty(name = "ingest.djvu.max-output-bytes", defaultValue = "419430400")
    long maxOutputBytes = 419_430_400L;

    @Inject
    OcrEngine ocr = new OcrEngine();

    /** The PDF plus the facts that go into the payload of its chunks. */
    public record Converted(FetchedFile file, Map<String, Object> metadata) {
    }

    private record PageTask(Path pdf, boolean hasText) {
    }

    /**
     * True for DjVu content ("AT&amp;TFORM....DJVU|DJVM"), regardless of the
     * name. Throws when the name says DjVu and the content does not: Tika
     * would index such a file as garbage.
     */
    public static boolean isDjvu(FetchedFile file) {
        byte[] b = file.content();
        if (b != null && b.length >= 16
                && "AT&TFORM".equals(new String(b, 0, 8, StandardCharsets.US_ASCII))) {
            String form = new String(b, 12, 4, StandardCharsets.US_ASCII);
            if (form.equals("DJVU") || form.equals("DJVM")) {
                return true;
            }
        }
        String name = file.filename() == null ? "" : file.filename().toLowerCase(Locale.ROOT);
        if (name.endsWith(".djvu") || name.endsWith(".djv")) {
            throw new IngestException("File " + file.filename()
                    + " has a DjVu extension but no DjVu header; refusing to ingest it");
        }
        return false;
    }

    /** Fail before a job is queued when this server cannot convert DjVu. */
    public void requireAvailable() {
        if (!enabled) {
            throw new IngestException("DjVu conversion is off (ingest.djvu.enabled=false)");
        }
        for (String tool : List.of("ddjvu", "djvused", "tesseract")) {
            if (!OcrEngine.onPath(tool)) {
                throw new IngestException("DjVu conversion needs '" + tool
                        + "' on the PATH (packages djvulibre-bin, tesseract-ocr, tesseract-ocr-rus)");
            }
        }
    }

    /**
     * Convert {@code file}. With a non-null {@code saved}, a PDF from an earlier
     * attempt of the same job is used again, and a new one is stored there: a
     * retry after a sidecar failure or a restart does not repeat the OCR.
     */
    public Converted convert(FetchedFile file, Path saved) {
        if (saved != null && Files.isRegularFile(saved)) {
            try {
                long size = Files.size(saved);
                if (maxOutputBytes > 0 && size > maxOutputBytes) {
                    throw new IngestException("Converted PDF of " + file.filename() + " is "
                            + size + " bytes (exceeds ingest.djvu.max-output-bytes=" + maxOutputBytes + ")");
                }
                byte[] pdf = Files.readAllBytes(saved);
                String savedLang = OcrEngine.readSavedLang(saved);
                LOG.infof("DjVu %s: using the PDF of an earlier attempt", file.filename());
                return converted(file, pdf, savedLang);
            } catch (IOException e) {
                LOG.warnf("Cannot read %s, converting again: %s", saved, e.getMessage());
            }
        }
        requireAvailable();
        long t0 = System.nanoTime();
        Path dir = null;
        try {
            dir = Files.createTempDirectory("djvu-");
            Path src = dir.resolve("in.djvu");
            Files.write(src, file.content());
            int pages = pageCount(src, dir, file.filename());
            Path work = dir;
            OcrEngine.LangPlan plan = ocr.planLanguages(IntStream.rangeClosed(1, pages).boxed().toList(),
                    page -> sampleText(src, work, page));

            List<Callable<PageTask>> tasks = new ArrayList<>(pages);
            for (int i = 1; i <= pages; i++) {
                int page = i;
                tasks.add(() -> convertPage(src, work, page, plan));
            }
            List<PageTask> done = ocr.runAll(tasks);
            byte[] pdf = merge(done, dir, pages, file.filename());

            List<Integer> noText = new ArrayList<>();
            for (int i = 0; i < done.size(); i++) {
                if (!done.get(i).hasText()) {
                    noText.add(i + 1);
                }
            }
            if (!noText.isEmpty()) {
                LOG.warnf("DjVu %s: OCR failed on page(s) %s; they have an image and no text",
                        file.filename(), noText);
            }
            String lang = plan.label();
            LOG.infof("DjVu %s: %d pages, lang=%s, %d KB -> %d KB PDF in %d ms",
                    file.filename(), pages, lang, file.sizeBytes() / 1024, pdf.length / 1024,
                    (System.nanoTime() - t0) / 1_000_000);
            if (saved != null) {
                OcrEngine.save(pdf, lang, saved);
            }
            return converted(file, pdf, lang);
        } catch (IOException e) {
            throw new IngestException("DjVu conversion of " + file.filename() + " failed: "
                    + e.getMessage(), e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IngestException("Interrupted converting " + file.filename(), e);
        } finally {
            OcrEngine.deleteTree(dir);
        }
    }

    // --- steps --------------------------------------------------------------

    private static Converted converted(FetchedFile src, byte[] pdf, String lang) {
        Map<String, Object> meta = new LinkedHashMap<>();
        meta.put("converted_from", "djvu");
        meta.put("text_layer", "tesseract");
        if (lang != null) {
            meta.put("ocr_lang", lang);
        }
        // The name stays the source's name; the content type selects the PDF path.
        return new Converted(new FetchedFile(src.filename(), "application/pdf", pdf), meta);
    }

    private int pageCount(Path src, Path dir, String name) throws IOException, InterruptedException {
        String out = ocr.run(dir, "count", List.of("djvused", "-e", "n", src.toString())).trim();
        int pages;
        try {
            pages = Integer.parseInt(out);
        } catch (NumberFormatException e) {
            throw new IOException("cannot read the page count");
        }
        if (pages < 1 || pages > maxPages) {
            throw new IOException(name + " has " + pages + " pages (allowed: 1 to "
                    + maxPages + ", ingest.djvu.max-pages)");
        }
        return pages;
    }

    /** Text of one page with both alphabets, for the language choice. */
    private String sampleText(Path src, Path dir, int page) throws InterruptedException {
        String base = "detect-" + page;
        Path img = dir.resolve(base + ".pnm");
        try {
            ocr.run(dir, base, List.of("ddjvu", "-format=pnm", "-page=" + page,
                    src.toString(), img.toString()));
            return ocr.plainText(dir, base, img, dpiOf(src, dir, base, page));
        } catch (IOException e) {
            return "";   // the page conversion itself reports a bad page
        } finally {
            OcrEngine.deleteQuietly(img);
        }
    }

    private int dpiOf(Path src, Path dir, String base, int page) throws IOException, InterruptedException {
        Matcher m = DPI.matcher(ocr.run(dir, base, List.of("djvused", "-e",
                "select " + page + "; dump", src.toString())));
        int dpi = m.find() ? Integer.parseInt(m.group(1)) : 300;
        return dpi >= 72 && dpi <= 1200 ? dpi : 300;
    }

    private PageTask convertPage(Path src, Path dir, int page, OcrEngine.LangPlan plan)
            throws IOException, InterruptedException {
        String base = String.format(Locale.ROOT, "%05d", page);
        Path img = dir.resolve(base + ".pnm");
        Path imagePdf = dir.resolve(base + "-image.pdf");
        Path textPdf = dir.resolve(base + "-text.pdf");
        try {
            int dpi = dpiOf(src, dir, base, page);
            ocr.run(dir, base, List.of("ddjvu", "-format=pnm", "-page=" + page,
                    src.toString(), img.toString()));
            List<String> cmd = new ArrayList<>(List.of("ddjvu", "-format=pdf", "-page=" + page));
            if (!isBitonal(img)) {
                cmd.add("-quality=60");
                cmd.add("-scale=" + Math.min(dpi, colorDpi));
            }
            cmd.add(src.toString());
            cmd.add(imagePdf.toString());
            ocr.run(dir, base, cmd);

            boolean text = false;
            try {
                ocr.textLayer(dir, base, img, dpi, plan.forPage(page), textPdf);
                OcrEngine.addText(imagePdf, textPdf);
                text = true;
            } catch (IOException e) {
                LOG.debugf("OCR of page %d failed: %s", page, e.getMessage());
            }
            return new PageTask(imagePdf, text);
        } catch (IOException e) {
            throw new IOException("page " + page + ": " + e.getMessage(), e);
        } finally {
            Files.deleteIfExists(img);
            Files.deleteIfExists(textPdf);
        }
    }

    /** P4 = bitonal, P5 = gray, P6 = color. */
    private static boolean isBitonal(Path pnm) throws IOException {
        try (InputStream in = Files.newInputStream(pnm)) {
            byte[] head = in.readNBytes(2);
            if (head.length < 2 || head[0] != 'P') {
                throw new IOException("ddjvu made no page image");
            }
            return head[1] == '4';
        }
    }

    private byte[] merge(List<PageTask> parts, Path dir, int pages, String name) throws IOException {
        Path out = dir.resolve("out.pdf");
        PDFMergerUtility merger = new PDFMergerUtility();
        for (PageTask p : parts) {
            merger.addSource(p.pdf().toFile());
        }
        merger.setDestinationFileName(out.toString());
        merger.mergeDocuments(IOUtils.createTempFileOnlyStreamCache());
        long size = Files.size(out);
        if (maxOutputBytes > 0 && size > maxOutputBytes) {
            throw new IOException("converted PDF of " + name + " is " + size
                    + " bytes (exceeds ingest.djvu.max-output-bytes=" + maxOutputBytes + ")");
        }
        try (PDDocument check = Loader.loadPDF(out.toFile())) {
            if (check.getNumberOfPages() != pages) {
                throw new IOException("the PDF of " + name + " has " + check.getNumberOfPages()
                        + " pages, expected " + pages);
            }
        }
        return Files.readAllBytes(out);
    }
}
