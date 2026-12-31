package org.hayden.search;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.backend.qdrant.Embedder;
import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;
import org.jboss.logging.Logger;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.FileTime;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.regex.Pattern;

/**
 * Semantic + lexical query flagging engine backed by the live EmbeddingGemma 2
 * query vector, with JSONL audit logging and geographic origin mapping.
 *
 * <p>Behavior:
 * <ul>
 *   <li>Evaluates ALL queries ({@code public} and {@code authenticated}) against
 *       curated exemplars, optional precomputed category centroids, and optional
 *       exact-match regex keywords.</li>
 *   <li>Logs every flagged query (and optionally all queries when
 *       {@code audit_all_queries: true}) with country/region/city/geo_region to
 *       {@code search.query-flag.audit-log}.</li>
 *   <li>Blocks flagged {@code public} queries (HTTP 403 {@link ErrorCode#AUTH_REQUIRED})
 *       before Qdrant or ColPali runs when any matched category sets
 *       {@code block_public: true}. Never blocks {@code authenticated} queries.</li>
 *   <li>Fail-closed on initial policy load error when configured; subsequent reload
 *       errors retain the last valid snapshot.</li>
 * </ul>
 */
@ApplicationScoped
public class QueryFlagEngine {

    private static final Logger LOG = Logger.getLogger(QueryFlagEngine.class);
    static final double DEFAULT_THRESHOLD = 0.68;

    @Inject
    Embedder embedder;

    @Inject
    ObjectMapper objectMapper;

    @Inject
    GeoRegionMapper geo;

    @ConfigProperty(name = "search.query-flag.policy-file")
    Optional<String> policyFile = Optional.empty();

    @ConfigProperty(name = "search.query-flag.poll-seconds", defaultValue = "30")
    long pollSeconds = 30;

    @ConfigProperty(name = "search.query-flag.audit-log")
    Optional<String> auditLogPath = Optional.empty();

    private final AtomicReference<Snapshot> current = new AtomicReference<>(Snapshot.DISABLED);
    private final Object auditLock = new Object();
    private volatile FileTime lastMtime;
    private ScheduledExecutorService poller;

    @PostConstruct
    void start() {
        String path = configuredPolicyPath();
        if (path.isEmpty()) {
            current.set(Snapshot.DISABLED);
            return;
        }
        reload(true);
        if (pollSeconds > 0) {
            poller = Executors.newSingleThreadScheduledExecutor(r -> {
                Thread t = new Thread(r, "query-flag-policy-poll");
                t.setDaemon(true);
                return t;
            });
            poller.scheduleWithFixedDelay(() -> {
                try {
                    reload(false);
                } catch (Throwable t) {
                    LOG.errorf(t, "query flag policy poll failed; keeping previous snapshot");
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

    /** True when either a flag policy or an audit log is active. */
    public boolean isActive() {
        return !configuredPolicyPath().isEmpty() || !configuredAuditPath().isEmpty();
    }

    /**
     * Evaluate a query using its live text embedding vector, emit the audit log
     * record with geographic origin, and enforce public-tier gating.
     */
    public Decision evaluate(String requestId, String kb, String query, float[] queryVec,
                             String accessTier, GeoRegionMapper.RawOrigin bodyOrigin,
                             GeoRegionMapper.RawOrigin headerOrigin) {
        String tier = AccessPolicy.normalizeTier(accessTier);
        GeoRegionMapper.ResolvedOrigin origin = geo == null
                ? new GeoRegionMapper.ResolvedOrigin("UNKNOWN", "Unknown", null, null, "Unknown")
                : geo.resolve(bodyOrigin, headerOrigin);

        Snapshot snap = current.get();
        if (snap.failClosed) {
            writeAudit(requestId, kb, tier, true, AccessPolicy.TIER_PUBLIC.equals(tier),
                    "fail_closed", List.of(), origin, query);
            if (AccessPolicy.TIER_PUBLIC.equals(tier)) {
                throw new ApiException(ErrorCode.BACKEND_UNAVAILABLE, "query flag policy unavailable");
            }
            return new Decision(false, false, List.of(), origin);
        }

        if (!snap.enabled) {
            if (!configuredAuditPath().isEmpty()) {
                writeAudit(requestId, kb, tier, false, false, "allowed", List.of(), origin, query);
            }
            return new Decision(false, false, List.of(), origin);
        }

        float[] qUnit = normalize(queryVec);
        List<CategoryMatch> matches = new ArrayList<>();
        boolean shouldBlockPublic = false;

        for (CompiledCategory cat : snap.categories) {
            double bestScore = -1.0;
            String via = null;
            String detail = null;

            for (Pattern kw : cat.keywords) {
                var m = kw.matcher(query);
                if (m.find()) {
                    bestScore = 1.0;
                    via = "keyword";
                    detail = m.group();
                    break;
                }
            }
            if (qUnit != null && cat.prototypes.length > 0) {
                double maxCos = -1.0;
                for (float[] proto : cat.prototypes) {
                    if (proto.length == qUnit.length) {
                        double c = dot(qUnit, proto);
                        if (c > maxCos) maxCos = c;
                    }
                }
                if (maxCos >= cat.threshold && maxCos > bestScore) {
                    bestScore = maxCos;
                    via = "semantic";
                    detail = null;
                }
            }
            if (via != null) {
                matches.add(new CategoryMatch(cat.name, round4(bestScore), via, detail, cat.blockPublic));
                if (cat.blockPublic) {
                    shouldBlockPublic = true;
                }
            }
        }
        matches.sort(Comparator.comparingDouble(CategoryMatch::score).reversed());

        boolean flagged = !matches.isEmpty();
        boolean isPublic = AccessPolicy.TIER_PUBLIC.equals(tier);
        boolean blocked = flagged && shouldBlockPublic && isPublic;
        String action;
        if (blocked) {
            action = "blocked_public";
        } else if (flagged) {
            action = isPublic ? "flagged_public_audit" : "flagged_authenticated_allowed";
        } else {
            action = "allowed";
        }

        if (flagged || snap.auditAllQueries) {
            writeAudit(requestId, kb, tier, flagged, blocked, action, matches, origin, query);
        }
        if (flagged) {
            CategoryMatch top = matches.get(0);
            LOG.infof("query_flag action=%s tier=%s cat=%s score=%.4f via=%s country=%s region=%s geo=%s req=%s",
                    action, tier, top.category(), top.score(), top.via(),
                    origin.country(), origin.region() == null ? "-" : origin.region(),
                    origin.geoRegion(), requestId);
        }

        if (blocked) {
            throw new ApiException(ErrorCode.AUTH_REQUIRED);
        }
        return new Decision(flagged, false, List.copyOf(matches), origin);
    }

    /** Package-private reload hook for tests and scheduled refresh. */
    void reload(boolean initial) {
        String pathStr = configuredPolicyPath();
        if (pathStr.isEmpty()) {
            current.set(Snapshot.DISABLED);
            return;
        }
        Path p = Path.of(pathStr);
        try {
            FileTime mtime = Files.getLastModifiedTime(p);
            Snapshot prev = current.get();
            if (!initial && lastMtime != null && lastMtime.equals(mtime) && !prev.failClosed) {
                return;
            }
            PolicyFile pf = objectMapper.readValue(Files.readAllBytes(p), PolicyFile.class);
            Snapshot next = compile(pf);
            current.set(next);
            lastMtime = mtime;
            LOG.infof("query flag policy loaded from %s (categories=%d, audit_all=%s)",
                    pathStr, next.categories.size(), next.auditAllQueries);
        } catch (Exception e) {
            if (initial) {
                LOG.errorf(e, "query flag policy initial load FAILED (%s); failing CLOSED for public tier", pathStr);
                current.set(Snapshot.FAIL_CLOSED);
            } else {
                LOG.errorf(e, "query flag policy reload failed (%s); retaining previous snapshot", pathStr);
            }
        }
    }

    private Snapshot compile(PolicyFile pf) {
        if (pf == null || pf.categories == null || pf.categories.isEmpty()) {
            return new Snapshot(true, false, pf != null && Boolean.TRUE.equals(pf.auditAllQueries), List.of());
        }
        double defaultThresh = (pf.defaultThreshold != null && pf.defaultThreshold > 0.0 && pf.defaultThreshold <= 1.0)
                ? pf.defaultThreshold : DEFAULT_THRESHOLD;
        boolean auditAll = pf.auditAllQueries == null || pf.auditAllQueries;

        // Collect all exemplars across categories so we embed them in one batch call.
        List<String> allExemplars = new ArrayList<>();
        List<int[]> spans = new ArrayList<>();
        for (CategorySpec spec : pf.categories) {
            int start = allExemplars.size();
            if (spec.exemplars != null) {
                for (String ex : spec.exemplars) {
                    if (ex != null && !ex.isBlank()) {
                        allExemplars.add(ex.trim());
                    }
                }
            }
            spans.add(new int[]{start, allExemplars.size()});
        }
        List<float[]> embedded = allExemplars.isEmpty()
                ? List.of()
                : embedder.embedDocuments(allExemplars);

        List<CompiledCategory> compiled = new ArrayList<>(pf.categories.size());
        for (int i = 0; i < pf.categories.size(); i++) {
            CategorySpec spec = pf.categories.get(i);
            String name = (spec.name == null || spec.name.isBlank()) ? "cat_" + i : spec.name.trim();
            double threshold = (spec.threshold != null && spec.threshold > 0.0 && spec.threshold <= 1.0)
                    ? spec.threshold : defaultThresh;
            boolean blockPublic = spec.blockPublic == null || spec.blockPublic;

            List<float[]> protos = new ArrayList<>();
            int[] span = spans.get(i);
            for (int j = span[0]; j < span[1]; j++) {
                float[] norm = normalize(embedded.get(j));
                if (norm != null) protos.add(norm);
            }
            if (spec.centroids != null) {
                for (List<Double> c : spec.centroids) {
                    if (c == null || c.isEmpty()) continue;
                    float[] arr = new float[c.size()];
                    for (int k = 0; k < c.size(); k++) arr[k] = c.get(k).floatValue();
                    float[] norm = normalize(arr);
                    if (norm != null) protos.add(norm);
                }
            }

            List<Pattern> kwPatterns = new ArrayList<>();
            if (spec.keywords != null) {
                for (String kw : spec.keywords) {
                    if (kw != null && !kw.isBlank()) {
                        kwPatterns.add(Pattern.compile(kw.trim(), Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CASE));
                    }
                }
            }
            compiled.add(new CompiledCategory(name, threshold, blockPublic,
                    protos.toArray(new float[0][]), List.copyOf(kwPatterns)));
        }
        return new Snapshot(true, false, auditAll, List.copyOf(compiled));
    }

    private void writeAudit(String requestId, String kb, String tier, boolean flagged, boolean blocked,
                            String action, List<CategoryMatch> matches,
                            GeoRegionMapper.ResolvedOrigin origin, String query) {
        String pathStr = configuredAuditPath();
        if (pathStr.isEmpty()) return;
        try {
            Map<String, Object> rec = new LinkedHashMap<>();
            rec.put("ts", Instant.now().toString());
            rec.put("request_id", requestId);
            rec.put("kb", kb);
            rec.put("access_tier", tier);
            rec.put("flagged", flagged);
            rec.put("blocked", blocked);
            rec.put("action", action);
            if (!matches.isEmpty()) {
                rec.put("top_category", matches.get(0).category());
                rec.put("top_score", matches.get(0).score());
                List<Map<String, Object>> list = new ArrayList<>(matches.size());
                for (CategoryMatch m : matches) {
                    Map<String, Object> cm = new LinkedHashMap<>();
                    cm.put("category", m.category());
                    cm.put("score", m.score());
                    cm.put("via", m.via());
                    if (m.detail() != null) cm.put("detail", m.detail());
                    list.add(cm);
                }
                rec.put("matched_categories", list);
            } else {
                rec.put("matched_categories", List.of());
            }
            rec.put("country", origin.country());
            rec.put("country_name", origin.countryName());
            if (origin.region() != null) rec.put("region", origin.region());
            if (origin.city() != null) rec.put("city", origin.city());
            rec.put("geo_region", origin.geoRegion());
            rec.put("query", query);

            byte[] line = (objectMapper.writeValueAsString(rec) + "\n").getBytes(StandardCharsets.UTF_8);
            Path out = Path.of(pathStr);
            synchronized (auditLock) {
                if (out.getParent() != null) {
                    Files.createDirectories(out.getParent());
                }
                Files.write(out, line, StandardOpenOption.CREATE, StandardOpenOption.APPEND);
            }
        } catch (Exception e) {
            LOG.errorf(e, "failed to append query audit record to %s", pathStr);
        }
    }

    private String configuredPolicyPath() {
        return policyFile == null ? "" : policyFile.orElse("").trim();
    }

    private String configuredAuditPath() {
        return auditLogPath == null ? "" : auditLogPath.orElse("").trim();
    }

    private static float[] normalize(float[] v) {
        if (v == null || v.length == 0) return null;
        double sum = 0.0;
        for (float x : v) sum += (double) x * x;
        double norm = Math.sqrt(sum);
        if (norm < 1e-12) return null;
        float[] out = new float[v.length];
        for (int i = 0; i < v.length; i++) out[i] = (float) (v[i] / norm);
        return out;
    }

    private static double dot(float[] a, float[] b) {
        double s = 0.0;
        for (int i = 0; i < a.length; i++) s += (double) a[i] * b[i];
        return s;
    }

    private static double round4(double v) {
        return Math.round(v * 10000.0) / 10000.0;
    }

    public record CategoryMatch(String category, double score, String via, String detail, boolean blockPublic) {
    }

    public record Decision(boolean flagged, boolean blocked, List<CategoryMatch> matches,
                           GeoRegionMapper.ResolvedOrigin origin) {
    }

    private record CompiledCategory(String name, double threshold, boolean blockPublic,
                                    float[][] prototypes, List<Pattern> keywords) {
    }

    private record Snapshot(boolean enabled, boolean failClosed, boolean auditAllQueries,
                            List<CompiledCategory> categories) {
        static final Snapshot DISABLED = new Snapshot(false, false, false, List.of());
        static final Snapshot FAIL_CLOSED = new Snapshot(true, true, true, List.of());
    }

    @JsonIgnoreProperties(ignoreUnknown = false)
    static class PolicyFile {
        @JsonProperty("default_threshold")
        public Double defaultThreshold;

        @JsonProperty("audit_all_queries")
        public Boolean auditAllQueries;

        @JsonProperty("categories")
        public List<CategorySpec> categories;
    }

    @JsonIgnoreProperties(ignoreUnknown = false)
    static class CategorySpec {
        @JsonProperty("name")
        public String name;

        @JsonProperty("threshold")
        public Double threshold;

        @JsonProperty("block_public")
        public Boolean blockPublic;

        @JsonProperty("exemplars")
        public List<String> exemplars;

        @JsonProperty("centroids")
        public List<List<Double>> centroids;

        @JsonProperty("keywords")
        public List<String> keywords;
    }
}
