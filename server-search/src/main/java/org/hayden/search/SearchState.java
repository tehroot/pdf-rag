package org.hayden.search;

import jakarta.annotation.PostConstruct;
import jakarta.enterprise.context.ApplicationScoped;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.search.overlay.QueryVectorCache;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Semaphore;
import java.util.function.BooleanSupplier;

/** Process-wide state: the overlay query cache and the two slot pools. */
@ApplicationScoped
public class SearchState {

    @ConfigProperty(name = "search.overlay.cache-ttl-seconds", defaultValue = "600")
    long cacheTtlSeconds;

    @ConfigProperty(name = "search.overlay.cache-max-entries", defaultValue = "2000")
    int cacheMaxEntries;

    @ConfigProperty(name = "search.limits.search-slots", defaultValue = "2")
    int searchSlots;

    @ConfigProperty(name = "search.limits.page-slots", defaultValue = "2")
    int pageSlots;

    /** How long the per-KB visual-index flag ({@code <kb>_pages} exists) stays cached. */
    static final long VISUAL_FLAG_TTL_MS = 60_000;

    QueryVectorCache cache;
    Semaphore search;
    Semaphore page;
    private final Map<String, long[]> visualFlags = new ConcurrentHashMap<>();   // kb → {expiresMs, 0|1}

    @PostConstruct
    void init() {
        cache = new QueryVectorCache(cacheTtlSeconds * 1000, cacheMaxEntries, System::currentTimeMillis);
        search = new Semaphore(Math.max(1, searchSlots));
        page = new Semaphore(Math.max(1, pageSlots));
    }

    public QueryVectorCache cache() {
        return cache;
    }

    /** Search pool: equal to the agent's slot count (public-search v1 §3.3). */
    public Semaphore searchSlots() {
        return search;
    }

    /**
     * The KB has a visual index (the {@code <kb>_pages} capability flag), cached
     * for {@link #VISUAL_FLAG_TTL_MS}. On a lookup failure the last value stays,
     * else false.
     */
    public boolean visualIndex(String kb, BooleanSupplier lookup) {
        long now = System.currentTimeMillis();
        long[] e = visualFlags.get(kb);
        if (e != null && now < e[0]) return e[1] == 1;
        boolean v;
        try {
            v = lookup.getAsBoolean();
        } catch (RuntimeException ex) {
            return e != null && e[1] == 1;
        }
        visualFlags.put(kb, new long[]{now + VISUAL_FLAG_TTL_MS, v ? 1 : 0});
        return v;
    }

    /** Page image + overlay pool (cold tank reads). */
    public Semaphore pageSlots() {
        return page;
    }
}
