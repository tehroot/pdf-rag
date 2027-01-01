package org.hayden.ingest;

import jakarta.annotation.PreDestroy;
import jakarta.enterprise.context.ApplicationScoped;
import org.apache.pdfbox.Loader;
import org.apache.pdfbox.io.IOUtils;
import org.apache.pdfbox.multipdf.LayerUtility;
import org.apache.pdfbox.multipdf.PDFMergerUtility;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.pdmodel.PDPageContentStream;
import org.apache.pdfbox.pdmodel.common.PDRectangle;
import org.apache.pdfbox.pdmodel.graphics.form.PDFormXObject;
import org.apache.pdfbox.util.Matrix;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;

/**
 * Converts a DjVu file to a PDF with a searchable text layer, so that the rest
 * of the ingest (text extraction, page images) handles it as any other PDF.
 *
 * <p>Per page, as one task on a pool shared by all ingest workers:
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

    static final String AUTO = "auto";
    private static final String CYRILLIC_LANG = "rus";
    private static final String LATIN_LANG = "eng";
    private static final String MIXED_LANG = "rus+eng";
    /** Share of Cyrillic letters: below the first value Latin, from the second value Cyrillic. */
    private static final double MIXED_FROM = 0.25;
    private static final double CYRILLIC_FROM = 0.60;
    private static final int DETECT_PAGES = 5;
    private static final Pattern DPI = Pattern.compile("(\\d+) dpi");

    @ConfigProperty(name = "ingest.djvu.enabled", defaultValue = "true")
    boolean enabled = true;

    /** OCR processes at the same time, over all documents. */
    @ConfigProperty(name = "ingest.djvu.ocr-threads", defaultValue = "16")
    int ocrThreads = 16;

    /** {@value #AUTO}, or a fixed Tesseract language list such as {@code rus+eng}. */
    @ConfigProperty(name = "ingest.djvu.ocr-lang", defaultValue = AUTO)
    String ocrLang = AUTO;

    @ConfigProperty(name = "ingest.djvu.page-timeout-seconds", defaultValue = "240")
    long pageTimeoutSeconds = 240;

    @ConfigProperty(name = "ingest.djvu.max-pages", defaultValue = "5000")
    int maxPages = 5000;

    @ConfigProperty(name = "ingest.djvu.color-dpi", defaultValue = "200")
    int colorDpi = 200;

    /** Maximum allowed converted PDF size in bytes (prevents OOM on huge color DjVu). */
    @ConfigProperty(name = "ingest.djvu.max-output-bytes", defaultValue = "419430400")
    long maxOutputBytes = 419_430_400L;

    private ExecutorService pool;   // created on first use; guarded by this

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
            if (!onPath(tool)) {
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
                String savedLang = readSavedLang(saved);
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
            String lang = AUTO.equalsIgnoreCase(ocrLang.trim())
                    ? detectLang(src, dir, pages) : ocrLang.trim();

            List<Callable<PageTask>> tasks = new ArrayList<>(pages);
            for (int i = 1; i <= pages; i++) {
                int page = i;
                Path work = dir;
                tasks.add(() -> convertPage(src, work, page, lang));
            }
            List<PageTask> done = runAll(tasks);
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
            LOG.infof("DjVu %s: %d pages, lang=%s, %d KB -> %d KB PDF in %d ms",
                    file.filename(), pages, lang, file.sizeBytes() / 1024, pdf.length / 1024,
                    (System.nanoTime() - t0) / 1_000_000);
            if (saved != null) {
                save(pdf, lang, saved);
            }
            return converted(file, pdf, lang);
        } catch (IOException e) {
            throw new IngestException("DjVu conversion of " + file.filename() + " failed: "
                    + e.getMessage(), e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IngestException("Interrupted converting " + file.filename(), e);
        } finally {
            deleteTree(dir);
        }
    }

    @PreDestroy
    synchronized void stop() {
        if (pool != null) {
            pool.shutdownNow();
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
        String out = run(dir, "count", List.of("djvused", "-e", "n", src.toString())).trim();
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

    /**
     * OCR some pages with both alphabets and count the letters. Tesseract's own
     * script detection was wrong on 1 of 12 Soviet documents, this on none
     * (2026-12-31). Both languages together are for mixed documents only: on a
     * poor Russian scan {@code rus+eng} read 13 % of the Russian words as Latin
     * nonsense, and on an English text it gives wrong Cyrillic letters.
     */
    private String detectLang(Path src, Path dir, int pages) throws IOException, InterruptedException {
        Set<Integer> sample = new LinkedHashSet<>();
        for (int k = 1; k <= DETECT_PAGES; k++) {
            sample.add(Math.max(1, Math.round((float) pages * k / (DETECT_PAGES + 1))));
        }
        List<Callable<String>> tasks = new ArrayList<>();
        for (int page : sample) {
            tasks.add(() -> {
                String base = "detect-" + page;
                Path img = dir.resolve(base + ".pnm");
                try {
                    run(dir, base, List.of("ddjvu", "-format=pnm", "-page=" + page,
                            src.toString(), img.toString()));
                    return run(dir, base, List.of("tesseract", img.toString(), "stdout",
                            "--dpi", String.valueOf(dpiOf(src, dir, base, page)), "-l", MIXED_LANG));
                } catch (IOException e) {
                    return "";   // the page conversion itself reports a bad page
                } finally {
                    Files.deleteIfExists(img);
                }
            });
        }
        return langFor(String.join("\n", runAll(tasks)));
    }

    static String langFor(String text) {
        long cyrillic = text.chars().filter(c -> c >= 0x0400 && c <= 0x04FF).count();
        long latin = text.chars().filter(c -> (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z')).count();
        long all = cyrillic + latin;
        double share = all == 0 ? MIXED_FROM : (double) cyrillic / all;
        return share < MIXED_FROM ? LATIN_LANG : share < CYRILLIC_FROM ? MIXED_LANG : CYRILLIC_LANG;
    }

    private int dpiOf(Path src, Path dir, String base, int page) throws IOException, InterruptedException {
        Matcher m = DPI.matcher(run(dir, base, List.of("djvused", "-e",
                "select " + page + "; dump", src.toString())));
        int dpi = m.find() ? Integer.parseInt(m.group(1)) : 300;
        return dpi >= 72 && dpi <= 1200 ? dpi : 300;
    }

    private PageTask convertPage(Path src, Path dir, int page, String lang)
            throws IOException, InterruptedException {
        String base = String.format(Locale.ROOT, "%05d", page);
        Path img = dir.resolve(base + ".pnm");
        Path imagePdf = dir.resolve(base + "-image.pdf");
        Path textPdf = dir.resolve(base + "-text.pdf");
        try {
            int dpi = dpiOf(src, dir, base, page);
            run(dir, base, List.of("ddjvu", "-format=pnm", "-page=" + page,
                    src.toString(), img.toString()));
            List<String> cmd = new ArrayList<>(List.of("ddjvu", "-format=pdf", "-page=" + page));
            if (!isBitonal(img)) {
                cmd.add("-quality=60");
                cmd.add("-scale=" + Math.min(dpi, colorDpi));
            }
            cmd.add(src.toString());
            cmd.add(imagePdf.toString());
            run(dir, base, cmd);

            boolean text = false;
            try {
                run(dir, base, List.of("tesseract", img.toString(), dir.resolve(base + "-text").toString(),
                        "--dpi", String.valueOf(dpi), "-l", lang, "--psm", "1",
                        "-c", "textonly_pdf=1", "pdf"));
                addText(imagePdf, textPdf);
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

    /** Put the invisible text over the page image; the page sizes can differ by a rounding. */
    private static void addText(Path imagePdf, Path textPdf) throws IOException {
        Path out = imagePdf.resolveSibling(imagePdf.getFileName() + ".tmp");
        try (PDDocument doc = Loader.loadPDF(imagePdf.toFile());
             PDDocument text = Loader.loadPDF(textPdf.toFile())) {
            PDPage page = doc.getPage(0);
            PDFormXObject form = new LayerUtility(doc).importPageAsForm(text, 0);
            PDRectangle to = page.getMediaBox();
            PDRectangle from = text.getPage(0).getMediaBox();
            if (from == null || from.getWidth() <= 0f || from.getHeight() <= 0f
                    || to == null || to.getWidth() <= 0f || to.getHeight() <= 0f) {
                throw new IOException("degenerate page box while overlaying OCR text");
            }
            try (PDPageContentStream cs = new PDPageContentStream(doc, page,
                    PDPageContentStream.AppendMode.APPEND, true, true)) {
                cs.transform(new Matrix(to.getWidth() / from.getWidth(), 0, 0,
                        to.getHeight() / from.getHeight(), to.getLowerLeftX(), to.getLowerLeftY()));
                cs.drawForm(form);
            }
            doc.save(out.toFile());
        }
        Files.move(out, imagePdf, StandardCopyOption.REPLACE_EXISTING);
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

    private static void save(byte[] pdf, String lang, Path saved) {
        Path part = saved.resolveSibling(saved.getFileName() + ".part");
        try {
            Files.createDirectories(saved.getParent());
            Files.write(part, pdf);
            Files.move(part, saved, StandardCopyOption.REPLACE_EXISTING);
            if (lang != null && !lang.isBlank()) {
                Path langFile = saved.resolveSibling("ocr_lang.txt");
                Files.writeString(langFile, lang, StandardCharsets.UTF_8);
            }
        } catch (IOException e) {
            LOG.warnf("Cannot keep the converted PDF for a retry (%s): %s", saved, e.getMessage());
        }
    }

    private static String readSavedLang(Path saved) {
        Path langFile = saved.resolveSibling("ocr_lang.txt");
        if (!Files.isRegularFile(langFile)) {
            return null;
        }
        try {
            String s = Files.readString(langFile, StandardCharsets.UTF_8).trim();
            return s.isEmpty() ? null : s;
        } catch (IOException e) {
            return null;
        }
    }

    // --- processes ----------------------------------------------------------

    private synchronized ExecutorService pool() {
        if (pool == null) {
            pool = Executors.newFixedThreadPool(Math.max(1, ocrThreads),
                    Thread.ofPlatform().daemon().name("djvu-ocr-", 0).factory());
        }
        return pool;
    }

    /** Results in task order. The first failure cancels and awaits all started tasks before returning. */
    <T> List<T> runAll(List<Callable<T>> tasks) throws IOException, InterruptedException {
        List<Future<T>> futures = new ArrayList<>(tasks.size());
        final Object runLock = new Object();
        final boolean[] state = new boolean[1]; // state[0] = cancelled
        final int[] running = new int[1];
        boolean ok = false;
        try {
            for (Callable<T> t : tasks) {
                futures.add(pool().submit(() -> {
                    synchronized (runLock) {
                        if (state[0]) {
                            return null;
                        }
                        running[0]++;
                    }
                    try {
                        return t.call();
                    } finally {
                        synchronized (runLock) {
                            running[0]--;
                            if (running[0] == 0) {
                                runLock.notifyAll();
                            }
                        }
                    }
                }));
            }
            List<T> out = new ArrayList<>(tasks.size());
            for (Future<T> f : futures) {
                out.add(f.get());
            }
            ok = true;
            return out;
        } catch (ExecutionException e) {
            if (e.getCause() instanceof IOException io) {
                throw io;
            }
            if (e.getCause() instanceof InterruptedException) {   // the pool stops
                throw new InterruptedException("DjVu conversion stopped");
            }
            throw new IOException(e.getCause());
        } finally {
            if (!ok) {
                synchronized (runLock) {
                    state[0] = true;
                }
                futures.forEach(f -> f.cancel(true));
                boolean interrupted = false;
                synchronized (runLock) {
                    while (running[0] > 0) {
                        try {
                            runLock.wait();
                        } catch (InterruptedException e) {
                            interrupted = true;
                        }
                    }
                }
                if (interrupted) {
                    Thread.currentThread().interrupt();
                }
            }
        }
    }

    /**
     * Run one tool at low CPU priority and return its stdout. Output goes to
     * files, so a full pipe cannot block the process. Arguments are never
     * parsed by a shell, and all file names are names that this class makes.
     */
    private String run(Path dir, String base, List<String> command) throws IOException, InterruptedException {
        List<String> full = new ArrayList<>();
        if (onPath("nice")) {
            full.addAll(List.of("nice", "-n", "10"));
        }
        full.addAll(command);
        Path out = dir.resolve(base + ".out");
        Path err = dir.resolve(base + ".err");
        ProcessBuilder pb = new ProcessBuilder(full)
                .redirectOutput(out.toFile()).redirectError(err.toFile());
        pb.environment().put("OMP_THREAD_LIMIT", "1");   // one page = one CPU
        Process p = pb.start();
        try {
            p.getOutputStream().close();
            if (!p.waitFor(pageTimeoutSeconds, TimeUnit.SECONDS)) {
                throw new IOException(command.get(0) + " took more than " + pageTimeoutSeconds + " s");
            }
            if (p.exitValue() != 0) {
                String msg = Files.readString(err, StandardCharsets.ISO_8859_1).strip();
                throw new IOException(command.get(0) + " exit " + p.exitValue() + ": "
                        + msg.substring(Math.max(0, msg.length() - 200)));
            }
            return new String(Files.readAllBytes(out), StandardCharsets.UTF_8);
        } finally {
            if (p.isAlive()) {
                p.destroyForcibly();
            }
            Files.deleteIfExists(out);
            Files.deleteIfExists(err);
        }
    }

    private static boolean onPath(String tool) {
        String path = System.getenv("PATH");
        return path != null && Stream.of(path.split(":"))
                .anyMatch(d -> !d.isEmpty() && Files.isExecutable(Path.of(d, tool)));
    }

    private static void deleteTree(Path dir) {
        if (dir == null) {
            return;
        }
        try (Stream<Path> walk = Files.walk(dir)) {
            walk.sorted(Comparator.reverseOrder()).forEach(p -> {
                try {
                    Files.deleteIfExists(p);
                } catch (IOException ignored) {
                }
            });
        } catch (IOException | java.io.UncheckedIOException ignored) {
        }
    }
}
