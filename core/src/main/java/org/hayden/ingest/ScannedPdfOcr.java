package org.hayden.ingest;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.apache.pdfbox.Loader;
import org.apache.pdfbox.contentstream.PDFStreamEngine;
import org.apache.pdfbox.contentstream.operator.Operator;
import org.apache.pdfbox.contentstream.operator.state.Concatenate;
import org.apache.pdfbox.contentstream.operator.state.Restore;
import org.apache.pdfbox.contentstream.operator.state.Save;
import org.apache.pdfbox.contentstream.operator.text.SetTextRenderingMode;
import org.apache.pdfbox.cos.COSBase;
import org.apache.pdfbox.cos.COSName;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.pdmodel.common.PDRectangle;
import org.apache.pdfbox.pdmodel.graphics.PDXObject;
import org.apache.pdfbox.pdmodel.graphics.form.PDFormXObject;
import org.apache.pdfbox.pdmodel.graphics.image.PDImageXObject;
import org.apache.pdfbox.rendering.ImageType;
import org.apache.pdfbox.rendering.PDFRenderer;
import org.apache.pdfbox.pdmodel.graphics.state.RenderingMode;
import org.apache.pdfbox.text.PDFTextStripper;
import org.apache.pdfbox.text.TextPosition;
import org.apache.pdfbox.util.Matrix;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Adds an OCR text layer to the scanned pages of a PDF. A scanned page is a
 * page where images cover at least {@code ingest.pdf-ocr.min-image-share} of
 * the page and the text layer has fewer than {@code ingest.pdf-ocr.min-chars}
 * characters (a release stamp is not a text layer). Invisible text shows that an
 * earlier OCR read the page. OCR starts only when at least
 * {@code ingest.pdf-ocr.min-missing-share} of all pages are such pages: fewer are
 * the blank pages and photographs of a document that has text. All other pages,
 * and all page images, stay as they are.
 *
 * <p>Needs {@code tesseract} on the PATH. Without it, a scanned PDF gets page
 * images and no text, as before this class. See docs/components/ocr.md.
 */
@ApplicationScoped
public class ScannedPdfOcr {

    private static final Logger LOG = Logger.getLogger(ScannedPdfOcr.class);
    private static final int OCR_DPI = 300;
    private static final int SAMPLE_DPI = 200;
    /** A very large page (a folded drawing) is rendered at a lower resolution. */
    private static final double MAX_PIXELS = 40_000_000;

    static {
        // Avoid writing temporary disk cache files on every page PNG encode.
        ImageIO.setUseCache(false);
    }

    @ConfigProperty(name = "ingest.pdf-ocr.enabled", defaultValue = "true")
    boolean enabled = true;

    @ConfigProperty(name = "ingest.pdf-ocr.min-chars", defaultValue = "150")
    int minChars = 150;

    @ConfigProperty(name = "ingest.pdf-ocr.min-image-share", defaultValue = "0.5")
    double minImageShare = 0.5;

    /** OCR starts when at least this share of all pages are scanned pages without text. */
    @ConfigProperty(name = "ingest.pdf-ocr.min-missing-share", defaultValue = "0.2")
    double minMissingShare = 0.2;

    @ConfigProperty(name = "ingest.pdf-ocr.max-pages", defaultValue = "5000")
    int maxPages = 5000;

    /** Maximum size of the PDF with the text layer, in bytes. */
    @ConfigProperty(name = "ingest.pdf-ocr.max-output-bytes", defaultValue = "419430400")
    long maxOutputBytes = 419_430_400L;

    @Inject
    OcrEngine ocr = new OcrEngine();

    private final AtomicBoolean warned = new AtomicBoolean();

    /** True when this server can do OCR and the PDF has a scanned page. Never throws. */
    public boolean needed(FetchedFile file) {
        if (!enabled) {
            return false;
        }
        if (!OcrEngine.onPath("tesseract")) {
            if (warned.compareAndSet(false, true)) {
                LOG.warn("No 'tesseract' on the PATH: scanned PDFs get page images and no text");
            }
            return false;
        }
        try (PDDocument doc = Loader.loadPDF(file.content())) {
            return doc.getNumberOfPages() <= maxPages && !scannedPages(doc, true).isEmpty();
        } catch (IOException | RuntimeException e) {
            LOG.debugf("Cannot look for scanned pages in %s: %s", file.filename(), e.getMessage());
            return false;   // the normal path reports an unreadable PDF
        }
    }

    /**
     * The PDF with a text layer on its scanned pages, or the unchanged file when
     * it has none. {@code saved} works as in {@link DjvuConverter#convert}.
     */
    public DjvuConverter.Converted addTextLayer(FetchedFile file, Path saved) {
        if (!enabled) {
            return new DjvuConverter.Converted(file, Map.of());
        }
        if (!OcrEngine.onPath("tesseract")) {
            if (warned.compareAndSet(false, true)) {
                LOG.warn("No 'tesseract' on the PATH: scanned PDFs get page images and no text");
            }
            return new DjvuConverter.Converted(file, Map.of());
        }
        long t0 = System.nanoTime();
        Path dir = null;
        try {
            List<Integer> scanned;
            int pages;
            String layer;
            try (PDDocument doc = Loader.loadPDF(file.content())) {
                pages = doc.getNumberOfPages();
                if (pages > maxPages) {
                    return new DjvuConverter.Converted(file, Map.of());
                }
                scanned = scannedPages(doc, false);
                if (scanned.isEmpty()) {
                    return new DjvuConverter.Converted(file, Map.of());
                }
                layer = hasOwnText(doc, new HashSet<>(scanned)) ? "mixed" : "tesseract";
            }
            if (saved != null && Files.isRegularFile(saved)) {
                long size = Files.size(saved);
                if (maxOutputBytes > 0 && size > maxOutputBytes) {
                    throw new IOException("cached OCR PDF is " + size
                            + " bytes (exceeds ingest.pdf-ocr.max-output-bytes=" + maxOutputBytes + ")");
                }
                LOG.infof("OCR %s: using the PDF of an earlier attempt", file.filename());
                return result(file, Files.readAllBytes(saved), layer, OcrEngine.readSavedLang(saved));
            }
            dir = Files.createTempDirectory("pdfocr-");
            Path work = dir;
            Path src = dir.resolve("in.pdf");
            Files.write(src, file.content());

            OcrEngine.LangPlan plan = ocr.planLanguages(scanned, page -> sampleText(src, work, page));
            List<Callable<Path>> tasks = new ArrayList<>(scanned.size());
            for (int page : scanned) {
                tasks.add(() -> ocrPage(src, work, page, plan.forPage(page)));
            }
            List<Path> texts = ocr.runAll(tasks);

            byte[] pdf = merge(file, scanned, texts, dir);
            if (saved != null) {
                OcrEngine.save(pdf, plan.label(), saved);
            }
            LOG.infof("OCR %s: %d of %d pages, lang=%s, %d KB -> %d KB in %d ms", file.filename(),
                    scanned.size(), pages, plan.label(), file.sizeBytes() / 1024, pdf.length / 1024,
                    (System.nanoTime() - t0) / 1_000_000);
            return result(file, pdf, layer, plan.label());
        } catch (IOException e) {
            throw new IngestException("OCR of " + file.filename() + " failed: " + e.getMessage(), e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IngestException("Interrupted during the OCR of " + file.filename(), e);
        } finally {
            OcrEngine.deleteTree(dir);
        }
    }

    private static DjvuConverter.Converted result(FetchedFile file, byte[] pdf, String layer, String lang) {
        Map<String, Object> meta = new LinkedHashMap<>();
        meta.put("text_layer", layer);
        if (lang != null) {
            meta.put("ocr_lang", lang);
        }
        return new DjvuConverter.Converted(new FetchedFile(file.filename(), "application/pdf", pdf), meta);
    }

    // --- which pages --------------------------------------------------------

    /**
     * The scanned pages without text. Empty when they are only a small share of the
     * document: then it is typed or went through OCR before, and these are its
     * blank pages and photographs.
     */
    private List<Integer> scannedPages(PDDocument doc, boolean stopEarly) {
        int total = doc.getNumberOfPages();
        if (total <= 0) {
            return List.of();
        }
        double threshold = minMissingShare * total;
        List<Integer> out = new ArrayList<>();
        for (int i = 1; i <= total; i++) {
            if (stopEarly && out.size() + (total - i + 1) < threshold) {
                return List.of();
            }
            try {
                if (imageShare(doc.getPage(i - 1)) < minImageShare) {
                    continue;   // the cheap test first: no text is read on a normal page
                }
                PageTextCheck text = new PageTextCheck(i);
                text.getText(doc);
                if (text.visible < minChars && !text.ocrLayer) {
                    out.add(i);
                    if (stopEarly && out.size() >= threshold) {
                        return out;
                    }
                }
            } catch (IOException | RuntimeException e) {
                LOG.debugf("Cannot examine page %d: %s", i, e.getMessage());   // must not stop the document
            }
        }
        return out.size() < threshold ? List.of() : out;
    }

    /** True when a page outside {@code scanned} has a text of its own. */
    private boolean hasOwnText(PDDocument doc, Set<Integer> scanned) {
        for (int i = 1; i <= doc.getNumberOfPages(); i++) {
            if (!scanned.contains(i)) {
                try {
                    PageTextCheck text = new PageTextCheck(i);
                    text.getText(doc);
                    if (text.visible >= minChars || text.ocrLayer) {
                        return true;
                    }
                } catch (IOException | RuntimeException e) {
                    LOG.debugf("Cannot examine non-scanned page %d: %s", i, e.getMessage());
                }
            }
        }
        return false;
    }

    /** Counts the characters of one page and looks for the invisible text of an earlier OCR. */
    private static final class PageTextCheck extends PDFTextStripper {
        int visible;
        boolean ocrLayer;

        PageTextCheck(int page) {
            addOperator(new SetTextRenderingMode(this));
            setStartPage(page);
            setEndPage(page);
        }

        @Override
        protected void processTextPosition(TextPosition t) {
            String unicode = t.getUnicode();
            if (unicode != null && !unicode.isBlank()) {
                if (getGraphicsState().getTextState().getRenderingMode() == RenderingMode.NEITHER) {
                    ocrLayer = true;
                } else {
                    visible++;
                }
            }
            // No call of super: the text itself is not necessary here.
        }
    }

    /** Sum of the image areas as a share of the page: a scan can be cut in strips. */
    private static double imageShare(PDPage page) throws IOException {
        PDRectangle box = page.getCropBox();
        double area = (double) box.getWidth() * box.getHeight();
        if (area <= 0 || !page.hasContents()) {
            return 0;
        }
        ImageArea images = new ImageArea();
        images.processPage(page);
        return images.area / area;
    }

    /** Adds up the areas of the images of a page; decodes no image. */
    private static final class ImageArea extends PDFStreamEngine {
        double area;

        ImageArea() {
            addOperator(new Concatenate(this));
            addOperator(new Save(this));
            addOperator(new Restore(this));
        }

        @Override
        protected void processOperator(Operator op, List<COSBase> operands) throws IOException {
            if (op.getName().equals("BI")) {
                addImage();
            } else if (op.getName().equals("Do")) {
                if (!operands.isEmpty() && operands.get(0) instanceof COSName name && getResources() != null) {
                    PDXObject x = getResources().getXObject(name);
                    if (x instanceof PDImageXObject) {
                        addImage();
                    } else if (x instanceof PDFormXObject form) {
                        increaseLevel();
                        try {
                            if (getLevel() <= 20) {
                                showForm(form);
                            }
                        } finally {
                            decreaseLevel();
                        }
                    }
                }
            } else {
                super.processOperator(op, operands);
            }
        }

        private void addImage() {
            Matrix m = getGraphicsState().getCurrentTransformationMatrix();
            area += Math.abs(m.getScaleX() * m.getScaleY() - m.getShearX() * m.getShearY());
        }
    }

    // --- one page -----------------------------------------------------------

    private String sampleText(Path src, Path dir, int page) throws InterruptedException {
        String base = "detect-" + page;
        Path img = dir.resolve(base + ".png");
        try {
            return ocr.plainText(dir, base, img, render(src, page, SAMPLE_DPI, img));
        } catch (IOException e) {
            return "";   // ocrPage reports it
        } finally {
            OcrEngine.deleteQuietly(img);
        }
    }

    /** Null when the OCR of this page fails: the page keeps its image and has no text. */
    private Path ocrPage(Path src, Path dir, int page, String lang) throws InterruptedException {
        String base = String.format(Locale.ROOT, "%05d", page);
        Path img = dir.resolve(base + ".png");
        Path text = dir.resolve(base + "-text.pdf");
        try {
            int dpi = render(src, page, OCR_DPI, img);
            ocr.textLayer(dir, base, img, dpi, lang, text);
            return text;
        } catch (IOException e) {
            LOG.debugf("OCR of page %d failed: %s", page, e.getMessage());
            return null;
        } finally {
            OcrEngine.deleteQuietly(img);
        }
    }

    /** PDFBox documents are not thread-safe, so each task opens its own. Returns the resolution. */
    private static int render(Path src, int page, int dpi, Path img) throws IOException {
        try (PDDocument doc = Loader.loadPDF(src.toFile())) {
            PDRectangle box = doc.getPage(page - 1).getCropBox();
            double pixels = box.getWidth() / 72.0 * box.getHeight() / 72.0 * dpi * dpi;
            int use = pixels <= MAX_PIXELS ? dpi
                    : Math.max(72, (int) (dpi * Math.sqrt(MAX_PIXELS / pixels)));
            PDFRenderer renderer = new PDFRenderer(doc);
            renderer.setSubsamplingAllowed(true);
            BufferedImage image = renderer.renderImageWithDPI(page - 1, use, ImageType.GRAY);
            if (!ImageIO.write(image, "png", img.toFile())) {
                throw new IOException("no PNG writer");
            }
            return use;
        } catch (RuntimeException e) {
            throw new IOException("cannot render page " + page + ": " + e.getMessage(), e);
        }
    }

    private byte[] merge(FetchedFile file, List<Integer> scanned, List<Path> texts, Path dir) throws IOException {
        List<Integer> failed = new ArrayList<>();
        Path out = dir.resolve("out.pdf");
        try (PDDocument doc = Loader.loadPDF(file.content())) {
            for (int i = 0; i < scanned.size(); i++) {
                Path text = texts.get(i);
                if (text == null) {
                    failed.add(scanned.get(i));
                    continue;
                }
                try (PDDocument layer = Loader.loadPDF(text.toFile())) {
                    OcrEngine.overlay(doc, doc.getPage(scanned.get(i) - 1), layer);
                }
            }
            if (failed.size() == scanned.size()) {
                throw new IOException("the OCR failed on all " + failed.size() + " scanned pages");
            }
            if (doc.isEncrypted()) {
                doc.setAllSecurityToBeRemoved(true);   // it opened without a password
            }
            doc.save(out.toFile());
        }
        if (!failed.isEmpty()) {
            LOG.warnf("OCR %s: failed on page(s) %s; they have an image and no text", file.filename(), failed);
        }
        long size = Files.size(out);
        if (maxOutputBytes > 0 && size > maxOutputBytes) {
            throw new IOException("the PDF with text is " + size
                    + " bytes (exceeds ingest.pdf-ocr.max-output-bytes=" + maxOutputBytes + ")");
        }
        return Files.readAllBytes(out);
    }
}
