package org.hayden.backend.qdrant;

/**
 * A Qdrant sparse vector: parallel arrays of non-negative term indices and
 * their weights. Indices are unique and sorted ascending.
 */
public record SparseVector(int[] indices, float[] values) {

    private static final SparseVector EMPTY = new SparseVector(new int[0], new float[0]);

    public SparseVector {
        if (indices == null) {
            indices = new int[0];
        }
        if (values == null) {
            values = new float[0];
        }
        if (indices.length != values.length) {
            throw new IllegalArgumentException(
                    "SparseVector indices.length (" + indices.length
                            + ") != values.length (" + values.length + ")");
        }
    }

    public boolean isEmpty() {
        return indices.length == 0;
    }

    public static SparseVector empty() {
        return EMPTY;
    }
}
