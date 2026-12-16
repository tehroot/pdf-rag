package org.hayden.backend.qdrant;

import org.hayden.ingest.IngestException;

/**
 * Qdrant refused the call's credentials (gRPC {@code UNAUTHENTICATED} or
 * {@code PERMISSION_DENIED}). A transport fallback must not retry such a call
 * on another path: the REST path would fail the same way, or, worse, mask a
 * key fault behind a WARN line. See {@link QdrantClient#upsertMultivectorPoints}.
 */
public class QdrantAuthException extends IngestException {

    public QdrantAuthException(String message, Throwable cause) {
        super(message, cause);
    }
}
