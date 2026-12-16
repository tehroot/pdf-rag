package org.hayden.search;

import org.hayden.search.overlay.QueryVectorCache;
import org.junit.jupiter.api.Test;

import java.util.Set;
import java.util.concurrent.atomic.AtomicLong;

import static org.assertj.core.api.Assertions.assertThat;

class QueryVectorCacheTest {

    private static final Set<QueryVectorCache.PageKey> PAGES = Set.of(new QueryVectorCache.PageKey("d", 1));

    @Test
    void entryExpiresAfterTheTtl() {
        AtomicLong now = new AtomicLong(1_000);
        QueryVectorCache c = new QueryVectorCache(600_000, 10, now::get);
        c.put("r1", "kb", new float[][]{{1f}}, PAGES);

        now.addAndGet(600_000);
        assertThat(c.get("r1")).isInstanceOf(QueryVectorCache.Found.class);
        now.addAndGet(1);
        assertThat(c.get("r1")).isInstanceOf(QueryVectorCache.Expired.class);
        assertThat(c.size()).isZero();
    }

    @Test
    void leastRecentlyUsedEntryLeavesAtTheCap() {
        QueryVectorCache c = new QueryVectorCache(600_000, 2, () -> 0L);
        c.put("r1", "kb", null, PAGES);
        c.put("r2", "kb", null, PAGES);
        c.get("r1");                        // r1 is now the most recent
        c.put("r3", "kb", null, PAGES);     // r2 leaves

        assertThat(c.get("r2")).isInstanceOf(QueryVectorCache.Expired.class);
        assertThat(c.get("r1")).isInstanceOf(QueryVectorCache.Found.class);
        assertThat(c.get("r3")).isInstanceOf(QueryVectorCache.Found.class);
    }

    @Test
    void unknownRequestId_isExpired() {
        assertThat(new QueryVectorCache(1, 1, () -> 0L).get("nope")).isInstanceOf(QueryVectorCache.Expired.class);
    }
}
