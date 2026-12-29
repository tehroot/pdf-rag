package org.hayden.rest;

import jakarta.inject.Inject;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.POST;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.PathParam;
import jakarta.ws.rs.Produces;
import jakarta.ws.rs.core.MediaType;
import jakarta.ws.rs.core.Response;
import org.eclipse.microprofile.openapi.annotations.Operation;
import org.eclipse.microprofile.openapi.annotations.responses.APIResponse;
import org.eclipse.microprofile.openapi.annotations.tags.Tag;
import org.hayden.backend.qdrant.LexicalBackfillService;

import java.util.Map;

/**
 * Operator REST endpoints for staging a hybrid (dense + BM25 sparse) copy of
 * an existing dense-only KB ({@code <kb>__lex}) before an operator snapshot swap.
 */
@Path("/kb/{name}/lexical/backfill")
@Produces(MediaType.APPLICATION_JSON)
@Tag(name = "kb", description = "Knowledge-base lexical backfill administration.")
public class LexicalBackfillResource {

    @Inject
    LexicalBackfillService backfill;

    @POST
    @Operation(summary = "Start lexical BM25 backfill for an existing KB",
            description = "Copies existing dense vectors and payloads into <name>__lex while "
                    + "encoding payload.text with the active SparseEncoder. Returns 409 if already running.")
    @APIResponse(responseCode = "202", description = "Backfill started")
    @APIResponse(responseCode = "409", description = "Backfill already running for this KB")
    public Response start(@PathParam("name") String name) {
        try {
            LexicalBackfillService.BackfillStatus status = backfill.start(name);
            return Response.status(Response.Status.ACCEPTED).entity(status).build();
        } catch (LexicalBackfillService.BackfillConflictException e) {
            return Response.status(Response.Status.CONFLICT)
                    .entity(Map.of("error", e.getMessage()))
                    .build();
        }
    }

    @GET
    @Operation(summary = "Check lexical BM25 backfill progress for a KB")
    public LexicalBackfillService.BackfillStatus status(@PathParam("name") String name) {
        return backfill.status(name);
    }
}
