package org.hayden.search.rest;

import jakarta.ws.rs.NotFoundException;
import jakarta.ws.rs.WebApplicationException;
import jakarta.ws.rs.core.MediaType;
import jakarta.ws.rs.core.Response;
import jakarta.ws.rs.ext.ExceptionMapper;
import jakarta.ws.rs.ext.Provider;
import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorBody;
import org.hayden.search.api.ErrorCode;
import org.jboss.logging.Logger;

/**
 * Every failure becomes a contract error body with a fixed message. An
 * unknown path is 404 with NO body (public-search v1 §3.2).
 */
public final class ErrorMappers {

    private static final Logger LOG = Logger.getLogger(ErrorMappers.class);

    private ErrorMappers() {
    }

    static Response of(ErrorCode code) {
        Response.ResponseBuilder b = Response.status(code.status())
                .type(MediaType.APPLICATION_JSON)
                .entity(ErrorBody.of(code));
        if (code.status() == 503) b.header("Retry-After", "1");
        return b.build();
    }

    @Provider
    public static class Api implements ExceptionMapper<ApiException> {
        @Override
        public Response toResponse(ApiException e) {
            if (e.code().status() >= 500) LOG.warnf("refused: %s", e.getMessage());
            return of(e.code());
        }
    }

    @Provider
    public static class UnknownPath implements ExceptionMapper<NotFoundException> {
        @Override
        public Response toResponse(NotFoundException e) {
            return Response.status(404).build();
        }
    }

    @Provider
    public static class Web implements ExceptionMapper<WebApplicationException> {
        @Override
        public Response toResponse(WebApplicationException e) {
            int s = e.getResponse() == null ? 500 : e.getResponse().getStatus();
            if (s == 404) return Response.status(404).build();
            if (s == 413) return of(ErrorCode.BODY_TOO_LARGE);
            if (s >= 400 && s < 500) {
                // 405 / 406 / 415: keep the status, no detail.
                return Response.status(s).build();
            }
            LOG.errorf("unhandled web error %d: %s", s, e.getMessage());
            return of(ErrorCode.INTERNAL);
        }
    }

    @Provider
    public static class Any implements ExceptionMapper<RuntimeException> {
        @Override
        public Response toResponse(RuntimeException e) {
            LOG.error("unhandled error", e);
            return of(ErrorCode.INTERNAL);
        }
    }
}
