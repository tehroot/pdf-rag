package org.hayden.search.map;

import io.quarkus.runtime.Startup;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import jakarta.enterprise.context.ApplicationScoped;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.regex.Pattern;

/**
 * The live map generation (corpus map M5, L3). Reads {@code <root>/current}
 * (one line, for example {@code g1}; the operator writes it with an atomic
 * rename) every {@code search.map.poll-seconds}. On a new value it loads
 * {@code <root>/<g>/lookup.bin} fully, checks it, then swaps it in one step.
 * A bad file or a bad pointer is logged and the old map stays live.
 */
@Startup
@ApplicationScoped
public class MapLookupHolder {

    private static final Logger LOG = Logger.getLogger(MapLookupHolder.class);
    static final Pattern GENERATION = Pattern.compile("^[A-Za-z0-9._-]{1,16}$");

    @ConfigProperty(name = "search.map.root")
    String root;

    @ConfigProperty(name = "search.map.poll-seconds", defaultValue = "30")
    int pollSeconds;

    private final AtomicReference<MapLookup> current = new AtomicReference<>();
    private ScheduledExecutorService poller;

    @PostConstruct
    void init() {
        refresh();
        if (pollSeconds > 0) {
            poller = Executors.newSingleThreadScheduledExecutor(r -> {
                Thread t = new Thread(r, "map-lookup-poll");
                t.setDaemon(true);
                return t;
            });
            poller.scheduleWithFixedDelay(this::refresh, pollSeconds, pollSeconds, TimeUnit.SECONDS);
        }
    }

    @PreDestroy
    void shutdown() {
        if (poller != null) poller.shutdownNow();
    }

    /** The live map, or null when none is loaded (every hit is then "not on map"). */
    public MapLookup current() {
        return current.get();
    }

    /** Check the pointer once; load and swap on a change. Package-private for tests. */
    void refresh() {
        Path base = Path.of(root);
        String gen;
        try {
            gen = Files.readString(base.resolve("current"), StandardCharsets.US_ASCII).trim();
        } catch (NoSuchFileException e) {
            if (current.get() == null) LOG.debugf("no map pointer at %s/current", base);
            return;
        } catch (IOException e) {
            LOG.warnf("map pointer %s/current unreadable: %s", base, e.getMessage());
            return;
        }
        if (!GENERATION.matcher(gen).matches()) {
            LOG.errorf("map pointer %s/current has a bad generation id; the old map stays live", base);
            return;
        }
        MapLookup live = current.get();
        if (live != null && live.generation().equals(gen)) return;
        Path file = base.resolve(gen).resolve("lookup.bin");
        try {
            long t0 = System.nanoTime();
            MapLookup next = MapLookup.load(file, gen);
            current.set(next);
            LOG.infof("map generation %s live: %d entries from %s (%d ms)",
                    gen, next.size(), file, (System.nanoTime() - t0) / 1_000_000);
        } catch (IOException | IllegalArgumentException e) {
            LOG.errorf("map generation %s not loaded (%s); the old map stays live", gen, e.getMessage());
        }
    }
}
