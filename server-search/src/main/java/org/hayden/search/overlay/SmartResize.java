package org.hayden.search.overlay;

/**
 * Qwen2-VL {@code smart_resize} (transformers {@code image_processing_qwen2_vl}),
 * as the tomoro colqwen3 processor uses it: factor 32, min 65,536 px, max
 * 1,310,720 px (1,280 tokens). Gives the square grid h × w of a stored page.
 *
 * <p>Python {@code round} is round-half-to-even; {@link Math#rint} is the same.
 * Port of {@code smart_resize} in {@code docs/runs/corpus-map-p0/scripts/o1_overlay_check.py}.
 */
public final class SmartResize {

    public static final int FACTOR = 32;
    public static final long MIN_PIXELS = 65_536;
    public static final long MAX_PIXELS = 1_280L * 32 * 32;

    private SmartResize() {
    }

    /** Returns {h, w} in squares for a page of {@code height} × {@code width} px. */
    public static int[] grid(int height, int width) {
        if (height <= 0 || width <= 0) {
            throw new IllegalArgumentException("page size must be positive: " + width + " x " + height);
        }
        double h = height, w = width;
        long hb = (long) Math.rint(h / FACTOR) * FACTOR;
        long wb = (long) Math.rint(w / FACTOR) * FACTOR;
        if (hb * wb > MAX_PIXELS) {
            double beta = Math.sqrt(h * w / MAX_PIXELS);
            hb = (long) Math.floor(h / beta / FACTOR) * FACTOR;
            wb = (long) Math.floor(w / beta / FACTOR) * FACTOR;
        } else if (hb * wb < MIN_PIXELS) {
            double beta = Math.sqrt(MIN_PIXELS / (h * w));
            hb = (long) Math.ceil(h * beta / FACTOR) * FACTOR;
            wb = (long) Math.ceil(w * beta / FACTOR) * FACTOR;
        }
        return new int[]{(int) (hb / FACTOR), (int) (wb / FACTOR)};
    }
}
