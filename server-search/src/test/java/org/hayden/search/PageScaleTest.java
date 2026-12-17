package org.hayden.search;

import org.junit.jupiter.api.Test;

import javax.imageio.ImageIO;
import java.awt.Color;
import java.awt.Graphics2D;
import java.awt.image.BufferedImage;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.ByteBuffer;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * The shared page-copy code (live page route and bulk cache job). The pixel digest pins the
 * scaling steps; the PNG byte identity with the copies in S3 is checked by the bulk job's
 * verify step on the target JDK (docs/plans/page-cache-bulk-v1.md §3.6), because the PNG
 * deflate bytes may differ between JDK builds and platforms.
 */
class PageScaleTest {

    /** A deterministic "page": white, grey text-like bars, a dark frame. */
    static BufferedImage page(int w, int h, int type) {
        BufferedImage img = new BufferedImage(w, h, type);
        Graphics2D g = img.createGraphics();
        g.setColor(Color.WHITE);
        g.fillRect(0, 0, w, h);
        g.setColor(new Color(40, 40, 40));
        g.drawRect(20, 20, w - 41, h - 41);
        for (int y = 80; y < h - 80; y += 23) {
            g.setColor(new Color((y * 7) % 200, (y * 3) % 200, (y * 5) % 200));
            g.fillRect(60, y, (w - 120) * ((y / 23) % 5 + 3) / 7, 9);
        }
        g.dispose();
        return img;
    }

    static byte[] png(BufferedImage img) throws IOException {
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        ImageIO.write(img, "png", bos);
        return bos.toByteArray();
    }

    static BufferedImage decode(byte[] b) throws IOException {
        return ImageIO.read(new ByteArrayInputStream(b));
    }

    static String pixelDigest(BufferedImage img) {
        ByteBuffer buf = ByteBuffer.allocate(img.getWidth() * img.getHeight() * 4);
        for (int y = 0; y < img.getHeight(); y++) {
            for (int x = 0; x < img.getWidth(); x++) buf.putInt(img.getRGB(x, y));
        }
        return PageScale.sha256Hex(buf.array());
    }

    @Test
    void narrowSource_isReturnedAsIs() throws IOException {
        byte[] src = png(page(200, 260, BufferedImage.TYPE_INT_RGB));
        assertThat(PageScale.scaleToWidth(src, 256)).isSameAs(src);
    }

    @Test
    void letterPage_toEachWidth_keepsTheAspect() throws IOException {
        byte[] src = png(page(1275, 1650, BufferedImage.TYPE_INT_RGB));
        for (int w : new int[]{256, 512, 1024}) {
            BufferedImage out = decode(PageScale.scaleToWidth(src, w));
            assertThat(out.getWidth()).isEqualTo(w);
            assertThat(out.getHeight()).isEqualTo((int) Math.round(1650.0 * w / 1275));
        }
    }

    @Test
    void grayStaysGray() throws IOException {
        byte[] src = png(page(1275, 1650, BufferedImage.TYPE_BYTE_GRAY));
        assertThat(decode(PageScale.scaleToWidth(src, 256)).getType()).isEqualTo(BufferedImage.TYPE_BYTE_GRAY);
    }

    @Test
    void scalingIsDeterministic_andPinned() throws IOException {
        byte[] src = png(page(1275, 1650, BufferedImage.TYPE_INT_RGB));
        byte[] a = PageScale.scaleToWidth(src, 256), b = PageScale.scaleToWidth(src, 256);
        assertThat(a).isEqualTo(b);
        // Pins the halving + bilinear steps. If this changes, the bulk copies and the live
        // copies may no longer match the copies already in S3: re-check before a bulk run.
        assertThat(pixelDigest(decode(a))).isEqualTo(PIXELS_256);
    }

    @Test
    void notAnImage_fails() {
        assertThatThrownBy(() -> PageScale.scaleToWidth(new byte[]{1, 2, 3}, 256)).isInstanceOf(IOException.class);
    }

    @Test
    void pageServiceUsesTheSameCode() throws IOException {
        byte[] src = png(page(1275, 1650, BufferedImage.TYPE_INT_RGB));
        assertThat(PageService.scaleToWidth(src, 512)).isEqualTo(PageScale.scaleToWidth(src, 512));
        assertThat(PageService.etag(src)).isEqualTo("\"" + PageScale.sha256Hex(src) + "\"");
    }

    static final String PIXELS_256 = "4349b7ca900e1035d1a506fd02dd10dae049f59b5ac528e30aebc5ed4c854849";
}
