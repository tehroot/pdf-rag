package org.hayden.ingest;

import jakarta.annotation.PreDestroy;
import jakarta.inject.Singleton;
import org.apache.pdfbox.Loader;
import org.apache.pdfbox.multipdf.LayerUtility;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.pdmodel.PDPageContentStream;
import org.apache.pdfbox.pdmodel.common.PDRectangle;
import org.apache.pdfbox.pdmodel.graphics.form.PDFormXObject;
import org.apache.pdfbox.util.Matrix;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/**
 * The one OCR step of the ingest: Tesseract processes on a pool shared by all
 * ingest workers, the language choice, and the invisible text layer.
 * {@link DjvuConverter} and {@link ScannedPdfOcr} use it. See docs/components/ocr.md.
 */
@Singleton
public class OcrEngine {

    private static final Logger LOG = Logger.getLogger(OcrEngine.class);

    static final String AUTO = "auto";
    private static final String CYRILLIC_LANG = "rus";
    private static final String LATIN_LANG = "eng";
    private static final String MIXED_LANG = "rus+eng";
    /** Share of Cyrillic letters: below the first value Latin, from the second value Cyrillic. */
    private static final double MIXED_FROM = 0.25;
    private static final double CYRILLIC_FROM = 0.60;
    private static final int SAMPLE_PAGES = 12;
    /** A sample with fewer letters says nothing about the language. */
    private static final int MIN_LETTERS = 20;

    /** OCR processes at the same time, over all documents. */
    @ConfigProperty(name = "ingest.ocr.threads", defaultValue = "16")
    int threads = 16;

    /** {@value #AUTO}, or a fixed Tesseract language list such as {@code rus+eng}. */
    @ConfigProperty(name = "ingest.ocr.lang", defaultValue = AUTO)
    String lang = AUTO;

    @ConfigProperty(name = "ingest.ocr.page-timeout-seconds", defaultValue = "240")
    long pageTimeoutSeconds = 240;

    private ExecutorService pool;   // created on first use; guarded by this
    private Set<String> installed;  // Tesseract languages; guarded by this

    /** Reads one page with both alphabets; an unreadable page gives "". */
    interface PageSampler {
        String read(int page) throws IOException, InterruptedException;
    }

    /** The language of each page. {@code label} is the language of the document for the payload. */
    record LangPlan(String label, Map<Integer, String> perPage) {
        String forPage(int page) {
            return perPage.getOrDefault(page, label);
        }
    }

    @PreDestroy
    synchronized void stop() {
        if (pool != null) {
            pool.shutdownNow();
        }
    }

    // --- language -----------------------------------------------------------

    /**
     * Choose the language from sample pages: OCR with both alphabets, then count
     * the letters. Tesseract's own script detection was wrong on 1 of 12 Soviet
     * documents, this on none (2026-12-31). When the samples disagree (a
     * translation bound with its original), every page gets its own language.
     * {@code rus+eng} is for mixed pages only: on a poor Russian scan it read
     * 13 % of the Russian words as Latin nonsense, and on an English text it
     * gives wrong Cyrillic letters.
     */
    LangPlan planLanguages(List<Integer> pages, PageSampler sampler) throws IOException, InterruptedException {
        if (!AUTO.equalsIgnoreCase(lang.trim())) {
            return new LangPlan(lang.trim(), Map.of());
        }
        if (!installed().contains(CYRILLIC_LANG)) {
            return new LangPlan(LATIN_LANG, Map.of());
        }
        Set<Integer> sample = new LinkedHashSet<>();
        for (int k = 0; k < SAMPLE_PAGES; k++) {
            sample.add(pages.get((int) ((2L * k + 1) * pages.size() / (2L * SAMPLE_PAGES))));
        }
        Map<Integer, String> texts = readAll(new ArrayList<>(sample), sampler);
        Set<String> langs = langsOf(texts).values().stream().collect(Collectors.toSet());
        if (langs.size() == 1) {
            return new LangPlan(langs.iterator().next(), Map.of());
        }
        // Only classify every page individually when the samples show both pure alphabets
        // (e.g. a translation bound with its original). A single diagram/formula page that
        // scores rus+eng inside an otherwise Russian (or English) book must not double-OCR
        // the entire document.
        if (!langs.contains(CYRILLIC_LANG) || !langs.contains(LATIN_LANG)) {
            return new LangPlan(langFor(String.join("\n", texts.values())), Map.of());
        }
        List<Integer> rest = pages.stream().filter(p -> !sample.contains(p)).toList();
        texts.putAll(readAll(rest, sampler));
        return new LangPlan(MIXED_LANG, langsOf(texts));
    }

    private Map<Integer, String> readAll(List<Integer> pages, PageSampler sampler)
            throws IOException, InterruptedException {
        List<Callable<String>> tasks = new ArrayList<>(pages.size());
        for (int page : pages) {
            tasks.add(() -> sampler.read(page));
        }
        List<String> out = runAll(tasks);
        Map<Integer, String> texts = new LinkedHashMap<>();
        for (int i = 0; i < pages.size(); i++) {
            texts.put(pages.get(i), out.get(i));
        }
        return texts;
    }

    private static Map<Integer, String> langsOf(Map<Integer, String> texts) {
        Map<Integer, String> langs = new LinkedHashMap<>();
        texts.forEach((page, text) -> {
            if (text.codePoints().filter(Character::isLetter).limit(MIN_LETTERS).count() == MIN_LETTERS) {
                langs.put(page, langFor(text));
            }
        });
        return langs;
    }

    static String langFor(String text) {
        long cyrillic = text.chars().filter(c -> c >= 0x0400 && c <= 0x04FF).count();
        long latin = text.chars().filter(c -> (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z')).count();
        long all = cyrillic + latin;
        double share = all == 0 ? MIXED_FROM : (double) cyrillic / all;
        return share < MIXED_FROM ? LATIN_LANG : share < CYRILLIC_FROM ? MIXED_LANG : CYRILLIC_LANG;
    }

    private synchronized Set<String> installed() throws IOException, InterruptedException {
        if (installed == null) {
            Path dir = Files.createTempDirectory("ocr-langs-");
            try {
                installed = run(dir, "langs", List.of("tesseract", "--list-langs")).lines()
                        .map(String::strip).collect(Collectors.toSet());
            } finally {
                deleteTree(dir);
            }
        }
        return installed;
    }

    // --- one page -----------------------------------------------------------

    /** Plain text of an image with both alphabets, for the language choice. */
    String plainText(Path dir, String base, Path image, int dpi) throws IOException, InterruptedException {
        return run(dir, base, List.of("tesseract", image.toString(), "stdout",
                "--dpi", String.valueOf(dpi), "-l", MIXED_LANG));
    }

    /** OCR of an image into {@code textPdf}: a PDF page with only invisible text. */
    void textLayer(Path dir, String base, Path image, int dpi, String pageLang, Path textPdf)
            throws IOException, InterruptedException {
        String name = textPdf.toString();
        run(dir, base, List.of("tesseract", image.toString(), name.substring(0, name.length() - ".pdf".length()),
                "--dpi", String.valueOf(dpi), "-l", pageLang, "--psm", "1",
                "-c", "textonly_pdf=1", "pdf"));
    }

    /** Put the invisible text over the page image; the page sizes can differ by a rounding. */
    static void addText(Path imagePdf, Path textPdf) throws IOException {
        Path out = imagePdf.resolveSibling(imagePdf.getFileName() + ".tmp");
        try (PDDocument doc = Loader.loadPDF(imagePdf.toFile());
             PDDocument text = Loader.loadPDF(textPdf.toFile())) {
            overlay(doc, doc.getPage(0), text);
            doc.save(out.toFile());
        }
        Files.move(out, imagePdf, StandardCopyOption.REPLACE_EXISTING);
    }

    /**
     * Draw the text page over {@code page}. The text page has the size of the page
     * as displayed (crop box, rotated), so the rotation is undone here.
     */
    static void overlay(PDDocument doc, PDPage page, PDDocument text) throws IOException {
        PDRectangle to = page.getCropBox();
        PDRectangle from = text.getPage(0).getMediaBox();
        if (from == null || from.getWidth() <= 0f || from.getHeight() <= 0f
                || to == null || to.getWidth() <= 0f || to.getHeight() <= 0f) {
            throw new IOException("degenerate page box while overlaying OCR text");
        }
        float w = to.getWidth();
        float h = to.getHeight();
        float x = to.getLowerLeftX();
        float y = to.getLowerLeftY();
        int rotation = Math.floorMod(page.getRotation(), 360);
        boolean turned = rotation == 90 || rotation == 270;
        float sx = (turned ? h : w) / from.getWidth();
        float sy = (turned ? w : h) / from.getHeight();
        Matrix place = switch (rotation) {
            case 90 -> new Matrix(0, sx, -sy, 0, x + w, y);
            case 180 -> new Matrix(-sx, 0, 0, -sy, x + w, y + h);
            case 270 -> new Matrix(0, -sx, sy, 0, x, y + h);
            default -> new Matrix(sx, 0, 0, sy, x, y);
        };
        PDFormXObject form = new LayerUtility(doc).importPageAsForm(text, 0);
        try (PDPageContentStream cs = new PDPageContentStream(doc, page,
                PDPageContentStream.AppendMode.APPEND, true, true)) {
            cs.transform(place);
            cs.drawForm(form);
        }
    }

    // --- kept for a retry ----------------------------------------------------

    static void save(byte[] pdf, String lang, Path saved) {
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

    static String readSavedLang(Path saved) {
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
            pool = Executors.newFixedThreadPool(Math.max(1, threads),
                    Thread.ofPlatform().daemon().name("ocr-", 0).factory());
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
                throw new InterruptedException("OCR stopped");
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
    String run(Path dir, String base, List<String> command) throws IOException, InterruptedException {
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

    static boolean onPath(String tool) {
        String path = System.getenv("PATH");
        return path != null && Stream.of(path.split(":"))
                .anyMatch(d -> !d.isEmpty() && Files.isExecutable(Path.of(d, tool)));
    }

    static void deleteTree(Path dir) {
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

    static void deleteQuietly(Path file) {
        try {
            Files.deleteIfExists(file);
        } catch (IOException ignored) {
        }
    }
}
