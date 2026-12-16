package org.hayden.search.api;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;

/** Model provenance (contract: {@code Models}). */
@JsonInclude(JsonInclude.Include.ALWAYS)
public record Models(@JsonProperty("visual") Visual visual, @JsonProperty("text") Text text) {

    @JsonInclude(JsonInclude.Include.ALWAYS)
    public record Visual(@JsonProperty("name") String name, @JsonProperty("revision") String revision) {
    }

    public record Text(@JsonProperty("name") String name) {
    }
}
