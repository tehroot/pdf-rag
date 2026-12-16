package org.hayden.search.api;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;

/** {@code GET /healthz} body (contract: {@code Health}). */
@JsonInclude(JsonInclude.Include.ALWAYS)
public record HealthBody(@JsonProperty("ready") boolean ready,
                         @JsonProperty("models") Models models,
                         @JsonProperty("generation") String generation,
                         @JsonProperty("map_generation") String mapGeneration,
                         @JsonProperty("split_query") String splitQuery) {
}
