package org.hayden.search.rest;

import io.smallrye.common.annotation.Blocking;
import jakarta.inject.Inject;
import jakarta.ws.rs.Consumes;
import jakarta.ws.rs.POST;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.Produces;
import jakarta.ws.rs.core.MediaType;
import org.hayden.search.PublicSearchService;
import org.hayden.search.api.SearchResponseBody;

/** {@code POST /v1/search} (contract operation {@code search}). */
@Path("/v1/search")
public class SearchResource {

    @Inject
    PublicSearchService service;

    @POST
    @Blocking
    @Consumes(MediaType.APPLICATION_JSON)
    @Produces(MediaType.APPLICATION_JSON)
    public SearchResponseBody search(byte[] body) {
        return service.search(body);
    }
}
