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

import java.io.IOException;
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

    @Inject
    AccessPolicy accessPolicy;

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
        return page(docId, page, width, null, AccessPolicy.TIER_PUBLIC);
    }

    public PageResult page(String docId, int page, Integer width, Long deadlineMs) {
        return page(docId, page, width, deadlineMs, AccessPolicy.TIER_PUBLIC);
    }

    /**
     * @param deadlineMs absolute deadline (epoch ms) or null. The slot wait counts against it:
     *        the wait is min(slot-wait-ms, deadline − now); a passed deadline answers 504.
     *        The page route has no deadline today (public-search P5 may add one).
     * @param accessTier trusted caller tier ({@code public} or {@code authenticated}); null/unknown fails closed to public.
     */
    public PageResult page(String docId, int page, Integer width, Long deadlineMs, String accessTier) {
        if (docId == null || !RequestLimits.UUID_ANY.matcher(docId).matches() || page < 1) {
            throw new ApiException(ErrorCode.NOT_FOUND);
        }
        if (accessPolicy != null && accessPolicy.isDocBlocked(kb, docId, accessTier)) {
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

    /** PNG bytes at most {@code w} px wide (the shared {@link PageScale} code). */
    static byte[] scaleToWidth(byte[] png, int w) throws IOException {
        return PageScale.scaleToWidth(png, w);
    }

    static String etag(byte[] bytes) {
        return "\"" + PageScale.sha256Hex(bytes) + "\"";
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
