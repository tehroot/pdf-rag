package org.hayden.search.api;

import com.fasterxml.jackson.annotation.JsonProperty;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Base64;

/** rows × dim matrix as little-endian binary16, base64 (contract: {@code F16Matrix}). */
public record F16Matrix(@JsonProperty("rows") int rows,
                        @JsonProperty("dim") int dim,
                        @JsonProperty("dtype") String dtype,
                        @JsonProperty("data") String data) {

    public static final String DTYPE = "f16le";

    public static F16Matrix of(float[][] m) {
        if (m == null || m.length == 0) return null;
        int dim = m[0].length;
        ByteBuffer buf = ByteBuffer.allocate(m.length * dim * 2).order(ByteOrder.LITTLE_ENDIAN);
        for (float[] row : m) {
            if (row.length != dim) {
                throw new IllegalArgumentException("ragged matrix: " + row.length + " != " + dim);
            }
            for (float v : row) buf.putShort(Float.floatToFloat16(v));
        }
        return new F16Matrix(m.length, dim, DTYPE, Base64.getEncoder().encodeToString(buf.array()));
    }

    public static F16Matrix ofVector(float[] v) {
        return v == null || v.length == 0 ? null : of(new float[][]{v});
    }

    /** Decode (tests, and the phase 4 embedding input). */
    public float[][] decode() {
        ByteBuffer buf = ByteBuffer.wrap(Base64.getDecoder().decode(data)).order(ByteOrder.LITTLE_ENDIAN);
        float[][] out = new float[rows][dim];
        for (int i = 0; i < rows; i++) {
            for (int j = 0; j < dim; j++) out[i][j] = Float.float16ToFloat(buf.getShort());
        }
        return out;
    }
}
