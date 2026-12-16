package org.hayden.search;

import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.MapperFeature;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.json.JsonMapper;
import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;

import java.io.IOException;

/**
 * Strict request parsing: unknown fields, trailing tokens, null primitives and
 * type coercion ("5" for 5, 5.5 for 5) are errors. Quarkus's own mapper is
 * lenient (unknown fields ignored), so the routes parse request bodies here.
 */
public final class StrictJson {

    public static final ObjectMapper MAPPER = JsonMapper.builder()
            .enable(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES)
            .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS)
            .enable(DeserializationFeature.FAIL_ON_NULL_FOR_PRIMITIVES)
            .disable(DeserializationFeature.ACCEPT_FLOAT_AS_INT)
            .disable(MapperFeature.ALLOW_COERCION_OF_SCALARS)
            .build();

    private StrictJson() {
    }

    public static <T> T parse(byte[] body, Class<T> type) {
        if (body == null || body.length == 0) throw new ApiException(ErrorCode.BAD_REQUEST, "empty body");
        try {
            T v = MAPPER.readValue(body, type);
            if (v == null) throw new ApiException(ErrorCode.BAD_REQUEST, "null body");
            return v;
        } catch (IOException e) {
            throw new ApiException(ErrorCode.BAD_REQUEST, e.getMessage());
        }
    }
}
