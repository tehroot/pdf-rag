package org.hayden.search.api;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;

import java.util.List;

/**
 * What server-search returns for a search (contract: {@code SearchResponseInternal}).
 * The broker removes {@code internal} before the public gets the response.
 */
@JsonInclude(JsonInclude.Include.ALWAYS)
@JsonPropertyOrder({"request_id", "generation", "map_generation", "models", "mode", "confidence",
        "warnings", "hits", "visual_depth", "timings", "internal"})
public record SearchResponseBody(
        @JsonProperty("request_id") String requestId,
        @JsonProperty("generation") String generation,
        @JsonProperty("map_generation") String mapGeneration,
        @JsonProperty("models") Models models,
        @JsonProperty("mode") String mode,
        @JsonProperty("confidence") String confidence,
        @JsonProperty("warnings") List<String> warnings,
        @JsonProperty("hits") List<Hit> hits,
        @JsonProperty("visual_depth") int visualDepth,
        @JsonProperty("timings") Timings timings,
        @JsonProperty("internal") Internal internal) {

    /** Server-side part for the broker log (public-search §4.6). Never public. */
    @JsonInclude(JsonInclude.Include.ALWAYS)
    public record Internal(@JsonProperty("embedding") QueryEmbedding embedding) {
    }

    @JsonInclude(JsonInclude.Include.ALWAYS)
    public record QueryEmbedding(@JsonProperty("visual") F16Matrix visual,
                                 @JsonProperty("text") F16Matrix text) {
    }

    /** Milliseconds inside server-search. Absent stages are omitted. */
    @JsonInclude(JsonInclude.Include.NON_NULL)
    public record Timings(@JsonProperty("total_ms") long totalMs,
                          @JsonProperty("embed_visual_ms") Long embedVisualMs,
                          @JsonProperty("embed_text_ms") Long embedTextMs,
                          @JsonProperty("text_ms") Long textMs,
                          @JsonProperty("visual_ms") Long visualMs) {
    }
}
