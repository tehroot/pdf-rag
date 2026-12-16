package org.hayden.search.rest;

import jakarta.ws.rs.core.Response;
import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorBody;
import org.hayden.search.api.ErrorCode;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

/** The 503 answers carry Retry-After, so a client (the web app's image retry) knows when to try again. */
class ErrorMappersTest {

    @Test
    void busy_is503_withRetryAfter_andTheContractBody() {
        Response r = new ErrorMappers.Api().toResponse(new ApiException(ErrorCode.BUSY));
        assertThat(r.getStatus()).isEqualTo(503);
        assertThat(r.getHeaderString("Retry-After")).isEqualTo("1");
        assertThat(((ErrorBody) r.getEntity()).error().code()).isEqualTo("busy");
    }

    @Test
    void a400_hasNoRetryAfter() {
        Response r = new ErrorMappers.Api().toResponse(new ApiException(ErrorCode.BAD_REQUEST));
        assertThat(r.getStatus()).isEqualTo(400);
        assertThat(r.getHeaderString("Retry-After")).isNull();
    }
}
