package org.hayden.search.rest;

import io.smallrye.common.annotation.Blocking;
import jakarta.inject.Inject;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.HeaderParam;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.PathParam;
import jakarta.ws.rs.Produces;
import jakarta.ws.rs.QueryParam;
import jakarta.ws.rs.core.HttpHeaders;
import jakarta.ws.rs.core.Response;
import org.hayden.search.PageService;

/** {@code GET /v1/page/{doc_id}/{page}} (contract operation {@code getPage}). */
@Path("/v1/page/{doc_id}/{page}")
public class PageResource {

    @Inject
    PageService service;

    @GET
    @Blocking
    @Produces({"image/png", "application/json"})
    public Response page(@PathParam("doc_id") String docId,
                         @PathParam("page") String page,
                         @QueryParam("w") String w,
                         @HeaderParam(HttpHeaders.IF_NONE_MATCH) String ifNoneMatch,
                         @HeaderParam("X-Access-Tier") String accessTier) {
        PageService.PageResult r = service.page(docId, Params.page(page), Params.optionalInt(w), null, accessTier);
        if (r.etag().equals(ifNoneMatch)) {
            return Response.notModified().header(HttpHeaders.ETAG, r.etag()).build();
        }
        return Response.ok(r.bytes(), "image/png").header(HttpHeaders.ETAG, r.etag()).build();
    }
}
