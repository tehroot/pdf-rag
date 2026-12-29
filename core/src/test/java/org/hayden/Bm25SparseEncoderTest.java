package org.hayden;

import org.hayden.backend.qdrant.Bm25SparseEncoder;
import org.hayden.backend.qdrant.SparseVector;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.within;

class Bm25SparseEncoderTest {

    private final Bm25SparseEncoder encoder =
            new Bm25SparseEncoder(true, "text_bm25", 1.5, 0.75, 90.0, 2);

    @Test
    void emptyAndShortOnlyTextProduceEmptyVector() {
        assertThat(encoder.encodeDocument(null).isEmpty()).isTrue();
        assertThat(encoder.encodeDocument("   ").isEmpty()).isTrue();
        assertThat(encoder.encodeDocument("a ! b ? 1").isEmpty()).isTrue();
        assertThat(encoder.encodeQuery("a ! ?").isEmpty()).isTrue();
    }

    @Test
    void documentTfMatchesExactBm25FormulaAndSortsIndices() {
        // 3 tokens kept ("radar" x2, "missile" x1), docLen = 3, avgLen = 90
        SparseVector v = encoder.encodeDocument("Radar, MISSILE! radar a");
        assertThat(v.indices()).hasSize(2);
        assertThat(v.indices()[0]).isLessThan(v.indices()[1]);

        double norm = 1.0 - 0.75 + 0.75 * (3.0 / 90.0);
        float expectedRadar = (float) ((2.0 * 2.5) / (2.0 + 1.5 * norm));
        float expectedMissile = (float) ((1.0 * 2.5) / (1.0 + 1.5 * norm));

        int radarId = "radar".hashCode() & 0x7fffffff;
        int missileId = "missile".hashCode() & 0x7fffffff;
        for (int i = 0; i < v.indices().length; i++) {
            if (v.indices()[i] == radarId) {
                assertThat(v.values()[i]).isCloseTo(expectedRadar, within(1e-6f));
            } else if (v.indices()[i] == missileId) {
                assertThat(v.values()[i]).isCloseTo(expectedMissile, within(1e-6f));
            } else {
                throw new AssertionError("Unexpected term id: " + v.indices()[i]);
            }
        }
    }

    @Test
    void longerChunkDampsTermWeight() {
        SparseVector shortDoc = encoder.encodeDocument("scramjet inlet");
        StringBuilder longText = new StringBuilder("scramjet inlet");
        for (int i = 0; i < 120; i++) {
            longText.append(" filler").append(i);
        }
        SparseVector longDoc = encoder.encodeDocument(longText.toString());

        int id = "scramjet".hashCode() & 0x7fffffff;
        float shortVal = valueOf(shortDoc, id);
        float longVal = valueOf(longDoc, id);
        assertThat(shortVal).isGreaterThan(longVal);
    }

    @Test
    void queryWeightsAreOnePerDistinctTerm() {
        SparseVector q = encoder.encodeQuery("AN/APG-68 radar RADAR an/apg-68");
        assertThat(q.indices()).hasSize(4); // an, apg, 68, radar
        for (float val : q.values()) {
            assertThat(val).isEqualTo(1.0f);
        }
        for (int i = 1; i < q.indices().length; i++) {
            assertThat(q.indices()[i]).isGreaterThan(q.indices()[i - 1]);
        }
    }

    @Test
    void hashCollisionsCollapseIntoSingleSortedIndex() {
        // "aa" and "bb" don't collide, but lowercase "fb" and "ea" don't either;
        // find two lowercase strings with identical String.hashCode():
        // "fb" = 102*31 + 98 = 3260; "gC" lowers to "gc"; use "a1" vs ... check "ab" & "bC"
        // Standard lowercase Java hashCode collision: "f5" (102*31+53=3215) vs "g6"? No:
        // (102*31 + 100) = 3262 ("fd"), (103*31 + 69) = 3262 ("gE" -> not lower).
        // Two lowercase alphanumeric colliding strings:
        // "1b" = 49*31 + 98 = 1617, "2c"? 50*31+67=1617. Use "20" vs "1O"?
        // Exact lowercase collision: "ab2" vs "ac" — let's use known lowercase collision "c7" / "bV"?
        // Known lowercase-only Java hashCode collision: "d1" (100*31+49=3149) vs ...
        // Actually 3-char lowercase: "b1a" vs "a0"? Wait: 'a'=97,'b'=98 -> diff 1 -> next char diff -31 -> '0'=48, 'O'=79.
        // For lowercase letters + digits: 'z'(122) - 'a'(97) = 25, 'z'(122) - '0'(48) = 74 >= 31!
        // 'a'(97) + 1 = 'b'(98); '0'(48) + 31 = 'O'(79); 'a'(97) - 31 = 'B'(66);
        // 'p'(112) - 31 = 'Q'(81); 'x'(120) - 31 = 'Y'(89); 's'(115) - 62 = '5'(53)!
        // YES! 'a'(97) + 2 = 'c'(99), '5'(53) + 62 = 's'(115) -> "as" (97*31+115=3122) vs "c5" (99*31+53=3122)!
        assertThat("as".hashCode()).isEqualTo("c5".hashCode());
        SparseVector v = encoder.encodeDocument("as c5");
        assertThat(v.indices()).hasSize(1);
        assertThat(v.indices()[0]).isEqualTo("as".hashCode() & 0x7fffffff);

        double norm = 1.0 - 0.75 + 0.75 * (2.0 / 90.0);
        float expected = (float) ((2.0 * 2.5) / (2.0 + 1.5 * norm));
        assertThat(v.values()[0]).isCloseTo(expected, within(1e-6f));
    }

    @Test
    void unicodeTokensArePreserved() {
        SparseVector v = encoder.encodeDocument("ракета гиперзвуковая Mach");
        assertThat(v.indices()).hasSize(3);
    }

    private static float valueOf(SparseVector v, int id) {
        for (int i = 0; i < v.indices().length; i++) {
            if (v.indices()[i] == id) return v.values()[i];
        }
        throw new AssertionError("Missing term id " + id);
    }
}
