package org.hayden.search.api;

import com.fasterxml.jackson.annotation.JsonProperty;

/** Body of {@code POST /v1/search} (contract: {@code SearchRequest}). Parsed strictly. */
public record SearchRequestBody(
        @JsonProperty("request_id") String requestId,
        @JsonProperty("query") String query,
        @JsonProperty("kb") String kb,
        @JsonProperty("top_k") Integer topK,
        @JsonProperty("mode") String mode,
        @JsonProperty("deadline_ms") Long deadlineMs) {
}
