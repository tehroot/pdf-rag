package org.hayden;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.hayden.backend.qdrant.Bm25SparseEncoder;
import org.hayden.backend.qdrant.ChunkPipeline;
import org.hayden.backend.qdrant.LexicalBackfillService;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.UuidV5;
import org.hayden.ingest.SearchRequest;
import org.hayden.ingest.SearchResponse;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.within;

/**
 * Live end-to-end rehearsal against a real Qdrant v1.19.2 container (gated by
 * {@code REHEARSAL_QDRANT_URL} so normal {@code mvn test} stays offline).
 *
 * <p>Verifies: 100 UUIDv5 dense-only points -> 4-worker parallel backfill into
 * {@code rehearsal__lex} -> exact count parity -> snapshot + delete + recover
 * as {@code rehearsal} -> dense-only misses an exact-identifier needle while
 * hybrid BM25 surfaces it at rank 1 with score 1.0.
 */
@EnabledIfEnvironmentVariable(named = "REHEARSAL_QDRANT_URL", matches = ".+")
class LexicalBackfillLiveRehearsalTest {

    @Test
    void parallelBackfillSnapshotSwapAndHybridNeedleRetrieval() throws Exception {
        String url = System.getenv("REHEARSAL_QDRANT_URL");
        String fullKey = System.getenv().getOrDefault("REHEARSAL_FULL_KEY", "fullkey");
        String roKey = System.getenv().getOrDefault("REHEARSAL_RO_KEY", "rokey");

        ObjectMapper om = new ObjectMapper();
        QdrantClient writeClient = new QdrantClient(url, fullKey, 5, 60, om, null, "rest");
        QdrantClient roClient = new QdrantClient(url, roKey, 5, 60, om, null, "rest");
        Bm25SparseEncoder sparse = new Bm25SparseEncoder(true, "text_bm25", 1.5, 0.75, 90.0, 2);

        String kb = "rehearsal";
        String staging = kb + "__lex";
        writeClient.deleteCollection(kb);
        writeClient.deleteCollection(staging);

        // 1. Seed 100 dense-only UUIDv5 chunks; chunk 73 is the exact-identifier needle
        //    with a dense vector orthogonal to the query vector [1, 0, 0, 0].
        writeClient.createCollection(kb, 4);
        writeClient.ensurePayloadIndexes(kb, ChunkPipeline.indexedPayloadFieldsMap());
        List<QdrantClient.Point> seed = new ArrayList<>();
        for (int i = 0; i < 100; i++) {
            String docId = UuidV5.forSource(kb, "/docs/DTIC_ADA" + (100000 + i) + ".pdf");
            String pid = UuidV5.forChunk(docId, 0);
            boolean isNeedle = (i == 73);
            float[] vec = isNeedle ? new float[]{0.0f, 1.0f, 0.0f, 0.0f} : new float[]{1.0f, 0.0f, 0.0f, 0.0f};
            String text = isNeedle
                    ? "Test report for AN/APG-68 radar fire control and MIL-STD-810G vibration envelope ADA471795."
                    : "General aerodynamic boundary layer study chunk number " + i + " with wind tunnel measurements.";
            seed.add(new QdrantClient.Point(pid, vec, Map.of(
                    "doc_id", docId,
                    "filename", "DTIC_ADA" + (100000 + i) + ".pdf",
                    "page_start", 1,
                    "page_end", 1,
                    "chunk_index", 0,
                    "text", text)));
        }
        writeClient.upsertPoints(kb, seed);
        assertThat(writeClient.countExact(kb)).isEqualTo(100L);

        // 2. Run 4-worker parallel backfill into rehearsal__lex
        ChunkPipeline writeChunks = new ChunkPipeline();
        set(writeChunks, "qdrant", writeClient);
        set(writeChunks, "sparse", sparse);

        LexicalBackfillService backfill = new LexicalBackfillService();
        set(backfill, "qdrant", writeClient);
        set(backfill, "chunks", writeChunks);
        set(backfill, "sparse", sparse);
        set(backfill, "pageSize", 17);
        set(backfill, "workers", 4);
        set(backfill, "upsertBatchSize", 25);

        LexicalBackfillService.BackfillStatus st = backfill.runSync(kb);
        assertThat(st.phase()).isEqualTo("COMPLETED");
        assertThat(st.error()).isNull();
        assertThat(st.sourceCount()).isEqualTo(100L);
        assertThat(st.pointsRead()).isEqualTo(100L);
        assertThat(st.pointsWritten()).isEqualTo(100L);
        assertThat(st.stagingCount()).isEqualTo(100L);

        // 3. Snapshot rollback + staging -> delete original -> recover original from staging snapshot
        String rollbackSnap = writeClient.createSnapshot(kb);
        String stagingSnap = writeClient.createSnapshot(staging);
        assertThat(rollbackSnap).isNotBlank();
        assertThat(stagingSnap).isNotBlank();

        writeClient.deleteCollection(kb);
        writeClient.recoverSnapshot(kb, "file:///qdrant/storage/snapshots/" + staging + "/" + stagingSnap);
        assertThat(roClient.countExact(kb)).isEqualTo(100L);
        assertThat(roClient.getCollection(kb).sparseVectorNames()).containsExactly("text_bm25");

        // 4. Query under READ-ONLY key via ChunkPipeline (mimics server-search)
        ChunkPipeline searchChunks = new ChunkPipeline();
        set(searchChunks, "qdrant", roClient);
        set(searchChunks, "sparse", sparse);
        set(searchChunks, "sparseFusion", "rrf");
        set(searchChunks, "sparsePrefetchMultiplier", 5);
        set(searchChunks, "sparsePrefetchMax", 400);

        float[] qv = new float[]{1.0f, 0.0f, 0.0f, 0.0f};
        SearchResponse denseOnly = searchChunks.searchChunks(
                new SearchRequest("qdrant", kb, "AN/APG-68 MIL-STD-810G ADA471795", 5, null, "text_only", null, false),
                qv);
        assertThat(denseOnly.hits()).extracting(h -> h.filename()).doesNotContain("DTIC_ADA100073.pdf");

        SearchResponse hybrid = searchChunks.searchChunks(
                new SearchRequest("qdrant", kb, "AN/APG-68 MIL-STD-810G ADA471795", 5, null, "text_only", null, true),
                qv);
        // Needle is rank 1 in sparse (RRF=0.5) and ties dense rank-1 decoy (RRF=0.5) -> top 2 at normalized 1.0
        assertThat(hybrid.hits()).isNotEmpty();
        assertThat(hybrid.hits().subList(0, 2))
                .extracting(h -> h.filename())
                .contains("DTIC_ADA100073.pdf");
        assertThat(hybrid.hits().get(0).score()).isCloseTo(1.0, within(1e-6));

        // Under DBSF, the sharp lexical z-score strictly beats dense decoys to rank 1
        set(searchChunks, "sparseFusion", "dbsf");
        SearchResponse hybridDbsf = searchChunks.searchChunks(
                new SearchRequest("qdrant", kb, "AN/APG-68 MIL-STD-810G ADA471795", 5, null, "text_only", null, true),
                qv);
        assertThat(hybridDbsf.hits().get(0).filename()).isEqualTo("DTIC_ADA100073.pdf");
        assertThat(hybridDbsf.hits().get(0).score()).isCloseTo(1.0, within(1e-6));
    }

    private static void set(Object target, String field, Object val) throws Exception {
        Field f = target.getClass().getDeclaredField(field);
        f.setAccessible(true);
        f.set(target, val);
    }
}
