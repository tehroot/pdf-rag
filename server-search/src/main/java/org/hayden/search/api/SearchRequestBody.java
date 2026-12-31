package org.hayden.search.api;

import com.fasterxml.jackson.annotation.JsonCreator;
import com.fasterxml.jackson.annotation.JsonProperty;

/** Body of {@code POST /v1/search} (contract: {@code SearchRequest}). Parsed strictly. */
public record SearchRequestBody(
        @JsonProperty("request_id") String requestId,
        @JsonProperty("query") String query,
        @JsonProperty("kb") String kb,
        @JsonProperty("top_k") Integer topK,
        @JsonProperty("mode") String mode,
        @JsonProperty("deadline_ms") Long deadlineMs,
        @JsonProperty("access_tier") String accessTier,
        @JsonProperty("client_country") String clientCountry,
        @JsonProperty("client_region") String clientRegion,
        @JsonProperty("client_city") String clientCity,
        @JsonProperty("client_ip") String clientIp) {

    @JsonCreator
    public SearchRequestBody(
            @JsonProperty("request_id") String requestId,
            @JsonProperty("query") String query,
            @JsonProperty("kb") String kb,
            @JsonProperty("top_k") Integer topK,
            @JsonProperty("mode") String mode,
            @JsonProperty("deadline_ms") Long deadlineMs,
            @JsonProperty("access_tier") String accessTier,
            @JsonProperty("client_country") String clientCountry,
            @JsonProperty("client_region") String clientRegion,
            @JsonProperty("client_city") String clientCity,
            @JsonProperty("client_ip") String clientIp) {
        this.requestId = requestId;
        this.query = query;
        this.kb = kb;
        this.topK = topK;
        this.mode = mode;
        this.deadlineMs = deadlineMs;
        this.accessTier = accessTier;
        this.clientCountry = clientCountry;
        this.clientRegion = clientRegion;
        this.clientCity = clientCity;
        this.clientIp = clientIp;
    }

    public SearchRequestBody(String requestId, String query, String kb, Integer topK, String mode, Long deadlineMs) {
        this(requestId, query, kb, topK, mode, deadlineMs, null, null, null, null, null);
    }

    public SearchRequestBody(String requestId, String query, String kb, Integer topK, String mode,
                             Long deadlineMs, String accessTier) {
        this(requestId, query, kb, topK, mode, deadlineMs, accessTier, null, null, null, null);
    }
}
