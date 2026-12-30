package org.hayden.search.rest;

import io.smallrye.common.annotation.Blocking;
import jakarta.inject.Inject;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.HeaderParam;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.PathParam;
import jakarta.ws.rs.Produces;
import jakarta.ws.rs.core.MediaType;
import org.hayden.search.OverlayService;
import org.hayden.search.api.OverlayBody;

/** {@code GET /v1/overlay/{request_id}/{doc_id}/{page}} (contract operation {@code getOverlay}). */
@Path("/v1/overlay/{request_id}/{doc_id}/{page}")
public class OverlayResource {

    @Inject
    OverlayService service;

    @GET
    @Blocking
    @Produces(MediaType.APPLICATION_JSON)
    public OverlayBody overlay(@PathParam("request_id") String requestId,
                               @PathParam("doc_id") String docId,
                               @PathParam("page") String page,
                               @HeaderParam("X-Access-Tier") String accessTier) {
        return service.overlay(requestId, docId, Params.page(page), accessTier);
    }
}
