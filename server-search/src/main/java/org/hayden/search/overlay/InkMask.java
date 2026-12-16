package org.hayden.search.overlay;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.io.ByteArrayInputStream;
import java.io.IOException;

/**
 * Mean ink per square of a page image (corpus map O1, amendment 2026-12-15):
 * an 8 × 8 sample grid per square, ink = 1 − gray, gray in [0, 1]. A square
 * with mean ink below {@code search.overlay.ink-min} gets no color.
 *
 * <p>The reference ({@code o1_overlay_check.py}) resizes the gray page to
 * (8w × 8h) with PIL; this class samples the 8 × 8 sub-cell centers instead.
 * Both estimate the same mean; values near the threshold can differ slightly.
 */
public final class InkMask {

    public static final int SAMPLES = 8;

    private InkMask() {
    }

    /** Mean ink per square, row-major, length h × w. */
    public static double[] meanInk(byte[] imageBytes, int h, int w) throws IOException {
        BufferedImage img = ImageIO.read(new ByteArrayInputStream(imageBytes));
        if (img == null) throw new IOException("page image: no decoder for these bytes");
        return meanInk(img, h, w);
    }

    public static double[] meanInk(BufferedImage img, int h, int w) {
        int iw = img.getWidth(), ih = img.getHeight();
        int sw = w * SAMPLES, sh = h * SAMPLES;
        double[] ink = new double[h * w];
        for (int sy = 0; sy < sh; sy++) {
            int py = Math.min(ih - 1, (int) ((sy + 0.5) * ih / sh));
            for (int sx = 0; sx < sw; sx++) {
                int px = Math.min(iw - 1, (int) ((sx + 0.5) * iw / sw));
                int rgb = img.getRGB(px, py);
                double gray = (0.299 * ((rgb >> 16) & 0xff)
                        + 0.587 * ((rgb >> 8) & 0xff)
                        + 0.114 * (rgb & 0xff)) / 255.0;
                ink[(sy / SAMPLES) * w + (sx / SAMPLES)] += 1.0 - gray;
            }
        }
        double n = SAMPLES * SAMPLES;
        for (int i = 0; i < ink.length; i++) ink[i] /= n;
        return ink;
    }
}
