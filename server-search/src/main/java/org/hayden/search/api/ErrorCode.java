package org.hayden.search.api;

/**
 * Every error the public routes can return, with its HTTP status and a FIXED
 * message. An exception message, a host name or a path never goes out.
 */
public enum ErrorCode {
    BAD_REQUEST(400, "The request is not valid."),
    QUERY_EMPTY(400, "The query is empty."),
    QUERY_TOO_LONG(400, "The query is longer than 300 characters."),
    QUERY_TOO_MANY_ROWS(400, "The query is too long for the visual model. Use fewer words."),
    TOP_K_OUT_OF_RANGE(400, "top_k must be from 1 to 100."),
    KB_NOT_ALLOWED(400, "This knowledge base is not public."),
    MODE_NOT_ALLOWED(400, "mode must be auto or text_only."),
    BODY_TOO_LARGE(413, "The request body is too large."),
    AUTH_REQUIRED(403, "Sign in is required to search this topic."),
    NOT_FOUND(404, "Not found."),
    QUERY_EXPIRED(404, "The search for this request has expired. Search again."),
    BUSY(503, "The service is busy. Retry later."),
    BACKEND_UNAVAILABLE(503, "A search backend is not available. Retry later."),
    DEADLINE_EXPIRED(504, "The deadline passed before the work started."),
    INTERNAL(500, "Internal error.");

    private final int status;
    private final String message;

    ErrorCode(int status, String message) {
        this.status = status;
        this.message = message;
    }

    public int status() {
        return status;
    }

    public String message() {
        return message;
    }

    public String wire() {
        return name().toLowerCase();
    }
}
