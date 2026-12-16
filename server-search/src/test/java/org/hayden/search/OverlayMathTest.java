package org.hayden.search;

import org.hayden.search.overlay.InkMask;
import org.hayden.search.overlay.PatchOverlay;
import org.hayden.search.overlay.SmartResize;
import org.junit.jupiter.api.Test;

import java.awt.Color;
import java.awt.Graphics2D;
import java.awt.image.BufferedImage;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.within;

/** O1c / O1d: grid size, row layout, word-token scoring, ink mask, fixed scale. */
class OverlayMathTest {

    @Test
    void smartResize_planExample_1275x1649_is40x31() {
        // Plan §4.4: 1275 × 1649 → 40 × 31 = 1,240 squares; 1,240 + 11 = 1,251 rows.
        assertThat(SmartResize.grid(1649, 1275)).containsExactly(40, 31);
    }

    @Test
    void smartResize_belowMax_roundsHalfToEven_andSmallPagesScaleUp() {
        // 400 × 304 px: 400/32 = 12.5 → 12 (half to even), 304/32 = 9.5 → 10.
        assertThat(SmartResize.grid(400, 304)).containsExactly(12, 10);
        // 100 × 100 px is below 65,536 px: scaled up to 256 × 256 → 8 × 8.
        assertThat(SmartResize.grid(100, 100)).containsExactly(8, 8);
        // Never above 1,280 squares.
        int[] big = SmartResize.grid(5000, 4000);
        assertThat(big[0] * big[1]).isLessThanOrEqualTo(1280);
    }

    /** d = lead zero rows + 4 prompt rows + h·w squares + 7 prompt rows; square j = basis e_(j mod dim). */
    static float[][] storedOriginal(int lead, int h, int w, int dim) {
        float[][] d = new float[lead + 4 + h * w + 7][dim];
        for (int i = lead; i < lead + 4; i++) d[i][0] = 0.3f;              // prompt rows: not zero
        for (int j = 0; j < h * w; j++) d[lead + 4 + j][j % dim] = 1.0f;
        for (int i = lead + 4 + h * w; i < d.length; i++) d[i][1] = 0.3f;
        return d;
    }

    @Test
    void compute_usesTheLayout_andWordRowsOnly() {
        // 256 × 256 px page → 8 × 8 = 64 squares. dim 64: square j has its own basis vector.
        int dim = 64;
        float[][] d = storedOriginal(3, 8, 8, dim);
        // 2 word rows hit squares 5 and 40; 10 augmentation rows hit square 63 hard.
        float[][] q = new float[12][dim];
        q[0][5] = 0.8f;
        q[1][40] = 0.6f;
        for (int i = 2; i < 12; i++) q[i][63] = 0.9f;

        PatchOverlay.Grid g = PatchOverlay.compute(q, 10, d, 256, 256, null, 0.02, 0.0, 1.0);

        assertThat(g.h()).isEqualTo(8);
        assertThat(g.w()).isEqualTo(8);
        assertThat(g.scores()[5]).isCloseTo(0.8f, within(1e-6f));
        assertThat(g.scores()[40]).isCloseTo(0.6f, within(1e-6f));
        assertThat(g.scores()[63]).as("augmentation rows are left out").isZero();
        // Fixed scale [0, 1]: 0.8 → 1 + round(0.8 · 254) = 204.
        assertThat(Byte.toUnsignedInt(g.values()[5])).isEqualTo(204);
        assertThat(Byte.toUnsignedInt(g.values()[63])).isZero();
    }

    @Test
    void compute_inkMask_andScaleClamp() {
        int dim = 64;
        float[][] d = storedOriginal(0, 8, 8, dim);
        float[][] q = new float[11][dim];
        q[0][5] = 2.0f;     // above scale.max → 255
        q[0][6] = 2.0f;     // same score, but a blank square
        double[] ink = new double[64];
        java.util.Arrays.fill(ink, 0.5);
        ink[6] = 0.01;      // below 0.02

        PatchOverlay.Grid g = PatchOverlay.compute(q, 10, d, 256, 256, ink, 0.02, 0.3, 0.9);

        assertThat(Byte.toUnsignedInt(g.values()[5])).isEqualTo(255);
        assertThat(Byte.toUnsignedInt(g.values()[6])).as("ink mask").isZero();
        assertThat(Byte.toUnsignedInt(g.values()[7])).as("score 0 is below scale.min").isZero();
    }

    @Test
    void compute_wrongRowCount_isALayoutMismatch() {
        float[][] d = storedOriginal(0, 8, 8, 64);
        float[][] q = new float[11][64];
        // The page size says 9 × 8, the stored rows say 8 × 8.
        assertThatThrownBy(() -> PatchOverlay.compute(q, 10, d, 256, 288, null, 0.02, 0, 1))
                .isInstanceOf(PatchOverlay.LayoutMismatch.class);
    }

    @Test
    void leadingZeroRows_countsOnlyTheLeadingAllZeroRows() {
        float[][] d = storedOriginal(5, 8, 8, 64);
        assertThat(PatchOverlay.leadingZeroRows(d)).isEqualTo(5);
    }

    @Test
    void inkMask_blackLeftHalf_whiteRightHalf() {
        BufferedImage img = new BufferedImage(160, 80, BufferedImage.TYPE_INT_RGB);
        Graphics2D g = img.createGraphics();
        g.setColor(Color.WHITE);
        g.fillRect(0, 0, 160, 80);
        g.setColor(Color.BLACK);
        g.fillRect(0, 0, 80, 80);
        g.dispose();

        double[] ink = InkMask.meanInk(img, 2, 4);   // 2 rows × 4 squares

        assertThat(ink).hasSize(8);
        for (int r = 0; r < 2; r++) {
            assertThat(ink[r * 4]).isCloseTo(1.0, within(1e-9));
            assertThat(ink[r * 4 + 1]).isCloseTo(1.0, within(1e-9));
            assertThat(ink[r * 4 + 2]).isCloseTo(0.0, within(1e-9));
            assertThat(ink[r * 4 + 3]).isCloseTo(0.0, within(1e-9));
        }
    }
}
