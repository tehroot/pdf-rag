package org.hayden.search;

import jakarta.annotation.PostConstruct;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.ingest.IngestException;
import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;
import org.jboss.logging.Logger;

import javax.imageio.ImageIO;
import java.awt.Graphics2D;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.List;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;

/**
 * {@code GET /v1/page/{doc_id}/{page}?w=}: the stored page PNG, scaled down to
 * w (no up-scale), PNG (Q3). ETag = SHA-256 of the response bytes (Q2).
 * Scope: any page of the public KB (D10, all documents public); the broker
 * rate-limits it.
 */
@ApplicationScoped
public class PageService {

    private static final Logger LOG = Logger.getLogger(PageService.class);
    public static final Set<Integer> WIDTHS = Set.of(256, 512, 1024);
    public static final int DEFAULT_WIDTH = 1024;

    public record PageResult(byte[] bytes, String etag) {
    }

    @Inject
    ColPaliPipeline pages;

    @Inject
    SearchState state;

    @ConfigProperty(name = "search.public.kbs")
    List<String> publicKbs;

    /**
     * How long a page request waits for a free page slot before it answers 503 busy. A result
     * list asks for several thumbnails at once; a short wait serves them instead of refusing.
     */
    @ConfigProperty(name = "search.page.slot-wait-ms", defaultValue = "2500")
    long slotWaitMs;

    LongSupplier clock = System::currentTimeMillis;

    String kb;

    @PostConstruct
    void init() {
        kb = publicKbs.get(0);
    }

    public PageResult page(String docId, int page, Integer width) {
        return page(docId, page, width, null);
    }

    /**
     * @param deadlineMs absolute deadline (epoch ms) or null. The slot wait counts against it:
     *        the wait is min(slot-wait-ms, deadline − now); a passed deadline answers 504.
     *        The page route has no deadline today (public-search P5 may add one).
     */
    public PageResult page(String docId, int page, Integer width, Long deadlineMs) {
        if (docId == null || !RequestLimits.UUID_ANY.matcher(docId).matches() || page < 1) {
            throw new ApiException(ErrorCode.NOT_FOUND);
        }
        int w = width == null ? DEFAULT_WIDTH : width;
        if (!WIDTHS.contains(w)) throw new ApiException(ErrorCode.BAD_REQUEST, "w");
        acquireSlot(deadlineMs);
        try {
            byte[] stored;
            try {
                stored = pages.getRenderedPage(kb, docId, page);
            } catch (IngestException e) {
                LOG.errorf("page read failed: %s", e.getMessage());
                throw new ApiException(ErrorCode.BACKEND_UNAVAILABLE, e.getMessage());
            }
            if (stored == null) throw new ApiException(ErrorCode.NOT_FOUND);
            byte[] out = scaleToWidth(stored, w);
            return new PageResult(out, etag(out));
        } catch (IOException e) {
            LOG.errorf("page image unreadable: %s", e.getMessage());
            throw new ApiException(ErrorCode.INTERNAL);
        } finally {
            state.pageSlots().release();
        }
    }

    /** PNG bytes at most {@code w} px wide; the stored bytes as they are when already narrow enough. */
    static byte[] scaleToWidth(byte[] png, int w) throws IOException {
        BufferedImage src = ImageIO.read(new ByteArrayInputStream(png));
        if (src == null) throw new IOException("no decoder for the stored page bytes");
        if (src.getWidth() <= w) return png;
        int type = src.getType() == BufferedImage.TYPE_BYTE_GRAY ? BufferedImage.TYPE_BYTE_GRAY
                : BufferedImage.TYPE_INT_RGB;
        BufferedImage cur = src;
        int cw = src.getWidth(), ch = src.getHeight();
        int th = Math.max(1, (int) Math.round((double) ch * w / cw));
        // Halve until close, then one bilinear step: less aliasing than one big step.
        do {
            int nw = Math.max(w, cw / 2), nh = nw == w ? th : Math.max(th, ch / 2);
            BufferedImage next = new BufferedImage(nw, nh, type);
            Graphics2D g = next.createGraphics();
            g.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_BILINEAR);
            g.drawImage(cur, 0, 0, nw, nh, null);
            g.dispose();
            cur = next;
            cw = nw;
            ch = nh;
        } while (cw > w);
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        ImageIO.write(cur, "png", bos);
        return bos.toByteArray();
    }

    static String etag(byte[] bytes) {
        try {
            return "\"" + HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes)) + "\"";
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** Wait up to the slot wait (and the deadline) for a page slot; else 503 busy (Retry-After). */
    void acquireSlot(Long deadlineMs) {
        long wait = slotWaitMs;
        if (deadlineMs != null) {
            long left = deadlineMs - clock.getAsLong();
            if (left <= 0) throw new ApiException(ErrorCode.DEADLINE_EXPIRED);
            wait = Math.min(wait, left);
        }
        try {
            if (!state.pageSlots().tryAcquire(Math.max(0, wait), TimeUnit.MILLISECONDS)) {
                throw new ApiException(ErrorCode.BUSY);
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new ApiException(ErrorCode.BUSY);
        }
    }
}
