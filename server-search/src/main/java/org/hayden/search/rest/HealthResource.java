package org.hayden.search.rest;

import io.smallrye.common.annotation.Blocking;
import jakarta.inject.Inject;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.Produces;
import jakarta.ws.rs.core.MediaType;
import jakarta.ws.rs.core.Response;
import org.hayden.search.HealthService;
import org.hayden.search.api.HealthBody;

/** {@code GET /healthz} (contract operation {@code health}). 503 with the same body when not ready. */
@Path("/healthz")
public class HealthResource {

    @Inject
    HealthService service;

    @GET
    @Blocking
    @Produces(MediaType.APPLICATION_JSON)
    public Response health() {
        HealthBody b = service.health();
        return Response.status(b.ready() ? 200 : 503).entity(b).build();
    }
}
