package org.hayden.search.overlay;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.function.LongSupplier;

/**
 * request_id → the visual query vectors of that search and the pages of its
 * hits (corpus map O1b; coordinator change A, 2026-12-15). The overlay serves
 * only a page that is the {@code page} of a hit of that request. LRU with a TTL;
 * the size cap bounds memory (at most 64 × 320 floats per entry, 80 KB).
 */
public final class QueryVectorCache {

    /** A (doc_id, page) pair of a hit. */
    public record PageKey(String docId, int page) {
    }

    public record Entry(String kb, float[][] visual, Set<PageKey> hitPages, long createdMs) {
    }

    /** Result of a lookup: EXPIRED when the request id is unknown or too old. */
    public sealed interface Lookup permits Found, Expired {
    }

    public record Found(Entry entry) implements Lookup {
    }

    public record Expired() implements Lookup {
    }

    private final long ttlMs;
    private final int maxEntries;
    private final LongSupplier clock;
    private final LinkedHashMap<String, Entry> map;

    public QueryVectorCache(long ttlMs, int maxEntries, LongSupplier clockMs) {
        this.ttlMs = ttlMs;
        this.maxEntries = maxEntries;
        this.clock = clockMs;
        this.map = new LinkedHashMap<>(16, 0.75f, true) {
            @Override
            protected boolean removeEldestEntry(Map.Entry<String, QueryVectorCache.Entry> eldest) {
                return size() > QueryVectorCache.this.maxEntries;
            }
        };
    }

    public synchronized void put(String requestId, String kb, float[][] visual, Set<PageKey> hitPages) {
        map.put(requestId, new Entry(kb, visual, Set.copyOf(hitPages), clock.getAsLong()));
    }

    public synchronized Lookup get(String requestId) {
        Entry e = map.get(requestId);
        if (e == null) return new Expired();
        if (clock.getAsLong() - e.createdMs() > ttlMs) {
            map.remove(requestId);
            return new Expired();
        }
        return new Found(e);
    }

    public synchronized int size() {
        return map.size();
    }
}
