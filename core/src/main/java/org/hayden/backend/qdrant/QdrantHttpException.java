package org.hayden.backend.qdrant;

import org.hayden.ingest.IngestException;

/** Qdrant answered with a non-2xx status. Lets a caller tell a missing collection (404)
 *  from an instance fault (5xx); an I/O error or a timeout stays a plain IngestException. */
public class QdrantHttpException extends IngestException {

    private final int statusCode;

    public QdrantHttpException(String message, int statusCode) {
        super(message);
        this.statusCode = statusCode;
    }

    public int statusCode() {
        return statusCode;
    }
}
