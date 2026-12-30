package org.hayden.search;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.UuidV5;
import org.hayden.ingest.IngestException;
import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;
import org.hayden.search.api.OverlayBody;
import org.hayden.search.overlay.InkMask;
import org.hayden.search.overlay.PatchOverlay;
import org.hayden.search.overlay.QueryVectorCache;
import org.hayden.search.overlay.SmartResize;
import org.jboss.logging.Logger;

import java.io.IOException;
import java.util.Base64;
import java.util.List;

/**
 * {@code GET /v1/overlay/{request_id}/{doc_id}/{page}} (corpus map O1). Serves
 * only a page that is the {@code page} of a hit of that request (change A):
 * any other page gets the same 404 {@code not_found} as an unknown page, so
 * the route is no probe for page existence. Reads Qdrant only.
 */
@ApplicationScoped
public class OverlayService {

    private static final Logger LOG = Logger.getLogger(OverlayService.class);
    static final List<String> PAYLOAD_KEYS = List.of("page_width", "page_height");

    @Inject
    SearchState state;

    @Inject
    QdrantClient qdrant;

    @Inject
    ColPaliPipeline pages;

    @Inject
    AccessPolicy accessPolicy;

    @ConfigProperty(name = "search.overlay.query-aug-rows", defaultValue = "10")
    int augRows;

    @ConfigProperty(name = "search.overlay.ink-min", defaultValue = "0.02")
    double inkMin;

    @ConfigProperty(name = "search.overlay.scale-min")
    double scaleMin;

    @ConfigProperty(name = "search.overlay.scale-max")
    double scaleMax;

    public OverlayBody overlay(String requestId, String docId, int page) {
        return overlay(requestId, docId, page, AccessPolicy.TIER_PUBLIC);
    }

    public OverlayBody overlay(String requestId, String docId, int page, String accessTier) {
        if (requestId == null || !RequestLimits.UUID_V7.matcher(requestId).matches()
                || docId == null || !RequestLimits.UUID_ANY.matcher(docId).matches() || page < 1) {
            throw new ApiException(ErrorCode.NOT_FOUND);
        }
        if (!(state.cache().get(requestId) instanceof QueryVectorCache.Found found)) {
            throw new ApiException(ErrorCode.QUERY_EXPIRED);
        }
        QueryVectorCache.Entry e = found.entry();
        if (accessPolicy != null && accessPolicy.isDocBlocked(e.kb(), docId, accessTier)) {
            throw new ApiException(ErrorCode.NOT_FOUND);
        }
        if (e.visual() == null || !e.hitPages().contains(new QueryVectorCache.PageKey(docId, page))) {
            throw new ApiException(ErrorCode.NOT_FOUND);
        }
        if (!state.pageSlots().tryAcquire()) throw new ApiException(ErrorCode.BUSY);
        try {
            QdrantClient.RetrievedPoint p;
            try {
                p = qdrant.retrieveMultivector(ColPaliPipeline.pagesCollectionName(e.kb()),
                        UuidV5.forPage(docId, page), "original", PAYLOAD_KEYS);
            } catch (IngestException ex) {
                LOG.errorf("overlay retrieve failed: %s", ex.getMessage());
                throw new ApiException(ErrorCode.BACKEND_UNAVAILABLE, ex.getMessage());
            }
            if (p == null) throw new ApiException(ErrorCode.NOT_FOUND);
            int pw = intOf(p.payload().get("page_width"));
            int ph = intOf(p.payload().get("page_height"));
            if (pw <= 0 || ph <= 0) {
                LOG.errorf("overlay: page point %s has no page size", p.id());
                throw new ApiException(ErrorCode.INTERNAL);
            }
            byte[] image = pages.getRenderedPage(e.kb(), docId, page);
            if (image == null) throw new ApiException(ErrorCode.NOT_FOUND);
            int[] hw = SmartResize.grid(ph, pw);
            PatchOverlay.Grid g;
            try {
                double[] ink = InkMask.meanInk(image, hw[0], hw[1]);
                g = PatchOverlay.compute(e.visual(), augRows, p.vector(), pw, ph, ink, inkMin, scaleMin, scaleMax);
            } catch (IOException | PatchOverlay.LayoutMismatch ex) {
                LOG.errorf("overlay failed for point %s: %s", p.id(), ex.getMessage());
                throw new ApiException(ErrorCode.INTERNAL);
            }
            return new OverlayBody(requestId, docId, page, g.h(), g.w(),
                    Base64.getEncoder().encodeToString(g.values()),
                    new OverlayBody.Scale(scaleMin, scaleMax), true, true);
        } finally {
            state.pageSlots().release();
        }
    }

    private static int intOf(Object o) {
        return o instanceof Number n ? n.intValue() : -1;
    }
}
