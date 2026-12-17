package org.hayden.search;

import javax.imageio.ImageIO;
import java.awt.Graphics2D;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;

/**
 * The page-copy bytes: a stored page PNG scaled down to a width (no up-scale), PNG.
 * One implementation for the live page route ({@link PageService}) and the bulk cache job
 * ({@code org.hayden.search.bulk.PageBulk}), so both make byte-identical copies
 * (docs/plans/page-cache-bulk-v1.md §3.1). No CDI: the bulk job runs it outside Quarkus.
 */
public final class PageScale {

    private PageScale() {
    }

    /** PNG bytes at most {@code w} px wide; the stored bytes as they are when already narrow enough. */
    public static byte[] scaleToWidth(byte[] png, int w) throws IOException {
        BufferedImage src = ImageIO.read(new ByteArrayInputStream(png));
        if (src == null) throw new IOException("no decoder for the stored page bytes");
        if (src.getWidth() <= w) return png;
        int type = src.getType() == BufferedImage.TYPE_BYTE_GRAY ? BufferedImage.TYPE_BYTE_GRAY
                : BufferedImage.TYPE_INT_RGB;
        BufferedImage cur = src;
        int cw = src.getWidth(), ch = src.getHeight();
        int th = Math.max(1, (int) Math.round((double) ch * w / cw));
        // Halve until close, then one bilinear step: less aliasing than one big step.
        do {
            int nw = Math.max(w, cw / 2), nh = nw == w ? th : Math.max(th, ch / 2);
            BufferedImage next = new BufferedImage(nw, nh, type);
            Graphics2D g = next.createGraphics();
            g.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_BILINEAR);
            g.drawImage(cur, 0, 0, nw, nh, null);
            g.dispose();
            cur = next;
            cw = nw;
            ch = nh;
        } while (cw > w);
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        ImageIO.write(cur, "png", bos);
        return bos.toByteArray();
    }

    /** Lower-case hex SHA-256 of the bytes (no quotes). */
    public static String sha256Hex(byte[] bytes) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
