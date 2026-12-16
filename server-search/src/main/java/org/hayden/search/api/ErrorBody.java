package org.hayden.search.api;

import com.fasterxml.jackson.annotation.JsonProperty;

/** Error body (contract: {@code Error}). The message is the fixed text of the code. */
public record ErrorBody(@JsonProperty("error") Detail error) {

    public record Detail(@JsonProperty("code") String code, @JsonProperty("message") String message) {
    }

    public static ErrorBody of(ErrorCode code) {
        return new ErrorBody(new Detail(code.wire(), code.message()));
    }
}
