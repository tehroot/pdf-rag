package org.hayden.backend.qdrant;

import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import jakarta.enterprise.context.ApplicationScoped;
import org.apache.pdfbox.Loader;
import org.apache.pdfbox.cos.COSName;
import org.apache.pdfbox.io.RandomAccessReadBuffer;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.pdmodel.PDResources;
import org.apache.pdfbox.pdmodel.common.PDRectangle;
import org.apache.pdfbox.pdmodel.graphics.PDXObject;
import org.apache.pdfbox.pdmodel.graphics.image.PDImageXObject;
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
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.Semaphore;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.locks.Condition;
import java.util.concurrent.locks.ReentrantLock;

/**
 * Renders PDF pages to PNG byte arrays via PDFBox's {@link PDFRenderer}. Used
 * by {@link ColPaliPipeline} to produce the page images that the ColPali
 * sidecar embeds and that the {@code inspect_page} tool returns.
 *
 * <p>Render parameters:
 * <ul>
 *   <li>{@code ingest.colpali.render-dpi} (default 150) — higher = better visual
 *       fidelity for ColPali, larger PNGs.
 *   <li>{@code ingest.colpali.render-image-type} (default {@code RGB}) — passed
 *       to PDFBox as {@link ImageType}.
 *   <li>{@code ingest.colpali.render-threads} (default {@code 0}) — shared fixed
 *       render pool size across the whole service. {@code 0} = sequential render
 *       on the caller's thread (rollback behavior).
 *   <li>{@code ingest.colpali.render-per-job} (default {@code 8}) — maximum pool
 *       threads (and open {@link PDDocument} handles) used concurrently by one PDF.
 *   <li>{@code ingest.colpali.render-budget-mb} (default {@code 8192}) — shared
 *       decoded-page memory gate across all concurrent renders in the service.
 * </ul>
 *
 * <p>Non-PDF inputs throw {@link IngestException}. The visual pipeline is
 * intentionally PDF-only in v1; other formats stay on the text-only path.
 */
@ApplicationScoped
public class PageRasterizer {

    static {
        // Avoid writing temporary PNG scratch files to disk on every page encode.
        ImageIO.setUseCache(false);
    }

    @ConfigProperty(name = "ingest.colpali.render-dpi", defaultValue = "150")
    int dpi;

    @ConfigProperty(name = "ingest.colpali.render-image-type", defaultValue = "RGB")
    String imageType;

    /** Shared service-wide render pool size. 0 = sequential on caller thread (rollback). */
    @ConfigProperty(name = "ingest.colpali.render-threads", defaultValue = "0")
    int renderThreads = 0;

    /** Maximum concurrent pool threads / open PDDocument copies for a single PDF. */
    @ConfigProperty(name = "ingest.colpali.render-per-job", defaultValue = "8")
    int renderPerJob = 8;

    /** Shared decoded-image memory gate across all concurrent renders (MiB). */
    @ConfigProperty(name = "ingest.colpali.render-budget-mb", defaultValue = "8192")
    int renderBudgetMb = 8192;

    private final Object poolLock = new Object();
    private volatile ExecutorService renderPool;
    private volatile RenderMemoryGate memoryGate;
    private final AtomicInteger activeTasks = new AtomicInteger();

    @PostConstruct
    void init() {
        ImageIO.setUseCache(false);
        if (renderThreads > 0) {
            ensurePool();
        }
    }

    @PreDestroy
    public void shutdown() {
        ExecutorService pool;
        synchronized (poolLock) {
            pool = renderPool;
            renderPool = null;
            memoryGate = null;
        }
        if (pool != null) {
            pool.shutdownNow();
        }
    }

    private void ensurePool() {
        if (renderPool != null) {
            return;
        }
        synchronized (poolLock) {
            if (renderPool != null) {
                return;
            }
            int threads = Math.max(1, renderThreads);
            long budgetBytes = Math.max(1L, (long) renderBudgetMb) * 1024L * 1024L;
            AtomicInteger seq = new AtomicInteger(1);
            renderPool = Executors.newFixedThreadPool(threads, r -> {
                Thread t = new Thread(r, "pdf-render-" + seq.getAndIncrement());
                t.setDaemon(true);
                return t;
            });
            memoryGate = new RenderMemoryGate(budgetBytes);
        }
    }

    /** Number of render tasks currently executing inside the shared pool (for diagnostics/tests). */
    public int activeRenderTasks() {
        return activeTasks.get();
    }

    /** Bytes currently reserved in the shared render memory gate (for diagnostics/tests). */
    public long inUseBudgetBytes() {
        RenderMemoryGate g = memoryGate;
        return g == null ? 0L : g.inUseBytes();
    }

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
     * safe across concurrent callers on the same {@link OpenPdf}; close it when done.
     */
    public OpenPdf open(FetchedFile file) {
        if (!isPdf(file)) {
            throw new IngestException("PageRasterizer only supports PDFs; got "
                    + file.contentType() + " for " + file.filename());
        }
        ImageType type = parseImageType(imageType);
        byte[] content = file.content();
        PDDocument firstDoc = loadDocument(content, file.filename());
        int pageCount = firstDoc.getNumberOfPages();
        if (pageCount == 0) {
            closeQuietly(firstDoc);
            throw new IngestException("PDF " + file.filename() + " has 0 pages");
        }
        if (renderThreads <= 0) {
            return new OpenPdf(firstDoc, content, file.filename(), dpi, type,
                    null, null, activeTasks, 1);
        }
        ensurePool();
        int maxSlots = Math.max(1, Math.min(Math.max(1, renderPerJob), Math.min(renderThreads, pageCount)));
        return new OpenPdf(firstDoc, content, file.filename(), dpi, type,
                renderPool, memoryGate, activeTasks, maxSlots);
    }

    /** An open PDF; see {@link #open(FetchedFile)}. */
    public static final class OpenPdf implements AutoCloseable {
        private final byte[] pdfBytes;
        private final String filename;
        private final int dpi;
        private final ImageType type;
        private final int pageCount;

        // Sequential path (pool == null)
        private final PDDocument seqDoc;
        private final PDFRenderer seqRenderer;

        // Parallel path (pool != null)
        private final ExecutorService pool;
        private final RenderMemoryGate gate;
        private final AtomicInteger activeTasks;
        private final int maxSlots;
        private final BlockingQueue<DocHandle> idleHandles;
        private final List<DocHandle> allHandles;
        private final Object handleLock = new Object();
        private final AtomicBoolean closed = new AtomicBoolean(false);

        private OpenPdf(PDDocument firstDoc, byte[] pdfBytes, String filename, int dpi, ImageType type,
                        ExecutorService pool, RenderMemoryGate gate, AtomicInteger activeTasks, int maxSlots) {
            this.pdfBytes = pdfBytes;
            this.filename = filename;
            this.dpi = dpi;
            this.type = type;
            this.pageCount = firstDoc.getNumberOfPages();
            this.pool = pool;
            this.gate = gate;
            this.activeTasks = activeTasks;
            this.maxSlots = maxSlots;

            if (pool == null) {
                this.seqDoc = firstDoc;
                this.seqRenderer = new PDFRenderer(firstDoc);
                this.idleHandles = null;
                this.allHandles = null;
            } else {
                this.seqDoc = null;
                this.seqRenderer = null;
                this.idleHandles = new ArrayBlockingQueue<>(maxSlots);
                this.allHandles = new ArrayList<>(maxSlots);
                DocHandle initial = new DocHandle(firstDoc);
                this.allHandles.add(initial);
                this.idleHandles.add(initial);
            }
        }

        public int pageCount() {
            return pageCount;
        }

        /** Number of PDDocument handles currently open for this PDF (for diagnostics/tests). */
        public int openDocumentCount() {
            if (closed.get()) {
                return 0;
            }
            if (pool == null) {
                return 1;
            }
            synchronized (handleLock) {
                return allHandles.size();
            }
        }

        /** Render pages {@code first} to {@code last}, 1-indexed, both included. */
        public List<RenderedPage> render(int first, int last) {
            if (closed.get()) {
                throw new IngestException("PDF " + filename + " is already closed");
            }
            if (first < 1 || last < first || last > pageCount) {
                throw new IngestException("Page range " + first + "-" + last + " is not in PDF "
                        + filename + " (" + pageCount + " pages)");
            }
            if (pool == null) {
                return renderSequential(first, last);
            }
            return renderParallel(first, last);
        }

        private List<RenderedPage> renderSequential(int first, int last) {
            List<RenderedPage> out = new ArrayList<>(last - first + 1);
            try {
                for (int n = first; n <= last; n++) {
                    BufferedImage image = seqRenderer.renderImageWithDPI(n - 1, dpi, type);
                    double inkFraction = NuisancePageFilter.computeInkFraction(image);
                    byte[] png = encodePng(image, filename, n);
                    out.add(new RenderedPage(n, image.getWidth(), image.getHeight(), png, inkFraction));
                }
            } catch (IOException e) {
                throw new IngestException("Failed to rasterize PDF " + filename, e);
            }
            return out;
        }

        private List<RenderedPage> renderParallel(int first, int last) {
            int count = last - first + 1;
            RenderedPage[] ordered = new RenderedPage[count];
            AtomicBoolean cancelled = new AtomicBoolean(false);
            Semaphore jobSlots = new Semaphore(maxSlots);
            List<Future<?>> futures = new ArrayList<>(count);

            for (int n = first; n <= last; n++) {
                final int pageNum = n;
                final int slotIdx = n - first;
                futures.add(pool.submit(() -> {
                    if (cancelled.get()) {
                        return;
                    }
                    boolean slotAcquired = false;
                    DocHandle handle = null;
                    long reservedBytes = 0L;
                    activeTasks.incrementAndGet();
                    try {
                        jobSlots.acquire();
                        slotAcquired = true;
                        if (cancelled.get()) {
                            return;
                        }
                        handle = borrowHandle();
                        if (cancelled.get()) {
                            return;
                        }
                        long estimate = estimatePageBytes(handle.doc, pageNum - 1, dpi);
                        gate.acquire(estimate);
                        reservedBytes = estimate;
                        if (cancelled.get()) {
                            return;
                        }
                        BufferedImage image = handle.renderer.renderImageWithDPI(pageNum - 1, dpi, type);
                        double inkFraction = NuisancePageFilter.computeInkFraction(image);
                        byte[] png = encodePng(image, filename, pageNum);
                        ordered[slotIdx] = new RenderedPage(
                                pageNum, image.getWidth(), image.getHeight(), png, inkFraction);
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        if (!cancelled.get()) {
                            throw new IngestException("Interrupted while rasterizing page "
                                    + pageNum + " of PDF " + filename, e);
                        }
                    } catch (IOException e) {
                        throw new IngestException("Failed to rasterize page "
                                + pageNum + " of PDF " + filename, e);
                    } finally {
                        if (reservedBytes > 0L) {
                            gate.release(reservedBytes);
                        }
                        if (handle != null) {
                            idleHandles.offer(handle);
                        }
                        if (slotAcquired) {
                            jobSlots.release();
                        }
                        activeTasks.decrementAndGet();
                    }
                }));
            }

            RuntimeException failure = null;
            for (Future<?> f : futures) {
                try {
                    f.get();
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    if (failure == null) {
                        failure = new IngestException("Interrupted while rasterizing PDF " + filename, e);
                    }
                    cancelled.set(true);
                    cancelRemaining(futures);
                } catch (ExecutionException e) {
                    if (failure == null) {
                        Throwable cause = e.getCause();
                        failure = (cause instanceof RuntimeException re)
                                ? re
                                : new IngestException("Failed to rasterize PDF " + filename, cause);
                    }
                    cancelled.set(true);
                    cancelRemaining(futures);
                } catch (RuntimeException e) {
                    if (failure == null) {
                        failure = e;
                    }
                    cancelled.set(true);
                    cancelRemaining(futures);
                }
            }

            if (failure != null) {
                // Rule 5: ensure every already-running task for this window has exited
                // before returning so close() never races with PDFBox on a PDDocument.
                awaitAllTerminated(futures);
                throw failure;
            }
            return new ArrayList<>(Arrays.asList(ordered));
        }

        private DocHandle borrowHandle() throws InterruptedException {
            DocHandle h = idleHandles.poll();
            if (h != null) {
                return h;
            }
            synchronized (handleLock) {
                h = idleHandles.poll();
                if (h != null) {
                    return h;
                }
                if (allHandles.size() < maxSlots) {
                    PDDocument copy = loadDocument(pdfBytes, filename);
                    DocHandle created = new DocHandle(copy);
                    allHandles.add(created);
                    return created;
                }
            }
            return idleHandles.take();
        }

        private static void cancelRemaining(List<Future<?>> futures) {
            for (Future<?> f : futures) {
                f.cancel(false);
            }
        }

        private static void awaitAllTerminated(List<Future<?>> futures) {
            boolean interrupted = false;
            for (Future<?> f : futures) {
                while (true) {
                    try {
                        f.get();
                        break;
                    } catch (InterruptedException e) {
                        interrupted = true;
                    } catch (Throwable ignored) {
                        break;
                    }
                }
            }
            if (interrupted) {
                Thread.currentThread().interrupt();
            }
        }

        @Override
        public void close() {
            if (!closed.compareAndSet(false, true)) {
                return;
            }
            IOException firstErr = null;
            if (pool == null) {
                try {
                    seqDoc.close();
                } catch (IOException e) {
                    firstErr = e;
                }
            } else {
                List<DocHandle> snapshot;
                synchronized (handleLock) {
                    snapshot = new ArrayList<>(allHandles);
                    allHandles.clear();
                    idleHandles.clear();
                }
                for (DocHandle h : snapshot) {
                    try {
                        h.doc.close();
                    } catch (IOException e) {
                        if (firstErr == null) {
                            firstErr = e;
                        } else {
                            firstErr.addSuppressed(e);
                        }
                    }
                }
            }
            if (firstErr != null) {
                throw new IngestException("Failed to close PDF " + filename, firstErr);
            }
        }
    }

    private static final class DocHandle {
        final PDDocument doc;
        final PDFRenderer renderer;

        DocHandle(PDDocument doc) {
            this.doc = doc;
            this.renderer = new PDFRenderer(doc);
        }
    }

    /**
     * Fair byte-budget gate shared across all concurrent page renders.
     *
     * <p>A request blocks while {@code inUse > 0 && inUse + bytes > budget}. If a single
     * page's estimate exceeds the full budget, it runs alone once {@code inUse == 0} so
     * an oversized scan can never deadlock the gate.
     */
    static final class RenderMemoryGate {
        private final long budgetBytes;
        private final ReentrantLock lock = new ReentrantLock(true);
        private final Condition released = lock.newCondition();
        private long inUseBytes = 0L;

        RenderMemoryGate(long budgetBytes) {
            this.budgetBytes = Math.max(1L, budgetBytes);
        }

        void acquire(long bytes) throws InterruptedException {
            long req = Math.max(1L, bytes);
            lock.lockInterruptibly();
            try {
                while (inUseBytes > 0L && inUseBytes + req > budgetBytes) {
                    released.await();
                }
                inUseBytes += req;
            } finally {
                lock.unlock();
            }
        }

        void release(long bytes) {
            long req = Math.max(1L, bytes);
            lock.lock();
            try {
                inUseBytes = Math.max(0L, inUseBytes - req);
                released.signalAll();
            } finally {
                lock.unlock();
            }
        }

        long inUseBytes() {
            lock.lock();
            try {
                return inUseBytes;
            } finally {
                lock.unlock();
            }
        }
    }

    /**
     * Estimate peak decoded memory for one page: output raster pixels * 4 bytes plus the
     * largest embedded source image's pixels * 4 bytes.
     */
    static long estimatePageBytes(PDDocument doc, int pageIndex, int dpi) {
        long outBytes = 0L;
        long maxSrcBytes = 0L;
        try {
            PDPage page = doc.getPage(pageIndex);
            PDRectangle box = page.getCropBox();
            if (box != null) {
                double scale = dpi / 72.0;
                long w = Math.max(1L, Math.round(box.getWidth() * scale));
                long h = Math.max(1L, Math.round(box.getHeight() * scale));
                outBytes = w * h * 4L;
            }
            PDResources res = page.getResources();
            if (res != null) {
                for (COSName name : res.getXObjectNames()) {
                    try {
                        PDXObject xobj = res.getXObject(name);
                        if (xobj instanceof PDImageXObject img) {
                            long b = (long) img.getWidth() * (long) img.getHeight() * 4L;
                            if (b > maxSrcBytes) {
                                maxSrcBytes = b;
                            }
                        }
                    } catch (IOException | RuntimeException ignored) {
                        // Best-effort estimate; actual render will surface real PDF errors.
                    }
                }
            }
        } catch (RuntimeException ignored) {
            // Fall through to safe floor.
        }
        return Math.max(1024L * 1024L, outBytes + maxSrcBytes);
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
        try (PDDocument doc = loadDocument(file.content(), file.filename())) {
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

    private static PDDocument loadDocument(byte[] content, String filename) {
        try {
            return Loader.loadPDF(new RandomAccessReadBuffer(content));
        } catch (IOException e) {
            throw new IngestException("Failed to rasterize PDF " + filename, e);
        }
    }

    private static void closeQuietly(PDDocument doc) {
        try {
            doc.close();
        } catch (IOException ignored) {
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
