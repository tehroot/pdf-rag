package org.hayden.search;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;
import org.jboss.logging.Logger;

import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.FileTime;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Hot-reloaded document access policy for {@code server-search}.
 *
 * <p>Supports excluding both specific documents ({@code exclude_doc_ids},
 * {@code exclude_filenames}) and categories ({@code exclude_sources},
 * {@code exclude_visibility}) per access tier ({@code public},
 * {@code authenticated}).
 *
 * <p>Fail-closed semantics:
 * <ul>
 *   <li>When {@code search.access.policy-file} is unset/blank, policy is a no-op.</li>
 *   <li>When configured, any omitted or unrecognized tier maps to {@code default_tier}
 *       (default {@code "public"}).</li>
 *   <li>If initial policy loading or category resolution fails, requests fail closed
 *       (blocked / {@link ErrorCode#BACKEND_UNAVAILABLE}) rather than silently leaking
 *       restricted documents. Subsequent reload errors keep the last valid snapshot.</li>
 * </ul>
 */
@ApplicationScoped
public class AccessPolicy {

    private static final Logger LOG = Logger.getLogger(AccessPolicy.class);
    public static final String TIER_PUBLIC = "public";
    public static final String TIER_AUTHENTICATED = "authenticated";
    public static final Set<String> KNOWN_TIERS = Set.of(TIER_PUBLIC, TIER_AUTHENTICATED);
    static final int FACET_LIMIT = 200_000;

    @Inject
    QdrantClient qdrant;

    @Inject
    ObjectMapper objectMapper;

    @ConfigProperty(name = "search.public.kbs")
    List<String> publicKbs;

    @ConfigProperty(name = "search.access.policy-file")
    Optional<String> policyFile = Optional.empty();

    @ConfigProperty(name = "search.access.poll-seconds", defaultValue = "30")
    long pollSeconds = 30;

    private final AtomicReference<Snapshot> current = new AtomicReference<>(Snapshot.OPEN);
    private volatile FileTime lastMtime;
    private volatile long lastCategoryResolveMs;
    private ScheduledExecutorService poller;

    @PostConstruct
    void start() {
        String path = configuredPath();
        if (path.isEmpty()) {
            current.set(Snapshot.OPEN);
            return;
        }
        reload(true);
        if (pollSeconds > 0) {
            poller = Executors.newSingleThreadScheduledExecutor(r -> {
                Thread t = new Thread(r, "access-policy-poll");
                t.setDaemon(true);
                return t;
            });
            poller.scheduleWithFixedDelay(() -> {
                try {
                    reload(false);
                } catch (Throwable t) {
                    LOG.errorf(t, "access policy poll failed; keeping previous snapshot");
                }
            }, pollSeconds, pollSeconds, TimeUnit.SECONDS);
        }
    }

    @PreDestroy
    void stop() {
        if (poller != null) {
            poller.shutdownNow();
        }
    }

    /** Normalize an optional caller tier (null/blank -> public; unknown -> public). */
    public static String normalizeTier(String raw) {
        if (raw == null || raw.isBlank()) {
            return TIER_PUBLIC;
        }
        String t = raw.trim().toLowerCase(Locale.ROOT);
        return KNOWN_TIERS.contains(t) ? t : TIER_PUBLIC;
    }

    /** Qdrant filter map for {@code POST /v1/search}, or {@code null} when unrestricted. */
    public Map<String, Object> searchFilter(String kb, String tier) {
        Snapshot snap = current.get();
        if (snap.failClosed) {
            throw new ApiException(ErrorCode.BACKEND_UNAVAILABLE, "access policy unavailable");
        }
        TierRules rules = snap.rulesFor(tier);
        return rules == null ? null : rules.qdrantFilter();
    }

    /** True if {@code docId} must not be exposed to {@code tier} on {@code kb} (fail-closed). */
    public boolean isDocBlocked(String kb, String docId, String tier) {
        Snapshot snap = current.get();
        if (snap.failClosed) {
            return true;
        }
        if (docId == null || docId.isBlank()) {
            return false;
        }
        TierRules rules = snap.rulesFor(tier);
        if (rules == null) {
            return false;
        }
        Set<String> byKb = rules.blockedDocIdsByKb().get(kb);
        if (byKb != null && byKb.contains(docId)) {
            return true;
        }
        return rules.explicitDocIds().contains(docId);
    }

    /** Package-private hook for tests and forced refresh. */
    void reload(boolean initial) {
        String pathStr = configuredPath();
        if (pathStr.isEmpty()) {
            current.set(Snapshot.OPEN);
            return;
        }
        Path p = Path.of(pathStr);
        try {
            FileTime mtime = Files.getLastModifiedTime(p);
            long now = System.currentTimeMillis();
            Snapshot prev = current.get();
            boolean fileChanged = lastMtime == null || !lastMtime.equals(mtime);
            boolean periodicCategoryRefresh = prev.hasDynamicRules && (now - lastCategoryResolveMs >= Math.max(30_000L, pollSeconds * 1000L));
            if (!initial && !fileChanged && !periodicCategoryRefresh && !prev.failClosed) {
                return;
            }
            PolicyFile parsed = objectMapper.readValue(Files.readAllBytes(p), PolicyFile.class);
            Snapshot next = compile(parsed);
            current.set(next);
            lastMtime = mtime;
            lastCategoryResolveMs = now;
            if (initial || fileChanged) {
                LOG.infof("access policy loaded from %s (tiers=%s, dynamic=%s)",
                        pathStr, next.tiers.keySet(), next.hasDynamicRules);
            }
        } catch (Exception e) {
            if (initial) {
                LOG.errorf(e, "access policy initial load FAILED (%s); failing CLOSED until fixed", pathStr);
                current.set(Snapshot.FAIL_CLOSED);
            } else {
                LOG.errorf(e, "access policy reload failed (%s); retaining previous snapshot", pathStr);
            }
        }
    }

    private Snapshot compile(PolicyFile pf) {
        if (pf == null || pf.tiers == null || pf.tiers.isEmpty()) {
            return Snapshot.OPEN;
        }
        String defTier = normalizeTier(pf.defaultTier);
        Map<String, TierRules> compiled = new LinkedHashMap<>();
        boolean anyDynamic = false;
        List<String> kbs = (publicKbs == null || publicKbs.isEmpty()) ? List.of("dtic_archive") : publicKbs;

        for (Map.Entry<String, TierSpec> e : pf.tiers.entrySet()) {
            String tierName = e.getKey().trim().toLowerCase(Locale.ROOT);
            TierSpec spec = e.getValue() == null ? new TierSpec() : e.getValue();

            Set<String> explicitDocIds = cleanSet(spec.excludeDocIds);
            Set<String> filenames = cleanSet(spec.excludeFilenames);
            Set<String> sources = cleanSet(spec.excludeSources);
            Set<String> visibilities = cleanSet(spec.excludeVisibility);

            boolean dynamic = !filenames.isEmpty() || !sources.isEmpty() || !visibilities.isEmpty();
            if (dynamic) {
                anyDynamic = true;
            }

            Map<String, Object> excl = new LinkedHashMap<>();
            if (!explicitDocIds.isEmpty()) excl.put("doc_id", explicitDocIds);
            if (!filenames.isEmpty()) excl.put("filename", filenames);
            if (!sources.isEmpty()) excl.put("source", sources);
            if (!visibilities.isEmpty()) excl.put("visibility", visibilities);
            Map<String, Object> qFilter = QdrantClient.mustNotFilter(excl);

            Map<String, Set<String>> blockedByKb = new LinkedHashMap<>();
            for (String kb : kbs) {
                Set<String> ids = new LinkedHashSet<>(explicitDocIds);
                if (dynamic && qdrant != null) {
                    if (!filenames.isEmpty()) {
                        ids.addAll(resolveDocIds(kb, Map.of("filename", filenames)));
                    }
                    if (!sources.isEmpty()) {
                        ids.addAll(resolveDocIds(kb, Map.of("source", sources)));
                    }
                    if (!visibilities.isEmpty()) {
                        ids.addAll(resolveDocIds(kb, Map.of("visibility", visibilities)));
                    }
                }
                blockedByKb.put(kb, Set.copyOf(ids));
            }
            compiled.put(tierName, new TierRules(qFilter, Set.copyOf(explicitDocIds), Map.copyOf(blockedByKb)));
        }
        return new Snapshot(false, defTier, Map.copyOf(compiled), anyDynamic);
    }

    private Set<String> resolveDocIds(String kb, Map<String, Object> filter) {
        // Query chunk collection first (has filename/source/visibility), plus pages collection to be complete.
        Set<String> ids = new LinkedHashSet<>();
        ids.addAll(qdrant.facetValues(kb, "doc_id", filter, FACET_LIMIT));
        String pagesCol = ColPaliPipeline.pagesCollectionName(kb);
        try {
            ids.addAll(qdrant.facetValues(pagesCol, "doc_id", filter, FACET_LIMIT));
        } catch (Exception e) {
            LOG.debugf("facet on %s skipped: %s", pagesCol, e.getMessage());
        }
        return ids;
    }

    private String configuredPath() {
        return policyFile == null ? "" : policyFile.orElse("").trim();
    }

    private static Set<String> cleanSet(Collection<String> in) {
        if (in == null || in.isEmpty()) {
            return Set.of();
        }
        Set<String> out = new LinkedHashSet<>();
        for (String s : in) {
            if (s != null && !s.isBlank()) {
                out.add(s.trim());
            }
        }
        return out;
    }

    record TierRules(Map<String, Object> qdrantFilter,
                     Set<String> explicitDocIds,
                     Map<String, Set<String>> blockedDocIdsByKb) {
    }

    private record Snapshot(boolean failClosed,
                            String defaultTier,
                            Map<String, TierRules> tiers,
                            boolean hasDynamicRules) {
        static final Snapshot OPEN = new Snapshot(false, TIER_PUBLIC, Map.of(), false);
        static final Snapshot FAIL_CLOSED = new Snapshot(true, TIER_PUBLIC, Map.of(), false);

        TierRules rulesFor(String tier) {
            String key = normalizeTier(tier);
            TierRules r = tiers.get(key);
            return r != null ? r : tiers.get(defaultTier);
        }
    }

    @JsonIgnoreProperties(ignoreUnknown = false)
    static class PolicyFile {
        @JsonProperty("default_tier")
        public String defaultTier;

        @JsonProperty("tiers")
        public Map<String, TierSpec> tiers;
    }

    @JsonIgnoreProperties(ignoreUnknown = false)
    static class TierSpec {
        @JsonProperty("exclude_doc_ids")
        public List<String> excludeDocIds;

        @JsonProperty("exclude_filenames")
        public List<String> excludeFilenames;

        @JsonProperty("exclude_sources")
        public List<String> excludeSources;

        @JsonProperty("exclude_visibility")
        public List<String> excludeVisibility;
    }
}
