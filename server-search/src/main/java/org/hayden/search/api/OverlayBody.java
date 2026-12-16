package org.hayden.search.api;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;

/** Page patch overlay (contract: {@code Overlay}). */
@JsonPropertyOrder({"request_id", "doc_id", "page", "h", "w", "values", "scale", "words_only", "ink_mask"})
public record OverlayBody(
        @JsonProperty("request_id") String requestId,
        @JsonProperty("doc_id") String docId,
        @JsonProperty("page") int page,
        @JsonProperty("h") int h,
        @JsonProperty("w") int w,
        @JsonProperty("values") String values,
        @JsonProperty("scale") Scale scale,
        @JsonProperty("words_only") boolean wordsOnly,
        @JsonProperty("ink_mask") boolean inkMask) {

    public record Scale(@JsonProperty("min") double min, @JsonProperty("max") double max) {
    }
}
