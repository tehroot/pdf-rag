package org.hayden.backend.qdrant;

import jakarta.enterprise.context.ApplicationScoped;
import org.apache.pdfbox.Loader;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.rendering.ImageType;
import org.apache.pdfbox.rendering.PDFRenderer;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.ingest.FetchedFile;
import org.hayden.ingest.IngestException;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;

/**
 * Renders PDF pages to PNG byte arrays via PDFBox's {@link PDFRenderer}. Used
 * by {@link ColPaliPipeline} to produce the page images that the ColPali
 * sidecar embeds and that the {@code inspect_page} tool returns.
 *
 * <p>Two render parameters control quality and file size:
 * <ul>
 *   <li>{@code ingest.colpali.render-dpi} (default 150) — higher = better visual
 *       fidelity for ColPali, larger PNGs. 150 is a reasonable starting point
 *       for screen-readable documents; 200-300 for fine-detail technical drawings.
 *   <li>{@code ingest.colpali.render-image-type} (default {@code RGB}) — passed
 *       to PDFBox as {@link ImageType}. Use {@code RGB} for color docs and
 *       {@code GRAY} for storage savings on text-only scans.
 * </ul>
 *
 * <p>Non-PDF inputs throw {@link IngestException}. The visual pipeline is
 * intentionally PDF-only in v1; other formats stay on the text-only path.
 */
@ApplicationScoped
public class PageRasterizer {

    @ConfigProperty(name = "ingest.colpali.render-dpi", defaultValue = "150")
    int dpi;

    @ConfigProperty(name = "ingest.colpali.render-image-type", defaultValue = "RGB")
    String imageType;

    /**
     * Render every page of the input PDF to a PNG. Returns the rendered bytes
     * in page order (1-indexed in the returned {@link RenderedPage#pageNumber()}).
     */
    public List<RenderedPage> renderAll(FetchedFile file) {
        try (OpenPdf pdf = open(file)) {
            return pdf.render(1, pdf.pageCount());
        }
    }

    /**
     * Open a PDF to render it in page ranges. The document is parsed once and stays
     * open between ranges, so the caller holds the PNGs of one range only. Not thread
     * safe; close it when the last range is done.
     */
    public OpenPdf open(FetchedFile file) {
        if (!isPdf(file)) {
            throw new IngestException("PageRasterizer only supports PDFs; got "
                    + file.contentType() + " for " + file.filename());
        }
        ImageType type = parseImageType(imageType);
        PDDocument doc;
        try {
            doc = Loader.loadPDF(file.content());
        } catch (IOException e) {
            throw new IngestException("Failed to rasterize PDF " + file.filename(), e);
        }
        OpenPdf pdf = new OpenPdf(doc, file.filename(), dpi, type);
        if (pdf.pageCount() == 0) {
            pdf.close();
            throw new IngestException("PDF " + file.filename() + " has 0 pages");
        }
        return pdf;
    }

    /** An open PDF; see {@link #open(FetchedFile)}. */
    public static final class OpenPdf implements AutoCloseable {
        private final PDDocument doc;
        private final PDFRenderer renderer;
        private final String filename;
        private final int dpi;
        private final ImageType type;

        private OpenPdf(PDDocument doc, String filename, int dpi, ImageType type) {
            this.doc = doc;
            this.renderer = new PDFRenderer(doc);
            this.filename = filename;
            this.dpi = dpi;
            this.type = type;
        }

        public int pageCount() {
            return doc.getNumberOfPages();
        }

        /** Render pages {@code first} to {@code last}, 1-indexed, both included. */
        public List<RenderedPage> render(int first, int last) {
            if (first < 1 || last < first || last > pageCount()) {
                throw new IngestException("Page range " + first + "-" + last + " is not in PDF "
                        + filename + " (" + pageCount() + " pages)");
            }
            List<RenderedPage> out = new ArrayList<>(last - first + 1);
            try {
                for (int n = first; n <= last; n++) {
                    BufferedImage image = renderer.renderImageWithDPI(n - 1, dpi, type);
                    double inkFraction = NuisancePageFilter.computeInkFraction(image);
                    byte[] png = encodePng(image, filename, n);
                    out.add(new RenderedPage(n, image.getWidth(), image.getHeight(), png, inkFraction));
                }
            } catch (IOException e) {
                throw new IngestException("Failed to rasterize PDF " + filename, e);
            }
            return out;
        }

        @Override
        public void close() {
            try {
                doc.close();
            } catch (IOException e) {
                throw new IngestException("Failed to close PDF " + filename, e);
            }
        }
    }

    /**
     * Render a single page (1-indexed) of the input PDF to a PNG. Used by the
     * {@code inspect_page} tool to re-render on demand if the stored image is
     * missing, and as a convenience for tests.
     */
    public RenderedPage renderPage(FetchedFile file, int pageNumber) {
        if (!isPdf(file)) {
            throw new IngestException("PageRasterizer only supports PDFs; got "
                    + file.contentType() + " for " + file.filename());
        }
        if (pageNumber < 1) {
            throw new IngestException("page_number must be >= 1, got " + pageNumber);
        }
        try (PDDocument doc = Loader.loadPDF(file.content())) {
            int pageCount = doc.getNumberOfPages();
            if (pageNumber > pageCount) {
                throw new IngestException("PDF " + file.filename() + " has " + pageCount
                        + " pages; requested " + pageNumber);
            }
            PDFRenderer renderer = new PDFRenderer(doc);
            ImageType type = parseImageType(imageType);
            BufferedImage image = renderer.renderImageWithDPI(pageNumber - 1, dpi, type);
            double inkFraction = NuisancePageFilter.computeInkFraction(image);
            byte[] png = encodePng(image, file.filename(), pageNumber);
            return new RenderedPage(pageNumber, image.getWidth(), image.getHeight(), png, inkFraction);
        } catch (IOException e) {
            throw new IngestException("Failed to rasterize page " + pageNumber
                    + " of PDF " + file.filename(), e);
        }
    }

    private static byte[] encodePng(BufferedImage image, String filename, int pageNumber) {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        try {
            boolean ok = ImageIO.write(image, "png", baos);
            if (!ok) {
                throw new IngestException("No PNG writer available for page " + pageNumber
                        + " of " + filename);
            }
        } catch (IOException e) {
            throw new IngestException("Failed to encode PNG for page " + pageNumber
                    + " of " + filename, e);
        }
        return baos.toByteArray();
    }

    private static ImageType parseImageType(String raw) {
        try {
            return ImageType.valueOf(raw.toUpperCase());
        } catch (IllegalArgumentException e) {
            throw new IngestException("Unknown ingest.colpali.render-image-type='" + raw
                    + "' (expected RGB | ARGB | BGR | BINARY | GRAY)");
        }
    }

    private static boolean isPdf(FetchedFile file) {
        if (file.contentType() != null
                && file.contentType().toLowerCase().contains("pdf")) {
            return true;
        }
        return file.filename() != null
                && file.filename().toLowerCase().endsWith(".pdf");
    }

    /** A rendered page: PNG bytes plus dimensions, page number, and interior ink fraction. */
    public record RenderedPage(int pageNumber, int width, int height, byte[] pngBytes, double inkFraction) {
        public RenderedPage(int pageNumber, int width, int height, byte[] pngBytes) {
            this(pageNumber, width, height, pngBytes, 1.0);
        }
    }
}
