package org.hayden.backend.qdrant;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.hayden.ingest.FetchedFile;
import org.jboss.logging.Logger;
import org.hayden.ingest.IngestException;
import org.hayden.ingest.IngestRequest;
import org.hayden.ingest.InspectPageResult;
import org.hayden.ingest.SearchRequest;

import java.util.ArrayList;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The visual side of the Qdrant backend. Renders each PDF page, sends the
 * rendered images to the ColPali sidecar for multi-vector embedding, stores
 * the PNGs via {@link PageImageStore}, and upserts the embeddings into a
 * {@code <kb>_pages} Qdrant collection configured with named vectors for the
 * prefetch+rerank query pattern.
 *
 * <p>Collaborator pattern: this class does NOT implement {@link org.hayden.backend.Backend}.
 * It's injected into {@link QdrantBackend}, which decides whether to call it
 * (per the {@code enable_visual_index} setting on the KB).
 *
 * <p>Collection naming: a KB named {@code "engineering-docs"} has its page
 * embeddings in a Qdrant collection named {@code "engineering-docs_pages"}.
 * The chunk collection ({@code "engineering-docs"}) and the page collection
 * ({@code "engineering-docs_pages"}) coexist; the existence of the page
 * collection is the implicit signal that visual indexing is enabled for the KB.
 */
@ApplicationScoped
public class ColPaliPipeline {

    private static final Logger LOG = Logger.getLogger(ColPaliPipeline.class);

    static final String PAGES_COLLECTION_SUFFIX = "_pages";

    /** Payload fields indexed for filtering, created idempotently at ingest time. */
    private static final Map<String, String> INDEXED_PAYLOAD_FIELDS = indexedPayloadFields();

    /** Prefetch limit multiplier — pull N× the final top-K from each pooled vector. */
    @ConfigProperty(name = "ingest.colpali.prefetch-multiplier", defaultValue = "10")
    int prefetchMultiplier;

    /** Result depth (public-search-v2 §2a): the most pages the visual side ranks on the
     *  split path (prefetch on the pooled NVMe instance). 0 = no cap (the MCP default). */
    @ConfigProperty(name = "ingest.search.visual-max-pages", defaultValue = "0")
    int visualMaxPages;

    /** The same cap on the single-instance path, the split fallback and the open breaker:
     *  there the prefetch reads the HDD instance cold, so the cap is lower. 0 = no cap. */
    @ConfigProperty(name = "ingest.search.visual-max-pages-single", defaultValue = "0")
    int visualMaxPagesSingle;

    /** The most candidates per pooled vector in the prefetch (after the multiplier).
     *  0 = no cap. */
    @ConfigProperty(name = "ingest.colpali.prefetch-max", defaultValue = "0")
    int prefetchMax;

    /** HNSW candidate list per segment for the prefetch stages (Qdrant hnsw_ef).
     *  0 means "do not set", i.e. the collection default. With int8 pooled
     *  vectors and oversampling 2.0, ef 128 gives top-1 1.00 and recall@50
     *  0.99 on the DTIC collection at 9.6 service queries/s on 40 cores;
     *  256 costs half the throughput for +0.003 recall@50 (segments doc 7.8). */
    @ConfigProperty(name = "ingest.colpali.prefetch-hnsw-ef", defaultValue = "128")
    int prefetchHnswEf;

    /** Quantization oversampling for the prefetch stages: the int8 walk
     *  collects this many times the limit, f32 rescores, then the cut. 0 =
     *  Qdrant default (1.0), which lets int8 ranking errors through. 2.0
     *  restores f32-walk recall (section 7.8 of the segments doc). */
    @ConfigProperty(name = "ingest.colpali.prefetch-oversampling", defaultValue = "2.0")
    double prefetchOversampling;

    /** Rescoring on the {@code original} rerank stage, always sent explicitly.
     *  Qdrant's default for a binary multivector is false in 1.13.4 and true
     *  from 1.16.1; true reads ~100 candidates x 1.6 MB of f32 from disk per
     *  query (13 s cold on the HDD mirrors, segments doc). false keeps the
     *  1.13.4 behavior. */
    @ConfigProperty(name = "ingest.colpali.rerank-rescore", defaultValue = "false")
    boolean rerankRescore;

    /**
     * Pages per multivector upsert request. Deliberately separate from (and far
     * smaller than) the text side's {@code upsert-batch-size}: a ColQwen2-class
     * page is ~1.5–2 MB as JSON (original + pooled multivectors), and Qdrant
     * rejects request bodies over its ~32 MB cap, so an unbatched multi-page
     * doc fails at upsert after all the render/embed work is done.
     */
    @ConfigProperty(name = "ingest.qdrant.multivector-upsert-batch-size", defaultValue = "8")
    int multivectorUpsertBatchSize;

    /**
     * Pages that one worker renders, embeds and stores before it starts the next group.
     * It bounds the memory of a job: without it a document holds all its PNGs and vectors
     * until the last page is embedded. Use a multiple of the embed batch size, so that only
     * the end of a document sends a small batch. 0 = the whole document in one group.
     */
    @ConfigProperty(name = "ingest.colpali.page-window", defaultValue = "24")
    int pageWindow;

    /** Default top-K for searchPages when the caller doesn't specify. */
    private static final int DEFAULT_SEARCH_TOP_K = 10;

    @Inject
    PageRasterizer rasterizer;

    @Inject
    TextLayerProbe textLayerProbe;

    @Inject
    ColPaliClient sidecar;

    @Inject
    QdrantClient qdrant;

    @Inject
    PageImageStore imageStore;

    @Inject
    NuisancePageFilter nuisanceFilter;

    /** The pooled-vector instance of the split query; null or not configured = off. */
    @Inject
    PooledQdrant pooled;

    /** Write every page also to {@code <kb>_pages_pooled} on the pooled instance (P5 5f, H5). */
    @ConfigProperty(name = "ingest.colpali.pooled-write", defaultValue = "false")
    boolean pooledWrite;

    /** Run the visual prefetch on the pooled instance and rerank on the main one (P5 5f, H7). */
    @ConfigProperty(name = "ingest.colpali.split-query", defaultValue = "false")
    boolean splitQuery;

    /** The pooled collection holds only these payload fields; a filter on any other key
     *  cannot run in the split prefetch and takes the single-instance path. */
    static final Set<String> POOLED_PAYLOAD_FIELDS = Set.of("doc_id", "filename", "page_number", "visibility");

    /** Optimizer settings of {@code <kb>_pages_pooled}: the values of {@code dtic_archive_pages}
     *  (18 segments, segment cap 100 GB in KB). TF2 measured the split with 18 segments. */
    static final Map<String, Object> POOLED_OPTIMIZERS = Map.of(
            "default_segment_number", 18,
            "max_segment_size", 100_000_000);

    /** Fixed warning text of a split-query fallback. server-search maps it to the public
     *  code {@code visual_split_fallback}; it must not contain "sidecar" (that maps to
     *  {@code visual_unavailable}). The cause goes only to the log. */
    public static final String SPLIT_FALLBACK_WARNING =
            "visual split query fell back to the single-instance path (pooled instance unavailable)";

    /** A fallback within this window makes {@link #splitStatus()} report {@code fallback}. */
    private static final long FALLBACK_STATUS_WINDOW_NANOS = 60L * 1_000_000_000L;

    private volatile long lastSplitFallbackNanos;

    /**
     * Circuit breaker for the split prefetch. An instance fault of the pooled Qdrant (an
     * I/O error, a timeout, an HTTP 5xx) opens it: for this many seconds, searches skip the
     * pooled instance and take the single-instance path at once, with the fallback warning.
     * Without it, every search during an outage first waits the full split timeout (H7
     * fallback test, 2026-12-16: about 3 s extra per search). After the hold, one probe
     * search tries the split (half-open): success closes the breaker, an instance fault
     * opens it again. A missing pooled collection (404) or another 4xx does not open it:
     * those fail fast. 0 = no hold (every search tries the split).
     */
    @ConfigProperty(name = "ingest.colpali.split-fallback-hold-seconds", defaultValue = "30")
    long splitFallbackHoldSeconds;

    /** Monotonic clock in nanoseconds; tests replace it. */
    java.util.function.LongSupplier nanoClock = System::nanoTime;

    private final Object breakerLock = new Object();
    private boolean breakerOpen;          // guarded by breakerLock
    private long breakerRetryAfterNanos;  // guarded by breakerLock
    private boolean probeInFlight;        // guarded by breakerLock

    /** Breaker decision for one search: SPLIT (closed), PROBE (half-open, this search tests), SKIP (open). */
    private enum BreakerPass { SPLIT, PROBE, SKIP }

    private BreakerPass breakerPass() {
        synchronized (breakerLock) {
            if (!breakerOpen) {
                return BreakerPass.SPLIT;
            }
            if (probeInFlight || nanoClock.getAsLong() - breakerRetryAfterNanos < 0) {
                return BreakerPass.SKIP;
            }
            probeInFlight = true;
            return BreakerPass.PROBE;
        }
    }

    private void breakerResult(BreakerPass pass, boolean instanceFault) {
        synchronized (breakerLock) {
            if (pass == BreakerPass.PROBE) {
                probeInFlight = false;
            }
            if (instanceFault) {
                breakerOpen = true;
                breakerRetryAfterNanos = nanoClock.getAsLong() + splitFallbackHoldSeconds * 1_000_000_000L;
            } else {
                breakerOpen = false;
            }
        }
    }

    /** An I/O error, a timeout or an HTTP 5xx; not a 404 or another 4xx answer. */
    public static boolean isInstanceFault(RuntimeException e) {
        return !(e instanceof QdrantHttpException h) || h.statusCode() >= 500;
    }

    /**
     * True iff this KB has a visual index attached. Used by the orchestrator
     * to gate per-KB whether to also call {@link #ingestPages} at ingest time
     * and {@link #searchPages} at query time.
     */
    public boolean isEnabledFor(String kbName) {
        if (kbName == null || kbName.isBlank()) {
            return false;
        }
        return qdrant.getCollection(pagesCollectionName(kbName)) != null;
    }

    /** Pre-flight check: is the sidecar reachable and ready? */
    public boolean sidecarHealthy() {
        return sidecar.isHealthy();
    }

    /**
     * Page count in the {@code <kb>_pages} collection, or null if the KB
     * doesn't have a visual index. Used by {@code list_knowledge_bases}
     * to report visual stats per KB.
     */
    public Long getPageCount(String kbName) {
        if (kbName == null || kbName.isBlank()) {
            return null;
        }
        QdrantClient.CollectionInfo info = qdrant.getCollection(pagesCollectionName(kbName));
        if (info == null) {
            return null;
        }
        return info.points_count;
    }

    /**
     * Rasterize, embed, store images, and upsert page points into the
     * {@code <kb>_pages} collection. The provided {@code docId} must match
     * what {@link ChunkPipeline} used for the same document so chunks and
     * pages can later be joined.
     *
     * <p>Throws {@link IngestException} if the file isn't a PDF, the sidecar
     * is unreachable, or the embeddings don't match expectations.
     */
    public PagesIngestResult ingestPages(IngestRequest req, FetchedFile file, String docId) {
        if (docId == null || docId.isBlank()) {
            throw new IngestException("docId is required for visual ingest");
        }
        if (multivectorUpsertBatchSize <= 0) {
            throw new IngestException("ingest.qdrant.multivector-upsert-batch-size must be > 0 (got "
                    + multivectorUpsertBatchSize + ")");
        }

        String pagesCollection = pagesCollectionName(req.kbName());
        StageTimes times = new StageTimes();
        int pageCount;
        int indexedPages = 0;
        int skippedNuisance = 0;
        int vectorDim = 0;
        boolean started = false;
        try {
            // Non-PDF inputs throw inside the rasterizer.
            try (PageRasterizer.OpenPdf pdf = rasterizer.open(file)) {
                pageCount = pdf.pageCount();
                // Probe text quality + per-page text (drives confidence weighting and nuisance filter).
                long t0 = System.nanoTime();
                Map<Integer, Integer> qualityByPage = new LinkedHashMap<>();
                Map<Integer, String> textByPage = new LinkedHashMap<>();
                for (TextLayerProbe.PageQuality q : textLayerProbe.probe(file)) {
                    qualityByPage.put(q.pageNumber(), q.textQuality());
                    textByPage.put(q.pageNumber(), q.text());
                }
                times.store += System.nanoTime() - t0;

                int window = pageWindow <= 0 ? pageCount : Math.min(pageWindow, pageCount);
                for (int first = 1; first <= pageCount; first += window) {
                    int last = Math.min(first + window - 1, pageCount);
                    // The PNGs and the vectors of a window are garbage when this returns.
                    started = true;
                    WindowOutcome outcome = ingestWindow(req, file, docId, pdf, first, last,
                            qualityByPage, textByPage, vectorDim, times);
                    vectorDim = outcome.vectorDim();
                    indexedPages += outcome.indexedPages();
                    skippedNuisance += outcome.skippedNuisance();
                }
            }
            if (indexedPages > 0) {
                verifyPageCount(req.kbName(), docId, indexedPages);
            }
        } catch (RuntimeException e) {
            if (started) {
                discardPartial(req.kbName(), docId, e);
            }
            throw e;
        }

        LOG.infof("ingest visual kb=%s doc=%s file=%s pages=%d indexed=%d skipped_nuisance=%d dim=%d "
                        + "render=%dms probe+store=%dms embed=%dms upsert=%dms",
                req.kbName(), docId, file.filename(), pageCount, indexedPages, skippedNuisance, vectorDim,
                ms(0, times.render), ms(0, times.store), ms(0, times.embed), ms(0, times.upsert));

        return new PagesIngestResult(pagesCollection, docId, indexedPages, vectorDim);
    }

    private record WindowOutcome(int vectorDim, int indexedPages, int skippedNuisance) {
    }

    /** Nanoseconds per stage, summed over the windows of one document. */
    private static final class StageTimes {
        long render;
        long store;
        long embed;
        long upsert;
    }

    /**
     * Render, filter nuisance pages, embed and store pages {@code first} to {@code last}.
     * {@code knownDim} is 0 until the first non-skipped window makes the collection.
     */
    private WindowOutcome ingestWindow(IngestRequest req, FetchedFile file, String docId,
                             PageRasterizer.OpenPdf pdf, int first, int last,
                             Map<Integer, Integer> qualityByPage, Map<Integer, String> textByPage,
                             int knownDim, StageTimes times) {
        long t0 = System.nanoTime();
        List<PageRasterizer.RenderedPage> rendered = pdf.render(first, last);
        long tRender = System.nanoTime();
        times.render += tRender - t0;

        boolean filterOn = nuisanceFilter != null && nuisanceFilter.enabled();
        boolean storeSkipped = !filterOn || nuisanceFilter.storeSkippedImage();

        // Filter nuisance pages before sidecar embedding; keep original PDF page_number intact.
        List<PageRasterizer.RenderedPage> kept = new ArrayList<>(rendered.size());
        List<String> imageKeys = new ArrayList<>(rendered.size());
        List<ColPaliClient.PageInput> sidecarInputs = new ArrayList<>(rendered.size());
        int skipped = 0;
        for (PageRasterizer.RenderedPage page : rendered) {
            NuisancePageFilter.Reason reason = filterOn
                    ? nuisanceFilter.classifyPage(page.inkFraction(), textByPage.getOrDefault(page.pageNumber(), ""))
                    : NuisancePageFilter.Reason.NONE;
            if (reason.isNuisance()) {
                skipped++;
                if (storeSkipped) {
                    imageStore.store(req.kbName(), docId, page.pageNumber(), page.pngBytes());
                }
                LOG.debugf("ingest visual skip nuisance kb=%s doc=%s page=%d reason=%s ink=%.5f",
                        req.kbName(), docId, page.pageNumber(), reason, page.inkFraction());
                continue;
            }
            kept.add(page);
            imageKeys.add(imageStore.store(req.kbName(), docId, page.pageNumber(), page.pngBytes()));
            sidecarInputs.add(new ColPaliClient.PageInput(docId + ":" + page.pageNumber(), page.pngBytes()));
        }
        long tStore = System.nanoTime();
        times.store += tStore - tRender;

        if (kept.isEmpty()) {
            return new WindowOutcome(knownDim, 0, skipped);
        }

        List<ColPaliClient.PageEmbedding> embeddings = sidecar.embedPages(sidecarInputs);
        long tEmbed = System.nanoTime();
        times.embed += tEmbed - tStore;
        if (embeddings.size() != kept.size()) {
            throw new IngestException("Sidecar returned " + embeddings.size()
                    + " embeddings for " + kept.size() + " rendered pages");
        }
        int vectorDim = inferVectorDim(embeddings);
        if (knownDim == 0) {
            // Ensure the <kb>_pages collection exists with the expected three named vectors
            // (and <kb>_pages_pooled on the pooled instance when the dual write is on).
            ensureCollection(req.kbName(), vectorDim);
        } else if (knownDim != vectorDim) {
            throw new IngestException("Sidecar changed the vector dimension from " + knownDim
                    + " to " + vectorDim + " at page " + first + " of " + file.filename());
        }

        // Build multivector points.
        Map<String, Object> userMeta = req.metadata() == null ? Map.of() : req.metadata();
        String modelName = safeModelName();
        List<QdrantClient.MultiVectorPoint> points = new ArrayList<>(kept.size());
        for (int i = 0; i < kept.size(); i++) {
            PageRasterizer.RenderedPage page = kept.get(i);
            ColPaliClient.PageEmbedding emb = embeddings.get(i);
            Map<String, float[][]> vectors = new LinkedHashMap<>();
            vectors.put("original", emb.original());
            vectors.put("pooled_rows", emb.pooledRows());
            vectors.put("pooled_cols", emb.pooledCols());

            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("doc_id", docId);
            payload.put("page_number", page.pageNumber());
            payload.put("filename", file.filename());
            payload.put("source", req.sourceValue());
            payload.put("source_type", req.sourceType().name().toLowerCase());
            payload.put("content_type", file.contentType());
            payload.put("text_quality",
                    qualityByPage.getOrDefault(page.pageNumber(), 0));
            payload.put("page_image_key", imageKeys.get(i));
            payload.put("page_image_size_bytes", page.pngBytes().length);
            payload.put("page_width", page.width());
            payload.put("page_height", page.height());
            for (Map.Entry<String, Object> e : userMeta.entrySet()) {
                payload.putIfAbsent(e.getKey(), e.getValue());
            }
            payload.put("embed_model", modelName);   // last, can't be overridden

            String pointId = UuidV5.forPage(docId, page.pageNumber());
            points.add(new QdrantClient.MultiVectorPoint(pointId, vectors, payload));
        }

        boolean dual = pooledWriteOn();
        String pagesCollection = pagesCollectionName(req.kbName());
        String pooledCollection = PooledQdrant.collectionName(req.kbName());
        for (int i = 0; i < points.size(); i += multivectorUpsertBatchSize) {
            int end = Math.min(i + multivectorUpsertBatchSize, points.size());
            List<QdrantClient.MultiVectorPoint> batch = points.subList(i, end);
            qdrant.upsertMultivectorPoints(pagesCollection, batch);
            if (dual) {
                // Same ids, pooled vectors + 3 payload fields only. A failure fails the
                // job; the retry rewrites both (upserts are idempotent by point id).
                pooled.client().upsertMultivectorPoints(pooledCollection, toPooledPoints(batch));
            }
        }

        times.upsert += System.nanoTime() - tEmbed;
        return new WindowOutcome(vectorDim, kept.size(), skipped);
    }

    /** Every page of the document must be in each instance that the ingest writes. */
    private void verifyPageCount(String kbName, String docId, int expected) {
        String collection = pagesCollectionName(kbName);
        requireCount(collection, qdrant.countByDocId(collection, docId), docId, expected);
        if (pooledWriteOn()) {
            String pooledCollection = PooledQdrant.collectionName(kbName);
            requireCount(pooledCollection, pooled.client().countByDocId(pooledCollection, docId), docId, expected);
        }
    }

    private static void requireCount(String collection, long got, String docId, int expected) {
        if (got != expected) {
            throw new IngestException("Collection '" + collection + "' has " + got
                    + " pages of doc " + docId + "; expected " + expected);
        }
    }

    /**
     * Windows are stored one by one, so a failure can leave the first part of a document.
     * Remove it: a failed document must not look like a complete one in search. Best effort,
     * because the retry also deletes the document before it starts.
     */
    private void discardPartial(String kbName, String docId, RuntimeException cause) {
        try {
            deleteDoc(kbName, docId);
        } catch (RuntimeException e) {
            LOG.warnf("Could not remove the partial pages of doc=%s kb=%s: %s", docId, kbName, e.getMessage());
            cause.addSuppressed(e);
        }
    }

    /**
     * Vector-search the visual index. Embed the query through the sidecar,
     * run a Qdrant multistage prefetch+rerank query, and map results to
     * {@link PageHit} records.
     */
    public List<PageHit> searchPages(SearchRequest req) {
        validateSearch(req);
        long t0 = System.nanoTime();
        float[][] queryVectors = embedQuery(req.query());
        long tEmbed = System.nanoTime();
        List<PageHit> out = searchPages(req, queryVectors);
        LOG.debugf("search visual kb=%s embed=%dms multistage=%dms hits=%d",
                req.kbName(), ms(t0, tEmbed), ms(tEmbed, System.nanoTime()), out.size());
        return out;
    }

    /** Embed a query string through the sidecar (the visual side's query multivector). */
    public float[][] embedQuery(String query) {
        if (query == null || query.isBlank()) {
            throw new IngestException("query is required for visual search");
        }
        return sidecar.embedQuery(query);
    }

    /**
     * Run the visual query with a query multivector that the caller already
     * computed ({@link #embedQuery}). Read only. The hits of
     * {@link #searchPagesDetailed}; its warnings are dropped.
     */
    public List<PageHit> searchPages(SearchRequest req, float[][] queryVectors) {
        return searchPagesDetailed(req, queryVectors).hits();
    }

    /** Result of a visual query: hits, warnings for the response, and the path taken. */
    public record PageSearch(List<PageHit> hits, List<String> warnings, String path) {
        public static final String PATH_SINGLE = "single";
        public static final String PATH_SPLIT = "split";
        public static final String PATH_FALLBACK = "fallback";
    }

    /**
     * The visual query. With {@code ingest.colpali.split-query} on, a configured
     * pooled instance, and a filter only on the pooled payload fields: the split
     * query (1) batch prefetch of {@code pooled_rows} + {@code pooled_cols} on
     * {@code <kb>_pages_pooled}, (2) union of the ids, (3) rerank on
     * {@code original} in {@code <kb>_pages} restricted to those ids. Otherwise,
     * or when step 1 fails (error, timeout, missing collection): today's
     * multistage query on {@code <kb>_pages}, plus {@link #SPLIT_FALLBACK_WARNING}
     * on a failure. A failure of step 3 (main instance) propagates as today.
     */
    public PageSearch searchPagesDetailed(SearchRequest req, float[][] queryVectors) {
        validateSearch(req);
        int requested = req.topK() <= 0 ? DEFAULT_SEARCH_TOP_K : req.topK();
        if (prefetchMultiplier <= 0) {
            throw new IngestException("ingest.colpali.prefetch-multiplier must be > 0 (got "
                    + prefetchMultiplier + ")");
        }
        String pagesCollection = pagesCollectionName(req.kbName());
        // The single-instance path, the split fallback and the open breaker use the lower cap.
        int singleK = cap(requested, visualMaxPagesSingle);

        if (splitQueryOn() && filterFitsPooled(req.filter())) {
            int topK = cap(requested, visualMaxPages);
            int prefetchLimit = prefetchLimit(topK);
            List<QdrantClient.PrefetchSpec> prefetches = prefetchSpecs(queryVectors, prefetchLimit);
            List<List<String>> idLists = null;
            BreakerPass pass = breakerPass();
            if (pass == BreakerPass.SKIP) {
                // Breaker open: the pooled instance failed recently; do not wait for the timeout again.
                lastSplitFallbackNanos = System.nanoTime();
            } else {
                boolean recorded = false;
                try {
                    idLists = pooled.client().queryBatchIds(PooledQdrant.collectionName(req.kbName()),
                            prefetches, req.filter(), pooled.queryTimeout());
                    breakerResult(pass, false);
                    recorded = true;
                } catch (RuntimeException e) {
                    lastSplitFallbackNanos = System.nanoTime();
                    boolean fault = isInstanceFault(e);
                    breakerResult(pass, fault);
                    recorded = true;
                    LOG.warnf("search visual kb=%s: split prefetch failed (%s); single-instance fallback%s",
                            req.kbName(), e.getMessage(),
                            fault ? "; split skipped for " + splitFallbackHoldSeconds + " s" : "");
                } finally {
                    // An Error (an OOM, for example) skips both calls above. A probe must still
                    // release its slot, or the breaker stays open until a restart.
                    if (!recorded && pass == BreakerPass.PROBE) {
                        synchronized (breakerLock) {
                            probeInFlight = false;
                        }
                    }
                }
            }
            if (idLists != null) {
                Set<String> union = new LinkedHashSet<>();
                for (List<String> ids : idLists) {
                    union.addAll(ids);
                }
                List<QdrantClient.SearchHitRaw> raw = union.isEmpty() ? List.of()
                        : qdrant.queryByIds(pagesCollection, "original", queryVectors, union,
                                req.filter(), topK + TIE_HEADROOM, rerankRescore);
                LOG.debugf("search visual kb=%s path=split topK=%d prefetchLimit=%d candidates=%d hits=%d",
                        req.kbName(), topK, prefetchLimit, union.size(), raw.size());
                return new PageSearch(toPageHits(stableTop(raw, topK)), List.of(), PageSearch.PATH_SPLIT);
            }
            List<PageHit> hits = toPageHits(stableTop(qdrant.queryMultistage(pagesCollection,
                    prefetchSpecs(queryVectors, prefetchLimit(singleK)), "original", queryVectors,
                    singleK + TIE_HEADROOM, req.filter(), rerankRescore), singleK));
            return new PageSearch(hits, List.of(SPLIT_FALLBACK_WARNING), PageSearch.PATH_FALLBACK);
        }

        int prefetchLimit = prefetchLimit(singleK);
        List<QdrantClient.SearchHitRaw> raw = qdrant.queryMultistage(pagesCollection,
                prefetchSpecs(queryVectors, prefetchLimit), "original", queryVectors,
                singleK + TIE_HEADROOM, req.filter(), rerankRescore);
        LOG.debugf("search visual kb=%s topK=%d prefetchLimit=%d hits=%d",
                req.kbName(), singleK, prefetchLimit, raw.size());
        return new PageSearch(toPageHits(stableTop(raw, singleK)), List.of(), PageSearch.PATH_SINGLE);
    }

    /** {@code n}, at most {@code max}; {@code max} 0 or less = no cap. */
    public static int cap(int n, int max) {
        return max > 0 ? Math.min(n, max) : n;
    }

    /** Candidates per pooled vector for {@code pages} reranked pages. */
    int prefetchLimit(int pages) {
        return cap(pages * prefetchMultiplier, prefetchMax);
    }

    private List<QdrantClient.PrefetchSpec> prefetchSpecs(float[][] queryVectors, int prefetchLimit) {
        Integer hnswEf = prefetchHnswEf > 0 ? prefetchHnswEf : null;
        Double oversampling = prefetchOversampling > 0 ? prefetchOversampling : null;
        return List.of(
                new QdrantClient.PrefetchSpec("pooled_rows", queryVectors, prefetchLimit, hnswEf, oversampling),
                new QdrantClient.PrefetchSpec("pooled_cols", queryVectors, prefetchLimit, hnswEf, oversampling));
    }

    /**
     * Extra rerank results asked from Qdrant, so that a tie group at the cut is
     * complete before the stable sort. The binary rerank ({@code rescore} false)
     * gives coarse scores, and Qdrant returns tied points in an order that
     * depends on the query path (multistage vs {@code has_id}) and the segment
     * layout. A tie group larger than this at the cut can still differ.
     */
    static final int TIE_HEADROOM = 16;

    /**
     * Sort by score (descending), then point id (ascending), and keep {@code limit}:
     * the same order in the single-instance, split and fallback paths, and in
     * every run (stable keys for a result cache). The prefetch limits do not change.
     */
    static List<QdrantClient.SearchHitRaw> stableTop(List<QdrantClient.SearchHitRaw> raw, int limit) {
        List<QdrantClient.SearchHitRaw> sorted = new ArrayList<>(raw);
        sorted.sort(java.util.Comparator.comparingDouble(QdrantClient.SearchHitRaw::score).reversed()
                .thenComparing(QdrantClient.SearchHitRaw::id));
        return sorted.size() > limit ? sorted.subList(0, limit) : sorted;
    }

    /** {@code off}, {@code on}, or {@code fallback} (a split fallback in the last 60 s). */
    public String splitStatus() {
        if (!splitQueryOn()) {
            return "off";
        }
        long last = lastSplitFallbackNanos;
        if (last != 0 && System.nanoTime() - last < FALLBACK_STATUS_WINDOW_NANOS) {
            return "fallback";
        }
        return "on";
    }

    private boolean pooledConfigured() {
        return pooled != null && pooled.configured();
    }

    private boolean pooledWriteOn() {
        return pooledWrite && pooledConfigured();
    }

    private boolean splitQueryOn() {
        return splitQuery && pooledConfigured();
    }

    public static boolean filterFitsPooled(Map<String, Object> filter) {
        if (filter == null || filter.isEmpty()) {
            return true;
        }
        for (Map.Entry<String, Object> e : filter.entrySet()) {
            if (QdrantClient.MUST_NOT_KEY.equals(e.getKey())) {
                if (!(e.getValue() instanceof Map<?, ?> nested)) {
                    return false;
                }
                for (Object k : nested.keySet()) {
                    if (!(k instanceof String s) || !POOLED_PAYLOAD_FIELDS.contains(s)) {
                        return false;
                    }
                }
            } else if (!POOLED_PAYLOAD_FIELDS.contains(e.getKey())) {
                return false;
            }
        }
        return true;
    }

    private static List<PageHit> toPageHits(List<QdrantClient.SearchHitRaw> raw) {
        List<PageHit> out = new ArrayList<>(raw.size());
        for (QdrantClient.SearchHitRaw r : raw) {
            Map<String, Object> p = r.payload() == null ? Map.of() : r.payload();
            out.add(new PageHit(
                    r.score(),
                    asString(p.get("doc_id")),
                    asInt(p.get("page_number")),
                    asString(p.get("filename")),
                    asString(p.get("source")),
                    asInt(p.get("text_quality")),
                    asString(p.get("page_image_key")),
                    p));
        }
        return out;
    }

    /** The pooled projection of page points: same id, the two pooled vectors, 3 payload fields. */
    static List<QdrantClient.MultiVectorPoint> toPooledPoints(List<QdrantClient.MultiVectorPoint> points) {
        List<QdrantClient.MultiVectorPoint> out = new ArrayList<>(points.size());
        for (QdrantClient.MultiVectorPoint p : points) {
            Map<String, float[][]> vectors = new LinkedHashMap<>();
            vectors.put("pooled_rows", p.vectors().get("pooled_rows"));
            vectors.put("pooled_cols", p.vectors().get("pooled_cols"));
            Map<String, Object> payload = new LinkedHashMap<>();
            for (String f : List.of("doc_id", "filename", "page_number")) {
                payload.put(f, p.payload().get(f));
            }
            if (p.payload().containsKey("visibility")) {
                payload.put("visibility", p.payload().get("visibility"));
            }
            out.add(new QdrantClient.MultiVectorPoint(p.id(), vectors, payload));
        }
        return out;
    }

    private static void validateSearch(SearchRequest req) {
        if (req.kbName() == null || req.kbName().isBlank()) {
            throw new IngestException("kb_name is required for visual search");
        }
        if (req.query() == null || req.query().isBlank()) {
            throw new IngestException("query is required for visual search");
        }
    }

    /**
     * Eagerly create the {@code <kb>_pages} collection (idempotent), taking the
     * vector dim from the sidecar's {@code /info}. Used at submit time by the
     * split visual-ingest flow so the KB's visual-capability flag — the
     * existence of {@code <kb>_pages} — is truthful while the queued visual
     * job drains; otherwise a second ingest into the same KB would fail mode
     * validation as "created without a visual index".
     */
    public void ensureCollectionFor(String kbName) {
        ColPaliClient.SidecarInfo info = sidecar.getInfo();
        if (info == null || info.vector_dim == null) {
            throw new IngestException("ColPali sidecar /info did not report vector_dim; "
                    + "cannot create the visual collection for KB '" + kbName + "'");
        }
        ensureCollection(kbName, info.vector_dim);
    }

    /** Idempotently create the pages collection + payload indexes (and the pooled one, with the dual write). */
    private void ensureCollection(String kbName, int vectorDim) {
        String pagesCollection = pagesCollectionName(kbName);
        Map<String, QdrantClient.MultiVectorConfig> namedVectors = new LinkedHashMap<>();
        namedVectors.put("original", QdrantClient.MultiVectorConfig.originalRerankOnly(vectorDim));
        namedVectors.put("pooled_rows", QdrantClient.MultiVectorConfig.pooled(vectorDim));
        namedVectors.put("pooled_cols", QdrantClient.MultiVectorConfig.pooled(vectorDim));
        qdrant.ensureMultivectorCollection(pagesCollection, namedVectors);
        qdrant.ensurePayloadIndexes(pagesCollection, INDEXED_PAYLOAD_FIELDS);
        if (pooledWriteOn()) {
            String pooledCollection = PooledQdrant.collectionName(kbName);
            Map<String, QdrantClient.MultiVectorConfig> pooledVectors = new LinkedHashMap<>();
            pooledVectors.put("pooled_rows", QdrantClient.MultiVectorConfig.pooledOnDiskInt8(vectorDim));
            pooledVectors.put("pooled_cols", QdrantClient.MultiVectorConfig.pooledOnDiskInt8(vectorDim));
            pooled.client().ensureMultivectorCollection(pooledCollection, pooledVectors, POOLED_OPTIMIZERS);
            pooled.client().ensurePayloadIndexes(pooledCollection, INDEXED_PAYLOAD_FIELDS);
        }
    }

    /** Outcome of deleting a single document's pages: whether the {@code <kb>_pages}
     *  collection existed, and how many stored page images were removed. */
    public record DeleteDocResult(boolean pointsDeleted, int imagesRemoved) {
    }

    /**
     * Delete a single document's pages from {@code <kb>_pages} and remove its
     * stored page images. No-op (and leaves the image store untouched) when the
     * KB has no visual index. Idempotent.
     */
    public DeleteDocResult deleteDoc(String kbName, String docId) {
        if (kbName == null || kbName.isBlank() || docId == null || docId.isBlank()) {
            return new DeleteDocResult(false, 0);
        }
        boolean pointsDeleted = qdrant.deleteByDocId(pagesCollectionName(kbName), docId);
        if (pooledConfigured()) {
            // Not gated by pooled-write: the backfill can have written this doc.
            // A missing pooled collection is a no-op (404 -> false).
            pooled.client().deleteByDocId(PooledQdrant.collectionName(kbName), docId);
        }
        int imagesRemoved = pointsDeleted ? imageStore.deleteForDoc(kbName, docId) : 0;
        return new DeleteDocResult(pointsDeleted, imagesRemoved);
    }

    /**
     * Drop the visual index for a KB: delete the {@code <kb>_pages} Qdrant
     * collection AND remove the corresponding page images from
     * {@link PageImageStore}.
     */
    public DropResult dropVisualIndex(String kbName) {
        String pagesCollection = pagesCollectionName(kbName);
        boolean collectionDropped = false;
        if (qdrant.getCollection(pagesCollection) != null) {
            qdrant.deleteCollection(pagesCollection);
            collectionDropped = true;
        }
        if (pooledConfigured()) {
            // deleteCollection is idempotent on 404.
            pooled.client().deleteCollection(PooledQdrant.collectionName(kbName));
        }
        int filesRemoved = imageStore.deleteForKb(kbName);
        return new DropResult(collectionDropped, filesRemoved);
    }

    /**
     * Retrieve a previously-stored page image by ({@code kbName}, {@code docId},
     * {@code pageNumber}). Used by the {@code inspect_page} tool. Returns null
     * if the page isn't in the visual index or the image has been deleted.
     */
    public byte[] getRenderedPage(String kbName, String docId, int pageNumber) {
        // Derive the storage key from the convention. We could also fetch
        // the point's payload via Qdrant if the layout ever drifts, but for
        // the filesystem impl the convention IS the source of truth.
        String expectedKey = FilesystemPageImageStore.keyFor(kbName, docId, pageNumber);
        return imageStore.retrieve(expectedKey);
    }

    /**
     * Full inspect-page response: PNG bytes (base64 encoded) plus image
     * dimensions, used by the {@code inspect_page} MCP tool. Returns null
     * if the page is missing from the visual index.
     */
    public InspectPageResult inspectPage(String kbName, String docId, int pageNumber) {
        byte[] bytes = getRenderedPage(kbName, docId, pageNumber);
        if (bytes == null) {
            return null;
        }
        int[] dims = readPngDimensions(bytes);
        String base64 = Base64.getEncoder().encodeToString(bytes);
        return new InspectPageResult(kbName, docId, pageNumber, dims[0], dims[1], base64);
    }

    /**
     * Decode width and height from a PNG file's IHDR chunk without loading
     * the whole image into a {@code BufferedImage}. PNG layout: 8-byte
     * signature, then IHDR chunk whose first 8 bytes after length/type are
     * width (BE int32) and height (BE int32). We only need the first 24 bytes.
     */
    private static int[] readPngDimensions(byte[] png) {
        if (png.length < 24) {
            throw new IngestException("PNG is too small (" + png.length
                    + " bytes) to read dimensions; the file may be corrupted");
        }
        int width = ((png[16] & 0xff) << 24)
                | ((png[17] & 0xff) << 16)
                | ((png[18] & 0xff) << 8)
                | (png[19] & 0xff);
        int height = ((png[20] & 0xff) << 24)
                | ((png[21] & 0xff) << 16)
                | ((png[22] & 0xff) << 8)
                | (png[23] & 0xff);
        return new int[]{width, height};
    }

    /** Standard naming for the visual index collection corresponding to a KB. */
    public static String pagesCollectionName(String kbName) {
        return kbName + PAGES_COLLECTION_SUFFIX;
    }

    private static int inferVectorDim(List<ColPaliClient.PageEmbedding> embeddings) {
        for (ColPaliClient.PageEmbedding pe : embeddings) {
            if (pe.original() != null && pe.original().length > 0) {
                return pe.original()[0].length;
            }
            if (pe.pooledRows() != null && pe.pooledRows().length > 0) {
                return pe.pooledRows()[0].length;
            }
        }
        throw new IngestException("Sidecar embeddings have no vectors; cannot infer dim");
    }

    private String safeModelName() {
        try {
            ColPaliClient.SidecarInfo info = sidecar.getInfo();
            return info == null || info.model_name == null ? "unknown" : info.model_name;
        } catch (IngestException e) {
            // Sidecar /info is informational; don't fail ingest if it's unreachable
            // mid-flight. We've already proven the sidecar works via embedPages.
            return "unknown";
        }
    }

    private static long ms(long fromNanos, long toNanos) {
        return (toNanos - fromNanos) / 1_000_000;
    }

    private static Map<String, String> indexedPayloadFields() {
        Map<String, String> m = new LinkedHashMap<>();
        m.put("doc_id", "keyword");
        m.put("filename", "keyword");
        m.put("page_number", "integer");
        m.put("visibility", "keyword");
        return m;
    }

    private static String asString(Object o) {
        return o == null ? null : o.toString();
    }

    private static int asInt(Object o) {
        if (o instanceof Number n) return n.intValue();
        if (o instanceof String s) {
            try {
                return Integer.parseInt(s);
            } catch (NumberFormatException e) {
                return -1;
            }
        }
        return -1;
    }

    /** Summary returned from {@link #ingestPages}. */
    public record PagesIngestResult(String collection, String docId,
                                     int pageCount, int vectorDim) {
    }

    /** Summary returned from {@link #dropVisualIndex}. */
    public record DropResult(boolean collectionDropped, int filesRemoved) {
    }
}
