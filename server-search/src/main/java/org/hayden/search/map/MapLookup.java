package org.hayden.search.map;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.UUID;

/**
 * Reader of {@code lookup.bin} format version 1 (corpus map plan §4.2, the
 * P1/P2 interface). Immutable; one instance per map generation.
 *
 * <p>Header (32 B, little-endian): magic {@code CMLK}, u16 version = 1, u16
 * entry size = 22, 16 B ASCII generation id (zero-padded), u64 entry count N.
 * Entries (22 B each), sorted by key in unsigned byte order: 16 B key (the page
 * point UUID, bytes in canonical hex order), u16 x, u16 y (fixed point,
 * value / 65535), u16 topic.
 */
public final class MapLookup {

    public static final int HEADER_BYTES = 32;
    public static final int ENTRY_BYTES = 22;
    public static final int VERSION = 1;
    private static final byte[] MAGIC = {'C', 'M', 'L', 'K'};

    /** A decoded entry: map space [0, 1], x to the right, y down. */
    public record Point(double x, double y, int topic) {
    }

    private final String generation;
    private final ByteBuffer entries;   // little-endian view, position 0 = first entry
    private final int count;

    private MapLookup(String generation, ByteBuffer entries, int count) {
        this.generation = generation;
        this.entries = entries;
        this.count = count;
    }

    public String generation() {
        return generation;
    }

    public int size() {
        return count;
    }

    /** Read and check a whole file. {@code expectedGeneration} null = do not check. */
    public static MapLookup load(Path file, String expectedGeneration) throws IOException {
        return parse(Files.readAllBytes(file), expectedGeneration);
    }

    /**
     * Parse and check the bytes of a file. Throws {@link IllegalArgumentException}
     * on any format error: a bad file must never replace a good map.
     */
    public static MapLookup parse(byte[] bytes, String expectedGeneration) {
        if (bytes.length < HEADER_BYTES) {
            throw new IllegalArgumentException("lookup.bin: " + bytes.length + " bytes, header needs 32");
        }
        ByteBuffer b = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN);
        if (!Arrays.equals(Arrays.copyOfRange(bytes, 0, 4), MAGIC)) {
            throw new IllegalArgumentException("lookup.bin: bad magic");
        }
        int version = Short.toUnsignedInt(b.getShort(4));
        if (version != VERSION) {
            throw new IllegalArgumentException("lookup.bin: format version " + version + ", reader knows 1");
        }
        int entrySize = Short.toUnsignedInt(b.getShort(6));
        if (entrySize != ENTRY_BYTES) {
            throw new IllegalArgumentException("lookup.bin: entry size " + entrySize + ", expected 22");
        }
        int end = 8;
        while (end < 24 && bytes[end] != 0) end++;
        for (int i = end; i < 24; i++) {
            if (bytes[i] != 0) throw new IllegalArgumentException("lookup.bin: generation id not zero-padded");
        }
        String gen = new String(bytes, 8, end - 8, StandardCharsets.US_ASCII);
        if (gen.isEmpty()) {
            throw new IllegalArgumentException("lookup.bin: empty generation id");
        }
        if (expectedGeneration != null && !expectedGeneration.equals(gen)) {
            throw new IllegalArgumentException("lookup.bin: generation '" + gen
                    + "' in the header, expected '" + expectedGeneration + "'");
        }
        long n = b.getLong(24);
        if (n < 0 || n > Integer.MAX_VALUE / ENTRY_BYTES) {
            throw new IllegalArgumentException("lookup.bin: entry count " + Long.toUnsignedString(n) + " out of range");
        }
        long expectedLen = HEADER_BYTES + n * ENTRY_BYTES;
        if (bytes.length != expectedLen) {
            throw new IllegalArgumentException("lookup.bin: " + bytes.length + " bytes, header says " + expectedLen);
        }
        // Strictly increasing keys (unsigned byte order): binary search depends on it.
        for (int i = 1; i < n; i++) {
            int prev = HEADER_BYTES + (i - 1) * ENTRY_BYTES;
            int cur = prev + ENTRY_BYTES;
            if (Arrays.compareUnsigned(bytes, prev, prev + 16, bytes, cur, cur + 16) >= 0) {
                throw new IllegalArgumentException("lookup.bin: keys not strictly sorted at entry " + i);
            }
        }
        ByteBuffer entries = ByteBuffer.wrap(bytes, HEADER_BYTES, (int) (n * ENTRY_BYTES))
                .slice().order(ByteOrder.LITTLE_ENDIAN);
        return new MapLookup(gen, entries.asReadOnlyBuffer().order(ByteOrder.LITTLE_ENDIAN), (int) n);
    }

    /** The 16 key bytes of a UUID, in the order of its canonical hex string. */
    public static byte[] keyBytes(UUID id) {
        return ByteBuffer.allocate(16).order(ByteOrder.BIG_ENDIAN)
                .putLong(id.getMostSignificantBits())
                .putLong(id.getLeastSignificantBits())
                .array();
    }

    /** The point of a page point id, or null ("not on map"). */
    public Point find(UUID pagePointId) {
        byte[] key = keyBytes(pagePointId);
        byte[] probe = new byte[16];
        int lo = 0, hi = count - 1;
        while (lo <= hi) {
            int mid = (lo + hi) >>> 1;
            int off = mid * ENTRY_BYTES;
            entries.get(off, probe);
            int c = Arrays.compareUnsigned(probe, key);
            if (c < 0) {
                lo = mid + 1;
            } else if (c > 0) {
                hi = mid - 1;
            } else {
                int ux = Short.toUnsignedInt(entries.getShort(off + 16));
                int uy = Short.toUnsignedInt(entries.getShort(off + 18));
                int topic = Short.toUnsignedInt(entries.getShort(off + 20));
                return new Point(ux / 65535.0, uy / 65535.0, topic);
            }
        }
        return null;
    }
}
