package org.hayden.search;

import org.hayden.search.map.MapLookup;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.UUID;

/**
 * Test-only writer of lookup.bin v1, written from the table in corpus map plan
 * §4.2 (not from the reader), so the reader is tested against the format.
 * u = round(65535 · x); entries sorted by key in unsigned byte order.
 */
public final class LookupFixtureWriter {

    public record Entry(UUID key, double x, double y, int topic) {
    }

    private LookupFixtureWriter() {
    }

    public static byte[] write(String generation, List<Entry> entries) {
        byte[] gen = generation.getBytes(StandardCharsets.US_ASCII);
        if (gen.length > 16) throw new IllegalArgumentException("generation id > 16 bytes");
        List<Entry> sorted = new ArrayList<>(entries);
        sorted.sort((a, b) -> Arrays.compareUnsigned(MapLookup.keyBytes(a.key()), MapLookup.keyBytes(b.key())));
        ByteBuffer b = ByteBuffer.allocate(32 + 22 * sorted.size()).order(ByteOrder.LITTLE_ENDIAN);
        b.put(new byte[]{'C', 'M', 'L', 'K'});
        b.putShort((short) 1);
        b.putShort((short) 22);
        b.put(Arrays.copyOf(gen, 16));
        b.putLong(sorted.size());
        for (Entry e : sorted) {
            b.put(MapLookup.keyBytes(e.key()));
            b.putShort((short) Math.round(65535 * e.x()));
            b.putShort((short) Math.round(65535 * e.y()));
            b.putShort((short) e.topic());
        }
        return b.array();
    }

    /** Writes {@code <root>/<g>/lookup.bin} and, if {@code makeCurrent}, {@code <root>/current}. */
    public static Path writeGeneration(Path root, String generation, List<Entry> entries, boolean makeCurrent)
            throws IOException {
        Path dir = Files.createDirectories(root.resolve(generation));
        Path file = dir.resolve("lookup.bin");
        Files.write(file, write(generation, entries));
        if (makeCurrent) Files.writeString(root.resolve("current"), generation + "\n");
        return file;
    }
}
