package org.hayden.search;

import org.hayden.backend.qdrant.UuidV5;
import org.hayden.search.map.MapLookup;
import org.hayden.search.map.MapLookupHolder;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.within;

class MapLookupTest {

    /** Golden test vector, corpus map plan §4.2 (generation g0, 2 entries, 76 bytes). */
    static final String GOLDEN_HEX =
            "434d4c4b01001600673000000000000000000000000000000200000000000000"
            + "0123abcd00005000800000000000000a0040ffbf0700f0e1d2c3b4a559688776"
            + "655443322110ffff0000ffff";

    static final UUID K1 = UUID.fromString("0123abcd-0000-5000-8000-00000000000a");
    static final UUID K2 = UUID.fromString("f0e1d2c3-b4a5-5968-8776-655443322110");

    @Test
    void golden_decodesExactly() {
        byte[] bytes = HexFormat.of().parseHex(GOLDEN_HEX);
        assertThat(bytes).hasSize(76);

        MapLookup m = MapLookup.parse(bytes, "g0");

        assertThat(m.generation()).isEqualTo("g0");
        assertThat(m.size()).isEqualTo(2);
        MapLookup.Point p1 = m.find(K1);
        assertThat(p1.x()).isEqualTo(16384 / 65535.0);
        assertThat(p1.y()).isEqualTo(49151 / 65535.0);
        assertThat(p1.x()).isCloseTo(0.25, within(1.0 / 65535));
        assertThat(p1.y()).isCloseTo(0.75, within(1.0 / 65535));
        assertThat(p1.topic()).isEqualTo(7);
        MapLookup.Point p2 = m.find(K2);
        assertThat(p2.x()).isEqualTo(1.0);
        assertThat(p2.y()).isEqualTo(0.0);
        assertThat(p2.topic()).isEqualTo(65535);
        assertThat(m.find(UUID.fromString("00000000-0000-5000-8000-000000000000"))).isNull();
    }

    @Test
    void fixtureWriter_producesTheGoldenBytes() {
        byte[] written = LookupFixtureWriter.write("g0", List.of(
                new LookupFixtureWriter.Entry(K2, 1.0, 0.0, 65535),
                new LookupFixtureWriter.Entry(K1, 0.25, 0.75, 7)));
        assertThat(HexFormat.of().formatHex(written)).isEqualTo(GOLDEN_HEX);
    }

    @Test
    void manyPages_allFound_andMissingNotFound() {
        List<LookupFixtureWriter.Entry> entries = new ArrayList<>();
        for (int p = 1; p <= 500; p++) {
            entries.add(new LookupFixtureWriter.Entry(
                    UUID.fromString(UuidV5.forPage("6f1c0c3e-1111-4222-8333-444455556666", p)),
                    p / 500.0, 1 - p / 500.0, p % 1000));
        }
        MapLookup m = MapLookup.parse(LookupFixtureWriter.write("g1", entries), "g1");
        for (int p = 1; p <= 500; p++) {
            MapLookup.Point pt = m.find(UUID.fromString(UuidV5.forPage("6f1c0c3e-1111-4222-8333-444455556666", p)));
            assertThat(pt).as("page %d", p).isNotNull();
            assertThat(pt.topic()).isEqualTo(p % 1000);
            assertThat(pt.x()).isCloseTo(p / 500.0, within(1.0 / 65535));
        }
        assertThat(m.find(UUID.fromString(UuidV5.forPage("6f1c0c3e-1111-4222-8333-444455556666", 501)))).isNull();
    }

    @Test
    void emptyFile_isValid_andFindsNothing() {
        MapLookup m = MapLookup.parse(LookupFixtureWriter.write("g2", List.of()), "g2");
        assertThat(m.size()).isZero();
        assertThat(m.find(K1)).isNull();
    }

    @Test
    void formatErrors_areRejected() {
        byte[] good = HexFormat.of().parseHex(GOLDEN_HEX);

        byte[] badMagic = good.clone();
        badMagic[0] = 'X';
        assertThatThrownBy(() -> MapLookup.parse(badMagic, null)).hasMessageContaining("magic");

        byte[] badVersion = good.clone();
        badVersion[4] = 2;
        assertThatThrownBy(() -> MapLookup.parse(badVersion, null)).hasMessageContaining("version 2");

        byte[] badEntry = good.clone();
        badEntry[6] = 21;
        assertThatThrownBy(() -> MapLookup.parse(badEntry, null)).hasMessageContaining("entry size");

        assertThatThrownBy(() -> MapLookup.parse(good, "g1")).hasMessageContaining("expected 'g1'");

        byte[] truncated = java.util.Arrays.copyOf(good, 75);
        assertThatThrownBy(() -> MapLookup.parse(truncated, null)).hasMessageContaining("header says 76");

        byte[] unsorted = good.clone();   // swap the two entries
        System.arraycopy(good, 32, unsorted, 54, 22);
        System.arraycopy(good, 54, unsorted, 32, 22);
        assertThatThrownBy(() -> MapLookup.parse(unsorted, null)).hasMessageContaining("not strictly sorted");
    }

    @Test
    void holder_loadsCurrent_swapsOnChange_andKeepsOldOnBadFile(@TempDir Path root) throws Exception {
        MapLookupHolder h = holder(root);
        refresh(h);
        assertThat(h.current()).as("no pointer yet").isNull();

        LookupFixtureWriter.writeGeneration(root, "g1",
                List.of(new LookupFixtureWriter.Entry(K1, 0.5, 0.5, 1)), true);
        refresh(h);
        assertThat(h.current().generation()).isEqualTo("g1");

        // A new generation whose file is corrupt: the old map stays live.
        Path g2 = LookupFixtureWriter.writeGeneration(root, "g2",
                List.of(new LookupFixtureWriter.Entry(K1, 0.1, 0.1, 2)), true);
        Files.write(g2, new byte[]{1, 2, 3});
        refresh(h);
        assertThat(h.current().generation()).isEqualTo("g1");

        // A good g3 swaps in.
        LookupFixtureWriter.writeGeneration(root, "g3",
                List.of(new LookupFixtureWriter.Entry(K1, 0.9, 0.1, 3)), true);
        refresh(h);
        assertThat(h.current().generation()).isEqualTo("g3");
        assertThat(h.current().find(K1).topic()).isEqualTo(3);

        // A pointer with a path in it is refused.
        Files.writeString(root.resolve("current"), "../etc\n");
        refresh(h);
        assertThat(h.current().generation()).isEqualTo("g3");
    }

    static MapLookupHolder holder(Path root) throws Exception {
        MapLookupHolder h = new MapLookupHolder();
        Field f = MapLookupHolder.class.getDeclaredField("root");
        f.setAccessible(true);
        f.set(h, root.toString());
        return h;
    }

    static void refresh(MapLookupHolder h) throws Exception {
        Method m = MapLookupHolder.class.getDeclaredMethod("refresh");
        m.setAccessible(true);
        m.invoke(h);
    }
}
