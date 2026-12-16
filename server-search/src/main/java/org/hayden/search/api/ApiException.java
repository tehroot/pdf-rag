package org.hayden.search.api;

/** A refusal with a contract error code. Mapped to {@link ErrorBody} by the REST layer. */
public class ApiException extends RuntimeException {

    private final ErrorCode code;

    public ApiException(ErrorCode code) {
        super(code.wire(), null, false, false);
        this.code = code;
    }

    public ApiException(ErrorCode code, String internalDetail) {
        super(code.wire() + ": " + internalDetail, null, false, false);
        this.code = code;
    }

    public ErrorCode code() {
        return code;
    }
}
