package org.hayden.backend.qdrant.fusion;

import org.hayden.ingest.SearchResponse;

/**
 * A search result plus what the search computed on the way: the query vectors
 * and the stage timings. Returned by {@link FusionEngine#searchTraced}; the MCP
 * tool path ({@link FusionEngine#search}) keeps only {@link #response()}.
 *
 * <p>Used by {@code server-search} (public-search v1 §11): the broker logs the
 * query vectors, and the page patch overlay (corpus map O1) reuses the visual
 * query vectors without a second embed.
 *
 * <p>{@code visualDepth}: the number of pages that the visual side ranked (0 when
 * it did not run or failed). Hits after this depth have only the text signal
 * (public-search-v2 §2a).
 */
public record SearchTrace(SearchResponse response, QueryVectors vectors, StageTimings timings,
                          int visualDepth) {

    /**
     * Query vectors of one search. {@code visual} is null when the visual side
     * did not embed (text_only, or the sidecar failed); {@code text} is null
     * when the text side did not run (colpali_only).
     */
    public record QueryVectors(float[][] visual, float[] text) {
    }

    /** Milliseconds per stage; 0 for a stage that did not run. */
    public record StageTimings(long embedTextMs, long textMs, long embedVisualMs, long visualMs) {
    }
}
