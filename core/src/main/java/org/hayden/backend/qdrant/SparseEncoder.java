package org.hayden.backend.qdrant;

import java.util.ArrayList;
import java.util.List;

/**
 * Produces sparse lexical vectors for Qdrant hybrid search (plan
 * {@code docs/plans/lexical-bm25-hybrid-classic-v1.md}).
 *
 * <p>Determinism invariant: backfill and live ingest must use the exact same
 * encoder implementation so IDF statistics and query matching stay aligned across
 * the collection.
 */
public interface SparseEncoder {

    /** Encode one chunk's stored text for upsert / backfill. */
    SparseVector encodeDocument(String text);

    /** Encode a search query string. */
    SparseVector encodeQuery(String text);

    /**
     * Batch document encoding. Pure-CPU encoders (BM25) inherit this loop;
     * HTTP/learned-sparse encoders (Neu plan) override it with a single batch call.
     */
    default List<SparseVector> encodeDocuments(List<String> texts) {
        List<SparseVector> out = new ArrayList<>(texts.size());
        for (String t : texts) {
            out.add(encodeDocument(t));
        }
        return out;
    }

    /** Whether the Qdrant sparse vector config should enable {@code modifier: "idf"}. */
    boolean usesIdfModifier();

    /** Named sparse vector key in Qdrant (e.g. {@code "text_bm25"}). */
    String vectorName();

    /**
     * Whether new-KB creation and chunk ingests should write sparse vectors
     * ({@code ingest.sparse.enabled}). Does NOT gate search: search inspects
     * the collection schema so read-only {@code server-search} automatically
     * uses hybrid search on any KB that carries {@link #vectorName()}.
     */
    boolean enabled();
}
