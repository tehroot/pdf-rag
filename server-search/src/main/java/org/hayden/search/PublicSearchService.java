package org.hayden.search;

import jakarta.annotation.PostConstruct;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.backend.qdrant.fusion.FusionEngine;
import org.hayden.backend.qdrant.fusion.SearchTrace;
import org.hayden.ingest.IngestException;
import org.hayden.ingest.SearchRequest;
import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;
import org.hayden.search.api.F16Matrix;
import org.hayden.search.api.Hit;
import org.hayden.search.api.SearchRequestBody;
import org.hayden.search.api.SearchResponseBody;
import org.hayden.search.map.MapLookup;
import org.hayden.search.map.MapLookupHolder;
import org.hayden.search.overlay.QueryVectorCache;
import org.jboss.logging.Logger;

import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.function.LongSupplier;

/**
 * {@code POST /v1/search}: limits → slot → FusionEngine (traced) → public
 * mapper + map lookup → response. Keeps the visual query vectors and the hit
 * pages for the overlay (O1b, change A).
 */
@ApplicationScoped
public class PublicSearchService {

    private static final Logger LOG = Logger.getLogger(PublicSearchService.class);

    @Inject
    FusionEngine fusion;

    @Inject
    MapLookupHolder maps;

    @Inject
    ModelInfo models;

    @Inject
    SearchState state;

    @Inject
    ColPaliPipeline pages;

    @Inject
    AccessPolicy accessPolicy;

    @Inject
    QueryFlagEngine queryFlagEngine;

    @ConfigProperty(name = "search.public.kbs")
    List<String> publicKbs;

    @ConfigProperty(name = "search.limits.query-max-chars", defaultValue = "300")
    int queryMaxChars;

    @ConfigProperty(name = "search.limits.top-k-max", defaultValue = "100")
    int topKMax;

    @ConfigProperty(name = "search.limits.top-k-default", defaultValue = "5")
    int topKDefault;

    @ConfigProperty(name = "search.limits.colpali-max-rows", defaultValue = "64")
    int colpaliMaxRows;

    @ConfigProperty(name = "search.limits.body-max-bytes", defaultValue = "65536")
    int bodyMaxBytes;

    @ConfigProperty(name = "search.index.generation")
    String indexGeneration;

    LongSupplier clock = System::currentTimeMillis;
    RequestLimits limits;

    @PostConstruct
    void init() {
        limits = new RequestLimits(publicKbs, queryMaxChars, topKMax, topKDefault);
    }

    public RequestLimits limits() {
        return limits;
    }

    public SearchResponseBody search(byte[] body) {
        return search(body, GeoRegionMapper.RawOrigin.EMPTY);
    }

    public SearchResponseBody search(byte[] body, GeoRegionMapper.RawOrigin headerOrigin) {
        long t0 = System.nanoTime();
        if (body != null && body.length > bodyMaxBytes) throw new ApiException(ErrorCode.BODY_TOO_LARGE);
        SearchRequestBody parsed = StrictJson.parse(body, SearchRequestBody.class);
        RequestLimits.Validated v = limits.validate(parsed);
        GeoRegionMapper.RawOrigin bodyOrigin = new GeoRegionMapper.RawOrigin(
                parsed.clientCountry(), parsed.clientRegion(), parsed.clientCity(), parsed.clientIp());
        checkDeadline(v);
        if (!state.searchSlots().tryAcquire()) throw new ApiException(ErrorCode.BUSY);
        try {
            checkDeadline(v);   // again: the slot wait is short, but the clock moved
            java.util.Map<String, Object> accessFilter =
                    accessPolicy == null ? null : accessPolicy.searchFilter(v.kb(), v.accessTier());
            java.util.function.Consumer<float[]> textCheck =
                    (queryFlagEngine != null && queryFlagEngine.isActive())
                            ? qv -> queryFlagEngine.evaluate(v.requestId(), v.kb(), v.query(), qv,
                                    v.accessTier(), bodyOrigin, headerOrigin)
                            : null;
            SearchTrace t;
            try {
                t = fusion.searchTraced(
                        new SearchRequest("qdrant", v.kb(), v.query(), v.topK(), accessFilter, v.mode(), null),
                        "qdrant",
                        qv -> {
                            if (qv.length > colpaliMaxRows) throw new ApiException(ErrorCode.QUERY_TOO_MANY_ROWS);
                        },
                        textCheck);
            } catch (IngestException e) {
                LOG.errorf("search failed request_id=%s: %s", v.requestId(), e.getMessage());
                throw new ApiException(ErrorCode.BACKEND_UNAVAILABLE, e.getMessage());
            }

            MapLookup map = maps.current();
            List<Hit> hits = PublicHitMapper.map(t.response().hits(), map,
                    state.visualIndex(v.kb(), () -> pages.isEnabledFor(v.kb())));
            if (accessPolicy != null) {
                hits = hits.stream()
                        .filter(h -> !accessPolicy.isDocBlocked(v.kb(), h.docId(), v.accessTier()))
                        .toList();
            }

            Set<QueryVectorCache.PageKey> pages = new LinkedHashSet<>();
            for (Hit h : hits) pages.add(new QueryVectorCache.PageKey(h.docId(), h.page()));
            state.cache().put(v.requestId(), v.kb(), t.vectors().visual(), pages);

            SearchTrace.StageTimings st = t.timings();
            long total = (System.nanoTime() - t0) / 1_000_000;
            return new SearchResponseBody(
                    v.requestId(),
                    indexGeneration,
                    map == null ? null : map.generation(),
                    models.models(),
                    t.response().fusionMode(),
                    t.response().confidence(),
                    PublicHitMapper.warningCodes(t.response().warnings()),
                    hits,
                    t.visualDepth(),
                    new SearchResponseBody.Timings(total,
                            t.vectors().visual() == null ? null : st.embedVisualMs(),
                            t.vectors().text() == null ? null : st.embedTextMs(),
                            t.vectors().text() == null ? null : st.textMs(),
                            t.vectors().visual() == null ? null : st.visualMs()),
                    new SearchResponseBody.Internal(new SearchResponseBody.QueryEmbedding(
                            F16Matrix.of(t.vectors().visual()),
                            F16Matrix.ofVector(t.vectors().text()))));
        } finally {
            state.searchSlots().release();
        }
    }

    private void checkDeadline(RequestLimits.Validated v) {
        if (v.deadlineMs() != null && clock.getAsLong() >= v.deadlineMs()) {
            throw new ApiException(ErrorCode.DEADLINE_EXPIRED);
        }
    }
}
