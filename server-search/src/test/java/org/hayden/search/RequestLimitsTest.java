package org.hayden.search;

import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;
import org.hayden.search.api.SearchRequestBody;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** public-search v1 §3.3 caps, and strict parsing of the body. */
class RequestLimitsTest {

    static final String RID = "0193f6a2-7b5c-7d3e-9f10-123456789abc";
    final RequestLimits limits = new RequestLimits(List.of("dtic_archive"), 300, 100, 5);

    static SearchRequestBody body(String q, String kb, Integer topK, String mode) {
        return new SearchRequestBody(RID, q, kb, topK, mode, null);
    }

    static void assertCode(Runnable r, ErrorCode code) {
        assertThatThrownBy(r::run).isInstanceOf(ApiException.class)
                .extracting(e -> ((ApiException) e).code()).isEqualTo(code);
    }

    static byte[] json(String s) {
        return s.getBytes(StandardCharsets.UTF_8);
    }

    @Test
    void defaults_andNormalization() {
        RequestLimits.Validated v = limits.validate(body("  ｒａｔｅ​ \t limiting\n ", null, null, null));
        assertThat(v.query()).isEqualTo("rate limiting");      // NFKC, zero-width removed, collapsed
        assertThat(v.kb()).isEqualTo("dtic_archive");
        assertThat(v.topK()).isEqualTo(5);
        assertThat(v.mode()).isEqualTo("auto");
    }

    @Test
    void caps() {
        assertCode(() -> limits.validate(body(" 　 ", null, null, null)), ErrorCode.QUERY_EMPTY);
        assertCode(() -> limits.validate(body(null, null, null, null)), ErrorCode.QUERY_EMPTY);
        assertCode(() -> limits.validate(body("a".repeat(301), null, null, null)), ErrorCode.QUERY_TOO_LONG);
        assertThat(limits.validate(body("a".repeat(300), null, null, null)).query()).hasSize(300);
        assertCode(() -> limits.validate(body("q", "private_kb", null, null)), ErrorCode.KB_NOT_ALLOWED);
        assertCode(() -> limits.validate(body("q", null, 0, null)), ErrorCode.TOP_K_OUT_OF_RANGE);
        assertCode(() -> limits.validate(body("q", null, 101, null)), ErrorCode.TOP_K_OUT_OF_RANGE);
        assertThat(limits.validate(body("q", null, 100, null)).topK()).isEqualTo(100);   // depth (5b)
        assertCode(() -> limits.validate(body("q", null, null, "colpali_only")), ErrorCode.MODE_NOT_ALLOWED);
        assertCode(() -> limits.validate(body("q", null, null, "fusion")), ErrorCode.MODE_NOT_ALLOWED);
        assertCode(() -> limits.validate(new SearchRequestBody("not-a-uuid", "q", null, null, null, null)),
                ErrorCode.BAD_REQUEST);
        // UUIDv4 is not a broker id (UUIDv7).
        assertCode(() -> limits.validate(new SearchRequestBody(
                "0193f6a2-7b5c-4d3e-9f10-123456789abc", "q", null, null, null, null)), ErrorCode.BAD_REQUEST);
    }

    @Test
    void strictJson_refusesUnknownFields_coercion_andFilter() {
        assertCode(() -> StrictJson.parse(json("{\"request_id\":\"" + RID + "\",\"query\":\"q\",\"filter\":{\"a\":1}}"),
                SearchRequestBody.class), ErrorCode.BAD_REQUEST);
        assertCode(() -> StrictJson.parse(json("{\"request_id\":\"" + RID + "\",\"query\":\"q\",\"top_k\":\"5\"}"),
                SearchRequestBody.class), ErrorCode.BAD_REQUEST);
        assertCode(() -> StrictJson.parse(json("{\"request_id\":\"" + RID + "\",\"query\":\"q\",\"top_k\":5.5}"),
                SearchRequestBody.class), ErrorCode.BAD_REQUEST);
        assertCode(() -> StrictJson.parse(json("{} {}"), SearchRequestBody.class), ErrorCode.BAD_REQUEST);
        assertCode(() -> StrictJson.parse(new byte[0], SearchRequestBody.class), ErrorCode.BAD_REQUEST);
        assertThat(StrictJson.parse(json("{\"request_id\":\"" + RID + "\",\"query\":\"q\",\"top_k\":3}"),
                SearchRequestBody.class).topK()).isEqualTo(3);
    }
}
