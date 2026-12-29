package org.hayden.backend.qdrant;

import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import jakarta.annotation.PreDestroy;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.ingest.IngestException;
import org.jboss.logging.Logger;

import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Stages a hybrid (dense + BM25 sparse) copy {@code <kb>__lex} from an existing
 * dense-only chunk collection without re-extracting PDFs, re-embedding dense
 * vectors, or changing {@code doc_id}s (so {@code <kb>_pages} stays linked).
 *
 * <p>Uses the exact same {@link SparseEncoder} bean as live ingest (determinism
 * invariant). Excluded from {@code server-search} via {@code quarkus.arc.exclude-types}
 * so the public search service stays strictly read-only.
 */
@ApplicationScoped
public class LexicalBackfillService {

    private static final Logger LOG = Logger.getLogger(LexicalBackfillService.class);

    public static final String STAGING_SUFFIX = "__lex";

    @ConfigProperty(name = "ingest.sparse.backfill.page-size", defaultValue = "1000")
    int pageSize = 1000;

    @ConfigProperty(name = "ingest.sparse.backfill.workers", defaultValue = "4")
    int workers = 4;

    @ConfigProperty(name = "ingest.qdrant.upsert-batch-size", defaultValue = "128")
    int upsertBatchSize = 128;

    @Inject
    QdrantClient qdrant;

    @Inject
    ChunkPipeline chunks;

    @Inject
    SparseEncoder sparse;

    private final Map<String, JobState> jobs = new ConcurrentHashMap<>();
    private final ExecutorService runner = Executors.newCachedThreadPool(r -> {
        Thread t = new Thread(r, "lexical-backfill");
        t.setDaemon(true);
        return t;
    });

    @PreDestroy
    void shutdown() {
        runner.shutdownNow();
    }

    @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
    public record BackfillStatus(
            String kb,
            String stagingCollection,
            String phase,
            int workers,
            long sourceCount,
            long pointsRead,
            long pointsWritten,
            Long stagingCount,
            String startedAt,
            String finishedAt,
            String error) {
    }

    private static final class JobState {
        final String kb;
        final String staging;
        final int workers;
        volatile String phase = "RUNNING";
        volatile long sourceCount = -1L;
        final AtomicLong pointsRead = new AtomicLong();
        final AtomicLong pointsWritten = new AtomicLong();
        volatile Long stagingCount;
        final String startedAt = Instant.now().toString();
        volatile String finishedAt;
        volatile String error;

        JobState(String kb, String staging, int workers) {
            this.kb = kb;
            this.staging = staging;
            this.workers = workers;
        }

        BackfillStatus snapshot() {
            return new BackfillStatus(kb, staging, phase, workers, sourceCount,
                    pointsRead.get(), pointsWritten.get(), stagingCount,
                    startedAt, finishedAt, error);
        }
    }

    /** Thrown when a backfill is already running for the requested KB (mapped to HTTP 409). */
    public static class BackfillConflictException extends RuntimeException {
        public BackfillConflictException(String message) {
            super(message);
        }
    }

    /** Start an asynchronous backfill for {@code kbName} → {@code <kbName>__lex}. */
    public BackfillStatus start(String kbName) {
        validateKbName(kbName);
        int w = effectiveWorkers();
        JobState state = new JobState(kbName, kbName + STAGING_SUFFIX, w);
        JobState existing = jobs.compute(kbName, (k, prev) -> {
            if (prev != null && "RUNNING".equals(prev.phase)) {
                return prev;
            }
            return state;
        });
        if (existing != state) {
            throw new BackfillConflictException("Lexical backfill already running for KB '" + kbName + "'");
        }
        runner.submit(() -> execute(state));
        return state.snapshot();
    }

    /** Current or last backfill status for {@code kbName} (IDLE if never started). */
    public BackfillStatus status(String kbName) {
        JobState st = jobs.get(kbName);
        if (st == null) {
            return new BackfillStatus(kbName, kbName + STAGING_SUFFIX, "IDLE",
                    effectiveWorkers(), 0L, 0L, 0L, null, null, null, null);
        }
        return st.snapshot();
    }

    /** Synchronous execution (used directly by unit tests and inside background jobs). */
    public BackfillStatus runSync(String kbName) {
        validateKbName(kbName);
        JobState state = new JobState(kbName, kbName + STAGING_SUFFIX, effectiveWorkers());
        jobs.put(kbName, state);
        execute(state);
        return state.snapshot();
    }

    private void execute(JobState state) {
        String src = state.kb;
        String dst = state.staging;
        String sparseName = sparse.vectorName();
        long t0 = System.nanoTime();
        try {
            QdrantClient.CollectionInfo srcInfo = qdrant.getCollection(src);
            if (srcInfo == null) {
                throw new IngestException("Source KB collection '" + src + "' does not exist");
            }
            Integer dim = srcInfo.dim();
            if (dim == null || dim <= 0) {
                throw new IngestException("Source KB collection '" + src + "' has no dense vector dim");
            }

            state.sourceCount = qdrant.countExact(src);
            ensureStagingCollection(dst, dim, sparseName);
            qdrant.ensurePayloadIndexes(dst, ChunkPipeline.indexedPayloadFieldsMap());

            LOG.infof("lexical backfill start kb=%s staging=%s sourceCount=%d workers=%d pageSize=%d",
                    src, dst, state.sourceCount, state.workers, pageSize);

            if (state.workers == 1) {
                runShard(src, dst, sparseName, null, null, state);
            } else {
                runParallelShards(src, dst, sparseName, state);
            }

            long dstCount = qdrant.countExact(dst);
            state.stagingCount = dstCount;
            QdrantClient.CollectionInfo dstInfo = qdrant.getCollection(dst);
            if (dstInfo == null || !dstInfo.sparseVectorNames().contains(sparseName)) {
                throw new IngestException("Staging collection '" + dst + "' missing sparse vector '" + sparseName + "'");
            }
            if (dstCount != state.sourceCount) {
                throw new IngestException("Backfill count mismatch: source=" + state.sourceCount
                        + " staging=" + dstCount + " read=" + state.pointsRead.get());
            }

            state.phase = "COMPLETED";
            state.finishedAt = Instant.now().toString();
            double secs = (System.nanoTime() - t0) / 1e9;
            LOG.infof("lexical backfill COMPLETED kb=%s staging=%s points=%d elapsed=%.1fs (%.0f pts/s)",
                    src, dst, dstCount, secs, dstCount / Math.max(secs, 0.001));
        } catch (Exception e) {
            state.phase = "FAILED";
            state.error = e.getMessage() == null ? e.toString() : e.getMessage();
            state.finishedAt = Instant.now().toString();
            LOG.errorf(e, "lexical backfill FAILED kb=%s staging=%s", src, dst);
        }
    }

    private void ensureStagingCollection(String dst, int dim, String sparseName) {
        QdrantClient.CollectionInfo existing = qdrant.getCollection(dst);
        if (existing != null) {
            if (existing.dim() != null && existing.dim() != dim) {
                throw new IngestException("Staging collection '" + dst + "' dim mismatch");
            }
            if (!existing.sparseVectorNames().contains(sparseName)) {
                throw new IngestException("Staging collection '" + dst + "' missing sparse vector '" + sparseName + "'");
            }
            return;
        }
        Map<String, Object> extra = new LinkedHashMap<>();
        extra.put("on_disk_payload", true);
        extra.put("hnsw_config", Map.of("m", 16, "ef_construct", 100, "on_disk", false));
        extra.put("optimizers_config", Map.of("indexing_threshold", 200_000));
        qdrant.createCollection(dst, dim, sparseName, chunks.sparseIndexConfig(), extra);
    }

    private void runParallelShards(String src, String dst, String sparseName, JobState state) throws Exception {
        int w = state.workers;
        int step = 256 / w;
        ExecutorService pool = Executors.newFixedThreadPool(w, r -> {
            Thread t = new Thread(r, "lexical-backfill-shard");
            t.setDaemon(true);
            return t;
        });
        try {
            List<Future<?>> futures = new ArrayList<>(w);
            for (int s = 0; s < w; s++) {
                String lo = (s == 0) ? null
                        : String.format(Locale.ROOT, "%02x000000-0000-0000-0000-000000000000", s * step);
                String hi = (s == w - 1) ? null
                        : String.format(Locale.ROOT, "%02x000000-0000-0000-0000-000000000000", (s + 1) * step);
                futures.add(pool.submit(() -> runShard(src, dst, sparseName, lo, hi, state)));
            }
            for (Future<?> f : futures) {
                f.get();
            }
        } finally {
            pool.shutdownNow();
        }
    }

    private void runShard(String src, String dst, String sparseName,
                          String loHex, String hiHex, JobState state) {
        String offset = loHex;
        int batch = upsertBatchSize > 0 ? upsertBatchSize : 128;
        int limit = pageSize > 0 ? pageSize : 1000;

        while (true) {
            QdrantClient.ScrollPage page = qdrant.scroll(src, limit, offset, true, true);
            List<QdrantClient.Point> raw = page.points();
            boolean stop = false;
            List<QdrantClient.Point> kept;
            if (hiHex != null && !raw.isEmpty()) {
                kept = new ArrayList<>(raw.size());
                for (QdrantClient.Point p : raw) {
                    if (p.id().toLowerCase(Locale.ROOT).compareTo(hiHex) >= 0) {
                        stop = true;
                        break;
                    }
                    kept.add(p);
                }
            } else {
                kept = raw;
            }

            if (!kept.isEmpty()) {
                List<String> texts = new ArrayList<>(kept.size());
                for (QdrantClient.Point p : kept) {
                    Object t = p.payload() == null ? null : p.payload().get("text");
                    texts.add(t == null ? "" : t.toString());
                }
                List<SparseVector> encoded = sparse.encodeDocuments(texts);
                List<QdrantClient.Point> out = new ArrayList<>(kept.size());
                for (int i = 0; i < kept.size(); i++) {
                    QdrantClient.Point p = kept.get(i);
                    SparseVector sv = encoded.get(i);
                    out.add(new QdrantClient.Point(p.id(), p.vector(),
                            sv.isEmpty() ? null : sv, p.payload()));
                }
                long readNow = state.pointsRead.addAndGet(kept.size());
                for (int i = 0; i < out.size(); i += batch) {
                    int end = Math.min(i + batch, out.size());
                    qdrant.upsertPoints(dst, out.subList(i, end), sparseName);
                    state.pointsWritten.addAndGet(end - i);
                }
                if (readNow / 100_000 != (readNow - kept.size()) / 100_000) {
                    LOG.infof("lexical backfill progress kb=%s written=%d/%d",
                            src, state.pointsWritten.get(), state.sourceCount);
                }
            }

            String next = page.nextOffset();
            if (stop || next == null || (hiHex != null && next.toLowerCase(Locale.ROOT).compareTo(hiHex) >= 0)) {
                break;
            }
            offset = next;
        }
    }

    private int effectiveWorkers() {
        int w = workers <= 0 ? 1 : workers;
        if (w == 1 || w == 2 || w == 4 || w == 8 || w == 16) {
            return w;
        }
        throw new IngestException("ingest.sparse.backfill.workers must be one of 1, 2, 4, 8, 16 (got " + w + ")");
    }

    private static void validateKbName(String kbName) {
        if (kbName == null || kbName.isBlank()) {
            throw new IngestException("kb name is required");
        }
    }
}
