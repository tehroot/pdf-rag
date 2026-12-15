package org.hayden.search.overlay;

/**
 * Score per square of one page for one query (corpus map O1c, O1d).
 *
 * <p>Layout of a stored {@code original} (verified 2026-12-15, plan §4.4):
 * leading all-zero rows (batch padding, 0–41), then 4 prompt rows, then
 * h × w squares row-major, then 7 prompt rows. h × w = {@link SmartResize}
 * of (page_height, page_width).
 *
 * <p>Score of square j: max over the query WORD rows i of ⟨q_i, d_j⟩. The last
 * {@code augRows} query rows (10 {@code <|endoftext|>} augmentation tokens)
 * are left out. Values: 0 = no color (ink below the threshold, or score at or
 * below scale.min); 1–255 = linear from scale.min to scale.max, clamped.
 */
public final class PatchOverlay {

    public static final int PROMPT_ROWS_BEFORE = 4;
    public static final int PROMPT_ROWS_AFTER = 7;

    /** The stored rows do not fit the layout (another model, or a corrupt point). */
    public static final class LayoutMismatch extends RuntimeException {
        public LayoutMismatch(String msg) {
            super(msg);
        }
    }

    public record Grid(int h, int w, byte[] values, float[] scores) {
    }

    private PatchOverlay() {
    }

    /** Number of leading rows that are all zero. */
    public static int leadingZeroRows(float[][] d) {
        int lead = 0;
        outer:
        for (float[] row : d) {
            for (float v : row) {
                if (v != 0f) break outer;
            }
            lead++;
        }
        return lead;
    }

    /**
     * @param q        query multivector (rows × dim)
     * @param augRows  trailing query rows to leave out (10 for tomoro)
     * @param d        stored {@code original} of the page (rows × dim)
     * @param pageW    payload page_width (px)
     * @param pageH    payload page_height (px)
     * @param ink      mean ink per square (row-major h × w), or null for no mask
     */
    public static Grid compute(float[][] q, int augRows, float[][] d, int pageW, int pageH,
                               double[] ink, double inkMin, double scaleMin, double scaleMax) {
        int[] hw = SmartResize.grid(pageH, pageW);
        int h = hw[0], w = hw[1];
        int lead = leadingZeroRows(d);
        int expected = lead + PROMPT_ROWS_BEFORE + h * w + PROMPT_ROWS_AFTER;
        if (d.length != expected) {
            throw new LayoutMismatch("stored rows " + d.length + " != expected " + expected
                    + " (lead " + lead + ", grid " + h + "x" + w + ")");
        }
        if (ink != null && ink.length != h * w) {
            throw new IllegalArgumentException("ink mask has " + ink.length + " squares, grid has " + h * w);
        }
        if (!(scaleMax > scaleMin)) {
            throw new IllegalArgumentException("scale.max must be > scale.min");
        }
        int words = q.length > augRows ? q.length - augRows : q.length;
        int first = lead + PROMPT_ROWS_BEFORE;
        int dim = d[0].length;
        float[] scores = new float[h * w];
        byte[] values = new byte[h * w];
        for (int j = 0; j < h * w; j++) {
            float[] dj = d[first + j];
            float best = Float.NEGATIVE_INFINITY;
            for (int i = 0; i < words; i++) {
                float[] qi = q[i];
                float dot = 0f;
                for (int k = 0; k < dim; k++) dot += qi[k] * dj[k];
                if (dot > best) best = dot;
            }
            scores[j] = best;
            if (ink != null && ink[j] < inkMin) continue;       // no color
            double v = (best - scaleMin) / (scaleMax - scaleMin);
            if (v <= 0) continue;                                // at or below scale.min
            int u = 1 + (int) Math.round(Math.min(1.0, v) * 254);
            values[j] = (byte) u;
        }
        return new Grid(h, w, values, scores);
    }
}
