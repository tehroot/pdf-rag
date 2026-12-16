package org.hayden.search.api;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;

/**
 * One public hit (contract: {@code Hit}). An allowlist: nothing else from the
 * internal {@code SearchHit} goes out (no source, filename, metadata).
 */
@JsonInclude(JsonInclude.Include.ALWAYS)
@JsonPropertyOrder({"rank", "doc_id", "accession", "title", "page", "page_start", "page_end",
        "text", "score", "confidence", "page_image", "map"})
public record Hit(
        @JsonProperty("rank") int rank,
        @JsonProperty("doc_id") String docId,
        @JsonProperty("accession") String accession,
        @JsonProperty("title") String title,
        @JsonProperty("page") int page,
        @JsonProperty("page_start") int pageStart,
        @JsonProperty("page_end") int pageEnd,
        @JsonProperty("text") String text,
        @JsonProperty("score") double score,
        @JsonProperty("confidence") String confidence,
        @JsonProperty("page_image") PageRef pageImage,
        @JsonProperty("map") MapPoint map) {

    public record PageRef(@JsonProperty("doc_id") String docId, @JsonProperty("page") int page) {
    }

    /** Map space [0, 1]: x to the right, y down. */
    public record MapPoint(@JsonProperty("x") double x, @JsonProperty("y") double y,
                           @JsonProperty("topic") int topic) {
    }
}
