package org.hayden;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.tomakehurst.wiremock.WireMockServer;
import org.hayden.backend.qdrant.ChunkPipeline;
import org.hayden.backend.qdrant.Chunker;
import org.hayden.backend.qdrant.ColPaliPipeline;
import org.hayden.backend.qdrant.Embedder;
import org.hayden.backend.qdrant.PageRasterizer;
import org.hayden.backend.qdrant.QdrantBackend;
import org.hayden.backend.qdrant.QdrantClient;
import org.hayden.backend.qdrant.StructuralChunker;
import org.hayden.backend.qdrant.StructuredExtractor;
import org.hayden.backend.qdrant.TextExtractor;
import org.hayden.backend.qdrant.TextLayerProbe;
import org.hayden.backend.KnowledgeBaseSummary;
import org.hayden.backend.qdrant.fusion.ConfidenceCalculator;
import org.hayden.backend.qdrant.fusion.FusionEngine;
import org.hayden.backend.qdrant.fusion.FusionStrategy;
import org.hayden.backend.qdrant.fusion.ResultDeduper;
import org.hayden.backend.qdrant.fusion.RrfFusion;
import org.hayden.backend.qdrant.fusion.WeightedScoreFusion;
import org.hayden.jobs.IngestQueue;
import org.hayden.ingest.FileFetcher;
import org.hayden.ingest.IngestRequest;
import org.hayden.ingest.IngestRequest.SourceType;
import org.hayden.ingest.IngestResult;
import org.hayden.ingest.SearchHit;
import org.hayden.ingest.SearchRequest;
import org.hayden.ingest.SearchResponse;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Base64;
import java.util.List;
import java.util.Map;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.get;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.put;
import static com.github.tomakehurst.wiremock.client.WireMock.putRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.client.WireMock.urlPathEqualTo;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.assertj.core.api.Assertions.assertThat;

class QdrantBackendTest {

    /**
     * One WireMock server stands in for both the embeddings backend (llama-server's
     * /v1/embeddings) and Qdrant (under /collections...). Realistic enough; the two
     * are distinguished by URL.
     */
    private WireMockServer mock;
    private QdrantBackend backend;

    @BeforeEach
    void start() throws Exception {
        mock = new WireMockServer(options().dynamicPort().bindAddress("127.0.0.1"));
        mock.start();
        backend = newBackend(("http://127.0.0.1:" + mock.port()));
    }

    @AfterEach
    void stop() {
        mock.stop();
    }

    @Test
    void ingest_inlineText_createsCollectionAndUpsertsChunks() {
        // With chunker size=30/overlap=5 (see newBackend), this text produces 3 chunks.
        // All chunks go in one embeddings batch (batchSize=64), so we stub 3 vectors.
        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("""
                                {"data":[
                                  {"embedding":[0.5,0.5,0.5]},
                                  {"embedding":[0.5,0.5,0.5]},
                                  {"embedding":[0.5,0.5,0.5]}
                                ]}""")));

        // Qdrant: collection does not exist, then PUT to create, then PUT to upsert.
        mock.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(404)));
        mock.stubFor(put(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
        mock.stubFor(put(urlPathEqualTo("/collections/docs/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

        String text = "Alpha alpha alpha. Beta beta beta. Gamma gamma gamma gamma.";
        String b64 = Base64.getEncoder().encodeToString(text.getBytes());

        IngestResult r = backend.ingest(new IngestRequest(
                SourceType.INLINE, b64, "notes.txt",
                "docs", null, 0L, "qdrant", Map.of("project", "alpha")));

        assertThat(r.backend()).isEqualTo("qdrant");
        assertThat(r.kbName()).isEqualTo("docs");
        assertThat(r.addedToKb()).isTrue();
        assertThat(r.chunkCount()).isEqualTo(3);
        mock.verify(putRequestedFor(urlEqualTo("/collections/docs")));
        mock.verify(putRequestedFor(urlPathEqualTo("/collections/docs/points")));
        mock.verify(postRequestedFor(urlEqualTo("/v1/embeddings")));
    }

    @Test
    void ingest_respectsConfiguredUpsertBatchSize() throws Exception {
        // Same 3-chunk setup as above, but with upsertBatchSize=2 → expect
        // two PUTs to /collections/docs/points (2 chunks + 1 chunk).
        Object chunks = getField(backend, "chunks");
        setField(chunks, "upsertBatchSize", 2);

        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("""
                                {"data":[
                                  {"embedding":[0.5,0.5,0.5]},
                                  {"embedding":[0.5,0.5,0.5]},
                                  {"embedding":[0.5,0.5,0.5]}
                                ]}""")));
        mock.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(404)));
        mock.stubFor(put(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
        mock.stubFor(put(urlPathEqualTo("/collections/docs/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

        String text = "Alpha alpha alpha. Beta beta beta. Gamma gamma gamma gamma.";
        String b64 = Base64.getEncoder().encodeToString(text.getBytes());

        IngestResult r = backend.ingest(new IngestRequest(
                SourceType.INLINE, b64, "notes.txt",
                "docs", null, 0L, "qdrant", Map.of()));

        assertThat(r.chunkCount()).isEqualTo(3);
        mock.verify(2, putRequestedFor(urlPathEqualTo("/collections/docs/points")));
    }

    @Test
    void ingest_path_writesPayloadWithChunkText() throws Exception {
        Path tmp = Files.createTempFile("qb-", ".txt");
        Files.writeString(tmp, "alpha beta gamma. delta epsilon zeta. eta theta iota kappa.");
        try {
            mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                    .willReturn(aResponse().withStatus(200)
                            .withBody("""
                                    {"data":[
                                      {"embedding":[0.1,0.2,0.3]},
                                      {"embedding":[0.1,0.2,0.3]},
                                      {"embedding":[0.1,0.2,0.3]}
                                    ]}""")));
            mock.stubFor(get(urlEqualTo("/collections/notes"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"result":{
                              "config":{"params":{"vectors":{"size":3,"distance":"Cosine"}}}
                            }}""")));
            mock.stubFor(put(urlPathEqualTo("/collections/notes/index"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
            mock.stubFor(put(urlPathEqualTo("/collections/notes/points"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

            IngestResult r = backend.ingest(new IngestRequest(
                    SourceType.PATH, tmp.toAbsolutePath().toString(), null,
                    "notes", null, 0L, "qdrant", null));

            assertThat(r.addedToKb()).isTrue();
            // No collection-create call because the collection already existed.
            mock.verify(0, putRequestedFor(urlEqualTo("/collections/notes")));
            // Existing collection had no payload_schema → all five payload
            // indexes get created (doc_id, filename, chunk_index, page_start, page_end).
            mock.verify(5, putRequestedFor(urlPathEqualTo("/collections/notes/index")));

            // Verify the upsert payload mentions our filename and chunk metadata.
            var captured = mock.getAllServeEvents().stream()
                    .filter(e -> e.getRequest().getUrl().startsWith("/collections/notes/points"))
                    .findFirst().orElseThrow();
            String body = new String(captured.getRequest().getBody());
            assertThat(body).contains("\"filename\":\"" + tmp.getFileName() + "\"");
            assertThat(body).contains("\"doc_id\"");
            assertThat(body).contains("\"chunk_index\"");
        } finally {
            Files.deleteIfExists(tmp);
        }
    }

    @Test
    void ingest_structuralStrategy_storesHeadingPath_andEmbedsBreadcrumb() throws Exception {
        Object chunks = getField(backend, "chunks");
        setField(chunks, "chunkStrategy", "structural");

        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[0.1,0.2,0.3]}]}")));
        mock.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(404)));
        mock.stubFor(put(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
        mock.stubFor(put(urlPathEqualTo("/collections/docs/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

        String html = "<html><body><h1>Install</h1><p>Fans go here.</p></body></html>";
        String b64 = Base64.getEncoder().encodeToString(html.getBytes());

        IngestResult r = backend.ingest(new IngestRequest(
                SourceType.INLINE, b64, "guide.html",
                "docs", null, 0L, "qdrant", null));

        assertThat(r.chunkCount()).isEqualTo(1);

        // Stored payload: clean text + heading_path; no breadcrumb pollution.
        var upsert = mock.getAllServeEvents().stream()
                .filter(e -> e.getRequest().getUrl().startsWith("/collections/docs/points"))
                .findFirst().orElseThrow();
        String upsertBody = new String(upsert.getRequest().getBody());
        assertThat(upsertBody).contains("\"heading_path\":[\"Install\"]");
        assertThat(upsertBody).contains("\"text\":\"Fans go here.\"");

        // Embedded text: breadcrumb prefix + body ("\n" arrives JSON-escaped).
        var embed = mock.getAllServeEvents().stream()
                .filter(e -> e.getRequest().getUrl().equals("/v1/embeddings"))
                .findFirst().orElseThrow();
        String embedBody = new String(embed.getRequest().getBody());
        assertThat(embedBody).contains("Install\\nFans go here.");
    }

    @Test
    void ingest_issuesReplaceDeleteBeforeUpsert() {
        // doIngest deletes any prior copy of the docId before writing. The
        // delete endpoint is unstubbed (→ 404 → no-op), but WireMock still
        // records that the request was sent.
        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[0.5,0.5,0.5]}]}")));
        mock.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(404)));
        mock.stubFor(put(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
        mock.stubFor(put(urlPathEqualTo("/collections/docs/points"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

        String b64 = Base64.getEncoder().encodeToString("Alpha beta gamma.".getBytes());
        backend.ingest(new IngestRequest(
                SourceType.INLINE, b64, "n.txt", "docs", null, 0L, "qdrant", null));

        mock.verify(postRequestedFor(urlPathEqualTo("/collections/docs/points/delete")));
    }

    @Test
    void deleteDocument_textOnlyKb_deletesChunks() {
        mock.stubFor(post(urlPathEqualTo("/collections/docs/points/delete"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
        // docs_pages/points/delete unstubbed → 404 → no visual points, no image cleanup.

        var r = backend.deleteDocument("docs", "d-1");

        assertThat(r.textPointsDeleted()).isTrue();
        assertThat(r.visualPointsDeleted()).isFalse();
        assertThat(r.imagesRemoved()).isZero();
        mock.verify(postRequestedFor(urlPathEqualTo("/collections/docs/points/delete"))
                .withRequestBody(com.github.tomakehurst.wiremock.client.WireMock
                        .matchingJsonPath("$.filter.must[0].match.value",
                                com.github.tomakehurst.wiremock.client.WireMock.equalTo("d-1"))));
    }

    @Test
    void deleteDocument_visualKb_deletesPagesAndImages() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-del-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);
            // Seed two page images for the doc in the filesystem store.
            ColPaliPipeline pages = (ColPaliPipeline) getField(visualBackend, "pages");
            org.hayden.backend.qdrant.FilesystemPageImageStore store =
                    (org.hayden.backend.qdrant.FilesystemPageImageStore) getField(pages, "imageStore");
            store.store("v-kb", "d-9", 1, "p1".getBytes());
            store.store("v-kb", "d-9", 2, "p2".getBytes());

            mock.stubFor(post(urlPathEqualTo("/collections/v-kb/points/delete"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
            mock.stubFor(post(urlPathEqualTo("/collections/v-kb_pages/points/delete"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

            var r = visualBackend.deleteDocument("v-kb", "d-9");

            assertThat(r.textPointsDeleted()).isTrue();
            assertThat(r.visualPointsDeleted()).isTrue();
            assertThat(r.imagesRemoved()).isEqualTo(2);
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void deleteKnowledgeBase_dropsCollectionsImagesAndQueuedJobs() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-kbdel-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);
            ColPaliPipeline pages = (ColPaliPipeline) getField(visualBackend, "pages");
            org.hayden.backend.qdrant.FilesystemPageImageStore store =
                    (org.hayden.backend.qdrant.FilesystemPageImageStore) getField(pages, "imageStore");
            store.store("v-kb", "d-9", 1, "p1".getBytes());
            store.store("v-kb", "d-9", 2, "p2".getBytes());

            IngestQueue queue = (IngestQueue) getField(visualBackend, "queue");
            IngestRequest doomed = new IngestRequest(SourceType.INLINE, "x", "a.pdf",
                    "v-kb", null, 0L, "qdrant", null, true);
            IngestRequest other = new IngestRequest(SourceType.INLINE, "x", "b.pdf",
                    "other-kb", null, 0L, "qdrant", null, true);
            var doomedJob = queue.submit(org.hayden.jobs.IngestJob.queuedVisual(doomed, "d-1"));
            var otherJob = queue.submit(org.hayden.jobs.IngestJob.queuedVisual(other, "d-2"));

            mock.stubFor(get(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"result":{"config":{"params":{"vectors":{"size":384,"distance":"Cosine"}}}}}""")));
            mock.stubFor(com.github.tomakehurst.wiremock.client.WireMock.delete(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
            mock.stubFor(get(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"result":{"config":{"params":{"vectors":{"original":{"size":128}}}}}}""")));
            mock.stubFor(com.github.tomakehurst.wiremock.client.WireMock.delete(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));

            var r = visualBackend.deleteKnowledgeBase("v-kb");

            assertThat(r.textCollectionDropped()).isTrue();
            assertThat(r.visualCollectionDropped()).isTrue();
            assertThat(r.imagesRemoved()).isEqualTo(2);
            assertThat(r.jobsCancelled()).isEqualTo(1);
            mock.verify(com.github.tomakehurst.wiremock.client.WireMock
                    .deleteRequestedFor(urlEqualTo("/collections/v-kb")));
            mock.verify(com.github.tomakehurst.wiremock.client.WireMock
                    .deleteRequestedFor(urlEqualTo("/collections/v-kb_pages")));
            // Doomed KB's queued job cancelled; the other KB's untouched.
            assertThat(queue.getJob(doomedJob.jobId()).orElseThrow().status())
                    .isEqualTo(org.hayden.jobs.JobStatus.FAILED);
            assertThat(queue.getJob(otherJob.jobId()).orElseThrow().status())
                    .isEqualTo(org.hayden.jobs.JobStatus.QUEUED);
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void search_embedsQueryThenCallsQdrantSearch() {
        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[0.9,0.1,0.0]}]}")));
        mock.stubFor(post(urlEqualTo("/collections/docs/points/search"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[
                          {"id":"id-1","score":0.92,
                            "payload":{"text":"hello world","filename":"a.txt",
                                       "doc_id":"d-1","chunk_index":0,"source":"inline"}}
                        ]}""")));

        SearchResponse resp = backend.search(new SearchRequest(
                "qdrant", "docs", "say hi", 5, null));

        assertThat(resp.backend()).isEqualTo("qdrant");
        assertThat(resp.hits()).hasSize(1);
        SearchHit hit = resp.hits().get(0);
        assertThat(hit.text()).isEqualTo("hello world");
        assertThat(hit.filename()).isEqualTo("a.txt");
        assertThat(hit.docId()).isEqualTo("d-1");
        assertThat(hit.chunkIndex()).isZero();
        assertThat(hit.score()).isCloseTo(0.92, org.assertj.core.data.Offset.offset(1e-6));
    }

    @Test
    void search_collapsesAdjacentChunksOfSameDoc() {
        mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                .willReturn(aResponse().withStatus(200)
                        .withBody("{\"data\":[{\"embedding\":[0.9,0.1,0.0]}]}")));
        // Chunks 3 and 4 of d-1 are adjacent (they share overlap text) —
        // only the better-ranked one survives; d-2 backfills.
        mock.stubFor(post(urlEqualTo("/collections/docs/points/search"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":[
                          {"id":"id-1","score":0.92,
                            "payload":{"text":"alpha beta","filename":"a.txt",
                                       "doc_id":"d-1","chunk_index":3,"source":"inline"}},
                          {"id":"id-2","score":0.91,
                            "payload":{"text":"beta gamma","filename":"a.txt",
                                       "doc_id":"d-1","chunk_index":4,"source":"inline"}},
                          {"id":"id-3","score":0.55,
                            "payload":{"text":"unrelated","filename":"b.txt",
                                       "doc_id":"d-2","chunk_index":0,"source":"inline"}}
                        ]}""")));

        SearchResponse resp = backend.search(new SearchRequest(
                "qdrant", "docs", "beta", 2, null));

        assertThat(resp.hits()).hasSize(2);
        assertThat(resp.hits().get(0).docId()).isEqualTo("d-1");
        assertThat(resp.hits().get(0).chunkIndex()).isEqualTo(3);
        assertThat(resp.hits().get(1).docId()).isEqualTo("d-2");
    }

    @Test
    void listKnowledgeBases_includesDimAndVectorCount() {
        // Two KBs: "docs" has no visual index, "scans" has one.
        mock.stubFor(get(urlEqualTo("/collections"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{"collections":[
                          {"name":"docs"},
                          {"name":"scans"},
                          {"name":"scans_pages"}
                        ]}}""")));
        // Real 1.10+ Qdrant reports vectors_count as null (deprecated, lazily
        // computed); points_count is the reliable field. Mirror that here.
        mock.stubFor(get(urlEqualTo("/collections/docs"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "points_count": 17,
                          "vectors_count": null,
                          "config":{"params":{"vectors":{"size":3,"distance":"Cosine"}}}
                        }}""")));
        mock.stubFor(get(urlEqualTo("/collections/scans"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "points_count": 42,
                          "vectors_count": null,
                          "config":{"params":{"vectors":{"size":3,"distance":"Cosine"}}}
                        }}""")));
        mock.stubFor(get(urlEqualTo("/collections/docs_pages"))
                .willReturn(aResponse().withStatus(404)));
        mock.stubFor(get(urlEqualTo("/collections/scans_pages"))
                .willReturn(aResponse().withStatus(200).withBody("""
                        {"result":{
                          "points_count": 200,
                          "vectors_count": 6600,
                          "config":{"params":{}}
                        }}""")));

        var out = backend.listKnowledgeBases();

        // Internal <kb>_pages collections are filtered out of the top-level list.
        assertThat(out).extracting(KnowledgeBaseSummary::name)
                .containsExactlyInAnyOrder("docs", "scans");

        var docs = out.stream().filter(k -> "docs".equals(k.name())).findFirst().orElseThrow();
        assertThat(docs.vectors()).isEqualTo(17L);
        assertThat(docs.dim()).isEqualTo(3);
        assertThat(docs.visualIndexEnabled()).isFalse();
        assertThat(docs.visualIndexPages()).isNull();

        var scans = out.stream().filter(k -> "scans".equals(k.name())).findFirst().orElseThrow();
        assertThat(scans.visualIndexEnabled()).isTrue();
        assertThat(scans.visualIndexPages()).isEqualTo(200L);
    }

    @Test
    void pointIdFor_isDeterministic() {
        String id1 = QdrantBackend.pointIdFor("doc-1", 0);
        String id2 = QdrantBackend.pointIdFor("doc-1", 0);
        String id3 = QdrantBackend.pointIdFor("doc-1", 1);
        assertThat(id1).isEqualTo(id2);
        assertThat(id1).isNotEqualTo(id3);
        // UUID format sanity
        assertThat(id1).matches("[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}");
    }

    // ---- visual-enabled orchestration tests ---------------------------------

    @Test
    void ingest_visualEnabled_runsBothPipelinesAndAttachesPagesIngest() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-visual-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);

            // Sidecar healthy.
            mock.stubFor(get(urlEqualTo("/healthz"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"status\":\"ok\",\"ready\":true}")));
            mock.stubFor(get(urlEqualTo("/info"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"model_name":"vidore/colqwen2-v1.0","vector_dim":2,
                             "supports_pooled":true,"max_batch_size":8,"device":"cpu"}""")));

            // Text embeddings: chunks for a tiny PDF (1 page, sparse content → 1 chunk).
            mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"data":[{"embedding":[0.1,0.2,0.3]}]}""")));

            // Visual embedding for the rendered page.
            mock.stubFor(post(urlEqualTo("/embed_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"embeddings":[
                              {"page_id":"x","original":[[0.1,0.2]],"pooled_rows":[[0.1,0.2]],"pooled_cols":[[0.1,0.2]]}
                            ]}""")));

            // Qdrant: fresh KB; both collections need to be created.
            mock.stubFor(get(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(get(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(put(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
            mock.stubFor(put(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
            mock.stubFor(put(urlPathEqualTo("/collections/v-kb/points"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
            mock.stubFor(put(urlPathEqualTo("/collections/v-kb_pages/points"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
            mock.stubFor(post(urlPathEqualTo("/collections/v-kb_pages/points/count"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"count\":1}}")));

            byte[] pdfBytes = makeTinyPdf(1);
            java.nio.file.Path tmpPdf = java.nio.file.Files.createTempFile("qb-visual-", ".pdf");
            java.nio.file.Files.write(tmpPdf, pdfBytes);
            try {
                IngestRequest req = new IngestRequest(
                        SourceType.PATH, tmpPdf.toAbsolutePath().toString(), null,
                        "v-kb", null, 0L, "qdrant", null, true);
                IngestResult r = visualBackend.ingest(req);

                assertThat(r.backend()).isEqualTo("qdrant");
                assertThat(r.kbName()).isEqualTo("v-kb");
                assertThat(r.chunkCount()).isGreaterThan(0);
                assertThat(r.pageCount()).isEqualTo(1);
                assertThat(r.addedToKb()).isTrue();
                assertThat(r.warnings()).isEmpty();
                mock.verify(putRequestedFor(urlEqualTo("/collections/v-kb_pages")));
                mock.verify(putRequestedFor(urlPathEqualTo("/collections/v-kb_pages/points")));
            } finally {
                java.nio.file.Files.deleteIfExists(tmpPdf);
            }
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void ingest_visualEnabled_nonPdf_skipsVisualWithWarning() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-visual-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);

            mock.stubFor(get(urlEqualTo("/healthz"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"status\":\"ok\",\"ready\":true}")));
            mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"data":[{"embedding":[0.1,0.2,0.3]}]}""")));
            mock.stubFor(get(urlEqualTo("/collections/txt-kb"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(get(urlEqualTo("/collections/txt-kb_pages"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(put(urlEqualTo("/collections/txt-kb"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
            mock.stubFor(put(urlPathEqualTo("/collections/txt-kb/points"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

            // Inline text content (not PDF).
            String b64 = Base64.getEncoder().encodeToString("hello world".getBytes());
            IngestRequest req = new IngestRequest(
                    SourceType.INLINE, b64, "notes.txt",
                    "txt-kb", null, 0L, "qdrant", null, true);
            IngestResult r = visualBackend.ingest(req);

            assertThat(r.chunkCount()).isGreaterThan(0);
            assertThat(r.pageCount()).isZero();
            assertThat(r.warnings()).anyMatch(w -> w.contains("not a PDF"));
            // Visual collection should NOT have been created.
            mock.verify(0, putRequestedFor(urlEqualTo("/collections/txt-kb_pages")));
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void ingest_modeMismatch_existingVisualKb_throws() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-visual-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);

            // KB already has both chunk and visual collections.
            mock.stubFor(get(urlEqualTo("/collections/existing"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"result":{"config":{"params":{"vectors":{"size":3,"distance":"Cosine"}}}}}""")));
            mock.stubFor(get(urlEqualTo("/collections/existing_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"result":{"config":{"params":{}}}}""")));

            String b64 = Base64.getEncoder().encodeToString("text".getBytes());
            IngestRequest req = new IngestRequest(
                    SourceType.INLINE, b64, "notes.txt",
                    "existing", null, 0L, "qdrant", null, false);

            org.assertj.core.api.Assertions.assertThatThrownBy(() -> visualBackend.ingest(req))
                    .isInstanceOf(org.hayden.ingest.IngestException.class)
                    .hasMessageContaining("visual index enabled")
                    .hasMessageContaining("enable_visual_index=false");
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void ingest_modeMismatch_existingTextOnlyKb_throws() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-visual-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);

            // KB has chunks but no visual.
            mock.stubFor(get(urlEqualTo("/collections/text-only"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"result":{"config":{"params":{"vectors":{"size":3,"distance":"Cosine"}}}}}""")));
            mock.stubFor(get(urlEqualTo("/collections/text-only_pages"))
                    .willReturn(aResponse().withStatus(404)));

            String b64 = Base64.getEncoder().encodeToString("text".getBytes());
            IngestRequest req = new IngestRequest(
                    SourceType.INLINE, b64, "notes.txt",
                    "text-only", null, 0L, "qdrant", null, true);

            org.assertj.core.api.Assertions.assertThatThrownBy(() -> visualBackend.ingest(req))
                    .isInstanceOf(org.hayden.ingest.IngestException.class)
                    .hasMessageContaining("without a visual index")
                    .hasMessageContaining("enable_visual_index=false");
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void ingest_visualRequested_sidecarDown_hardFails() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-visual-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);

            // Sidecar unhealthy.
            mock.stubFor(get(urlEqualTo("/healthz"))
                    .willReturn(aResponse().withStatus(503)));

            // Fresh KB, no existing collections.
            mock.stubFor(get(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(get(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(404)));

            String b64 = Base64.getEncoder().encodeToString(makeTinyPdf(1));
            IngestRequest req = new IngestRequest(
                    SourceType.INLINE, b64, "x.pdf",
                    "v-kb", null, 0L, "qdrant", null, true);

            org.assertj.core.api.Assertions.assertThatThrownBy(() -> visualBackend.ingest(req))
                    .isInstanceOf(org.hayden.ingest.IngestException.class)
                    .hasMessageContaining("sidecar is unreachable");
            // No collection should have been created — we fail BEFORE any ingest happens.
            mock.verify(0, putRequestedFor(urlEqualTo("/collections/v-kb")));
        } finally {
            deleteTree(tmpRoot);
        }
    }

    // ---- split visual-ingest routing tests ----------------------------------

    @Test
    void ingest_bigVisualPdf_ingestsTextSync_andQueuesVisualOnlyJob() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-split-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);
            // 1-page PDF at threshold 1 → queue route.
            setField(visualBackend, "syncThresholdPages", 1);

            mock.stubFor(get(urlEqualTo("/healthz"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"status\":\"ok\",\"ready\":true}")));
            mock.stubFor(get(urlEqualTo("/info"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"model_name":"vidore/colqwen2-v1.0","vector_dim":2,
                             "supports_pooled":true,"max_batch_size":8,"device":"cpu"}""")));
            mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"data":[{"embedding":[0.1,0.2,0.3]}]}""")));
            mock.stubFor(get(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(get(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(put(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
            mock.stubFor(put(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
            mock.stubFor(put(urlPathEqualTo("/collections/v-kb/points"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));

            String b64 = Base64.getEncoder().encodeToString(makeTinyPdf(1));
            IngestResult r = visualBackend.ingest(new IngestRequest(
                    SourceType.INLINE, b64, "big.pdf",
                    "v-kb", null, 0L, "qdrant", null, true));

            // Queued status + job id, but the text side already landed.
            assertThat(r.processingStatus()).isEqualTo("queued");
            assertThat(r.jobId()).isNotNull();
            assertThat(r.chunkCount()).isGreaterThan(0);
            assertThat(r.addedToKb()).isTrue();
            assertThat(r.pageCount()).isZero();

            // Text pipeline ran; <kb>_pages was created eagerly; the VLM was NOT called.
            mock.verify(putRequestedFor(urlPathEqualTo("/collections/v-kb/points")));
            mock.verify(putRequestedFor(urlEqualTo("/collections/v-kb_pages")));
            mock.verify(0, postRequestedFor(urlEqualTo("/embed_pages")));

            // The queued job is visual-only.
            IngestQueue queue = (IngestQueue) getField(visualBackend, "queue");
            var job = queue.take(100, java.util.concurrent.TimeUnit.MILLISECONDS).orElseThrow();
            assertThat(job.effectiveKind()).isEqualTo(org.hayden.jobs.JobKind.VISUAL);
            assertThat(job.docId()).isEqualTo(r.fileId());
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void ingest_djvu_queuesAFullJob_andTheWorkerIngestsTextAndPages() throws Exception {
        DjvuConverterTest.assumeTools();
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-djvu-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);
            setField(visualBackend, "syncThresholdPages", 20);   // the file has 3 pages: queued anyway
            org.hayden.ingest.DjvuConverter djvu = new org.hayden.ingest.DjvuConverter();
            setField(djvu, "ocr", DjvuConverterTest.engine("eng"));
            setField(visualBackend, "djvu", djvu);

            mock.stubFor(get(urlEqualTo("/healthz"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"status\":\"ok\",\"ready\":true}")));
            mock.stubFor(get(urlEqualTo("/info"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"model_name":"vidore/colqwen2-v1.0","vector_dim":2,
                             "supports_pooled":true,"max_batch_size":8,"device":"cpu"}""")));
            mock.stubFor(get(com.github.tomakehurst.wiremock.client.WireMock.urlPathMatching("/collections/v-kb.*"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(put(com.github.tomakehurst.wiremock.client.WireMock.urlPathMatching("/collections/v-kb.*"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));

            byte[] src = DjvuConverterTest.resource("three.djvu");
            IngestResult r = visualBackend.ingest(new IngestRequest(
                    SourceType.INLINE, Base64.getEncoder().encodeToString(src), "book.djvu",
                    "v-kb", null, 0L, "qdrant", java.util.Map.of("topic", "radar"), true));

            assertThat(r.processingStatus()).isEqualTo("queued");
            assertThat(r.chunkCount()).isZero();
            mock.verify(putRequestedFor(urlEqualTo("/collections/v-kb_pages")));
            mock.verify(0, postRequestedFor(urlEqualTo("/v1/embeddings")));

            IngestQueue queue = (IngestQueue) getField(visualBackend, "queue");
            var job = queue.take(100, java.util.concurrent.TimeUnit.MILLISECONDS).orElseThrow();
            assertThat(job.effectiveKind()).isEqualTo(org.hayden.jobs.JobKind.FULL);

            // The worker side, with both pipelines replaced by recorders.
            java.util.List<Object[]> seen = new java.util.ArrayList<>();
            setField(visualBackend, "chunks", new ChunkPipeline() {
                @Override public boolean deleteDoc(String kb, String id) { return false; }
                @Override public boolean collectionExists(String kb) { return false; }
                @Override public IngestResult ingestChunks(IngestRequest q, org.hayden.ingest.FetchedFile f, String id) {
                    seen.add(new Object[]{q, f, id});
                    return new IngestResult("qdrant", "v-kb", "v-kb", id, "completed", 2, true, "ok");
                }
            });
            setField(visualBackend, "pages", new ColPaliPipeline() {
                @Override public boolean sidecarHealthy() { return true; }
                @Override public boolean isEnabledFor(String kb) { return true; }
                @Override public DeleteDocResult deleteDoc(String kb, String id) { return null; }
                @Override public PagesIngestResult ingestPages(IngestRequest q, org.hayden.ingest.FetchedFile f, String id) {
                    seen.add(new Object[]{q, f, id});
                    throw new org.hayden.ingest.SidecarUnavailableException("stop here");
                }
            });
            org.assertj.core.api.Assertions.assertThatThrownBy(() -> visualBackend.ingestForWorker(job))
                    .hasMessageContaining("stop here");

            assertThat(seen).hasSize(2);
            for (Object[] call : seen) {
                IngestRequest q = (IngestRequest) call[0];
                var f = (org.hayden.ingest.FetchedFile) call[1];
                assertThat(f.contentType()).isEqualTo("application/pdf");
                assertThat(new String(f.content(), 0, 5, java.nio.charset.StandardCharsets.US_ASCII)).isEqualTo("%PDF-");
                assertThat(call[2]).isEqualTo(r.fileId());
                assertThat(q.metadata()).containsEntry("topic", "radar").containsEntry("converted_from", "djvu");
            }
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void ingest_scannedPdf_queuesAFullJob_andTheWorkerIngestsTextAndPages() throws Exception {
        ScannedPdfOcrTest.assumeTesseract();
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-scan-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);
            setField(visualBackend, "syncThresholdPages", 20);   // the file has 1 page: queued anyway
            setField(visualBackend, "pdfOcr", ScannedPdfOcrTest.ocr("eng"));

            mock.stubFor(get(urlEqualTo("/healthz"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"status\":\"ok\",\"ready\":true}")));
            mock.stubFor(get(urlEqualTo("/info"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"model_name":"vidore/colqwen2-v1.0","vector_dim":2,
                             "supports_pooled":true,"max_batch_size":8,"device":"cpu"}""")));
            mock.stubFor(get(com.github.tomakehurst.wiremock.client.WireMock.urlPathMatching("/collections/v-kb.*"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(put(com.github.tomakehurst.wiremock.client.WireMock.urlPathMatching("/collections/v-kb.*"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));

            byte[] src = ScannedPdfOcrTest.pdf(d -> ScannedPdfOcrTest.scan(d, "The guidance radar measures range", 0, 1));
            IngestResult r = visualBackend.ingest(new IngestRequest(
                    SourceType.INLINE, Base64.getEncoder().encodeToString(src), "scan.pdf",
                    "v-kb", null, 0L, "qdrant", java.util.Map.of("topic", "radar"), true));

            assertThat(r.processingStatus()).isEqualTo("queued");
            assertThat(r.chunkCount()).isZero();
            mock.verify(putRequestedFor(urlEqualTo("/collections/v-kb_pages")));
            mock.verify(0, postRequestedFor(urlEqualTo("/v1/embeddings")));

            IngestQueue queue = (IngestQueue) getField(visualBackend, "queue");
            var job = queue.take(100, java.util.concurrent.TimeUnit.MILLISECONDS).orElseThrow();
            assertThat(job.effectiveKind()).isEqualTo(org.hayden.jobs.JobKind.FULL);

            // The worker side, with both pipelines replaced by recorders.
            java.util.List<Object[]> seen = new java.util.ArrayList<>();
            setField(visualBackend, "chunks", new ChunkPipeline() {
                @Override public boolean deleteDoc(String kb, String id) { return false; }
                @Override public boolean collectionExists(String kb) { return false; }
                @Override public IngestResult ingestChunks(IngestRequest q, org.hayden.ingest.FetchedFile f, String id) {
                    seen.add(new Object[]{q, f, id});
                    return new IngestResult("qdrant", "v-kb", "v-kb", id, "completed", 2, true, "ok");
                }
            });
            setField(visualBackend, "pages", new ColPaliPipeline() {
                @Override public boolean sidecarHealthy() { return true; }
                @Override public boolean isEnabledFor(String kb) { return true; }
                @Override public DeleteDocResult deleteDoc(String kb, String id) { return null; }
                @Override public PagesIngestResult ingestPages(IngestRequest q, org.hayden.ingest.FetchedFile f, String id) {
                    seen.add(new Object[]{q, f, id});
                    throw new org.hayden.ingest.SidecarUnavailableException("stop here");
                }
            });
            org.assertj.core.api.Assertions.assertThatThrownBy(() -> visualBackend.ingestForWorker(job))
                    .hasMessageContaining("stop here");

            assertThat(seen).hasSize(2);
            for (Object[] call : seen) {
                IngestRequest q = (IngestRequest) call[0];
                var f = (org.hayden.ingest.FetchedFile) call[1];
                assertThat(f.contentType()).isEqualTo("application/pdf");
                assertThat(new String(f.content(), 0, 5, java.nio.charset.StandardCharsets.US_ASCII)).isEqualTo("%PDF-");
                try (var doc = org.apache.pdfbox.Loader.loadPDF(f.content())) {
                    assertThat(new org.apache.pdfbox.text.PDFTextStripper().getText(doc)).contains("guidance radar");
                }
                assertThat(call[2]).isEqualTo(r.fileId());
                assertThat(q.metadata()).containsEntry("topic", "radar").containsEntry("text_layer", "tesseract");
            }
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void ingest_noTextLayerPdf_visualRequested_queuesVisualWithZeroChunks() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-notext-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);
            setField(visualBackend, "syncThresholdPages", 1);

            mock.stubFor(get(urlEqualTo("/healthz"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"status\":\"ok\",\"ready\":true}")));
            mock.stubFor(get(urlEqualTo("/info"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"model_name":"vidore/colqwen2-v1.0","vector_dim":2,
                             "supports_pooled":true,"max_batch_size":8,"device":"cpu"}""")));
            mock.stubFor(get(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(get(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(put(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
            mock.stubFor(put(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));

            String b64 = Base64.getEncoder().encodeToString(makeBlankPdf(2));
            IngestResult r = visualBackend.ingest(new IngestRequest(
                    SourceType.INLINE, b64, "scan.pdf",
                    "v-kb", null, 0L, "qdrant", null, true));

            // No text layer is not a failure when the visual side is on:
            // zero chunks, visual job queued.
            assertThat(r.processingStatus()).isEqualTo("queued");
            assertThat(r.jobId()).isNotNull();
            assertThat(r.chunkCount()).isZero();
            mock.verify(0, putRequestedFor(urlPathEqualTo("/collections/v-kb/points")));
            mock.verify(0, postRequestedFor(urlEqualTo("/v1/embeddings")));

            IngestQueue queue = (IngestQueue) getField(visualBackend, "queue");
            var job = queue.take(100, java.util.concurrent.TimeUnit.MILLISECONDS).orElseThrow();
            assertThat(job.effectiveKind()).isEqualTo(org.hayden.jobs.JobKind.VISUAL);
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void ingest_noTextLayerPdf_textOnly_stillFails() throws Exception {
        mock.stubFor(get(urlEqualTo("/collections/t-kb"))
                .willReturn(aResponse().withStatus(404)));
        mock.stubFor(put(urlEqualTo("/collections/t-kb"))
                .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
        String b64 = Base64.getEncoder().encodeToString(makeBlankPdf(1));
        org.assertj.core.api.Assertions.assertThatThrownBy(() -> backend.ingest(new IngestRequest(
                SourceType.INLINE, b64, "scan.pdf",
                "t-kb", null, 0L, "qdrant", null, false)))
                .isInstanceOf(org.hayden.ingest.NoTextLayerException.class);
    }

    @Test
    void ingestForWorker_visualJob_runsOnlyVisualSide() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-split-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);

            mock.stubFor(get(urlEqualTo("/healthz"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"status\":\"ok\",\"ready\":true}")));
            mock.stubFor(get(urlEqualTo("/info"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"model_name":"vidore/colqwen2-v1.0","vector_dim":2,
                             "supports_pooled":true,"max_batch_size":8,"device":"cpu"}""")));
            mock.stubFor(post(urlEqualTo("/embed_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"embeddings":[
                              {"page_id":"x","original":[[0.1,0.2]],"pooled_rows":[[0.1,0.2]],"pooled_cols":[[0.1,0.2]]}
                            ]}""")));
            mock.stubFor(get(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(put(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
            mock.stubFor(put(urlPathEqualTo("/collections/v-kb_pages/points"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
            mock.stubFor(post(urlPathEqualTo("/collections/v-kb_pages/points/count"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"count\":1}}")));

            String b64 = Base64.getEncoder().encodeToString(makeTinyPdf(1));
            IngestRequest req = new IngestRequest(
                    SourceType.INLINE, b64, "big.pdf",
                    "v-kb", null, 0L, "qdrant", null, true);
            var job = org.hayden.jobs.IngestJob.queuedVisual(req, "doc-42");

            IngestResult r = visualBackend.ingestForWorker(job);

            assertThat(r.processingStatus()).isEqualTo("completed");
            assertThat(r.pageCount()).isEqualTo(1);
            assertThat(r.chunkCount()).isZero();
            assertThat(r.fileId()).isEqualTo("doc-42");
            // Retry cleanup: prior pages of this doc are deleted before writing.
            mock.verify(postRequestedFor(urlPathEqualTo("/collections/v-kb_pages/points/delete")));
            mock.verify(putRequestedFor(urlPathEqualTo("/collections/v-kb_pages/points")));
            // The text side is untouched: no bge call, no chunk upsert.
            mock.verify(0, postRequestedFor(urlEqualTo("/v1/embeddings")));
            mock.verify(0, putRequestedFor(urlPathEqualTo("/collections/v-kb/points")));
        } finally {
            deleteTree(tmpRoot);
        }
    }

    @Test
    void ingestForWorker_legacyFullJob_runsBothPipelines() throws Exception {
        java.nio.file.Path tmpRoot = java.nio.file.Files.createTempDirectory("qb-split-");
        try {
            QdrantBackend visualBackend = newBackendWithVisual(("http://127.0.0.1:" + mock.port()), tmpRoot);

            mock.stubFor(get(urlEqualTo("/healthz"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"status\":\"ok\",\"ready\":true}")));
            mock.stubFor(get(urlEqualTo("/info"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"model_name":"vidore/colqwen2-v1.0","vector_dim":2,
                             "supports_pooled":true,"max_batch_size":8,"device":"cpu"}""")));
            mock.stubFor(post(urlEqualTo("/v1/embeddings"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"data":[{"embedding":[0.1,0.2,0.3]}]}""")));
            mock.stubFor(post(urlEqualTo("/embed_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("""
                            {"embeddings":[
                              {"page_id":"x","original":[[0.1,0.2]],"pooled_rows":[[0.1,0.2]],"pooled_cols":[[0.1,0.2]]}
                            ]}""")));
            mock.stubFor(get(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(get(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(404)));
            mock.stubFor(put(urlEqualTo("/collections/v-kb"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
            mock.stubFor(put(urlEqualTo("/collections/v-kb_pages"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":true}")));
            mock.stubFor(put(urlPathEqualTo("/collections/v-kb/points"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
            mock.stubFor(put(urlPathEqualTo("/collections/v-kb_pages/points"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{}}")));
            mock.stubFor(post(urlPathEqualTo("/collections/v-kb_pages/points/count"))
                    .willReturn(aResponse().withStatus(200).withBody("{\"result\":{\"count\":1}}")));

            String b64 = Base64.getEncoder().encodeToString(makeTinyPdf(1));
            IngestRequest req = new IngestRequest(
                    SourceType.INLINE, b64, "big.pdf",
                    "v-kb", null, 0L, "qdrant", null, true);
            // A job persisted before the kind field existed: kind == null → FULL.
            var legacy = new org.hayden.jobs.IngestJob(
                    "legacy-1", org.hayden.jobs.JobStatus.QUEUED, req, "doc-7",
                    java.time.Instant.now(), null, null, null, null, List.of(), 0, null);
            assertThat(legacy.effectiveKind()).isEqualTo(org.hayden.jobs.JobKind.FULL);

            IngestResult r = visualBackend.ingestForWorker(legacy);

            assertThat(r.chunkCount()).isGreaterThan(0);
            assertThat(r.pageCount()).isEqualTo(1);
            mock.verify(postRequestedFor(urlEqualTo("/v1/embeddings")));
            mock.verify(postRequestedFor(urlEqualTo("/embed_pages")));
        } finally {
            deleteTree(tmpRoot);
        }
    }

    // ---- per-doc-id write serialization -------------------------------------

    @Test
    void concurrentIngest_sameDocId_serializesDeleteAndWrite() throws Exception {
        // Deterministic doc ids let two writers (upload batch + directory scan
        // over one tree) target the same id at once. doIngest is delete-then-
        // write; interleaved, the second's delete removes points the first
        // just wrote. The per-doc-id lock must keep each delete+write whole.
        java.util.List<String> events =
                java.util.Collections.synchronizedList(new java.util.ArrayList<>());
        java.util.concurrent.CountDownLatch firstInside =
                new java.util.concurrent.CountDownLatch(1);

        ChunkPipeline recordingChunks = new ChunkPipeline() {
            @Override
            public boolean deleteDoc(String kbName, String docId) {
                events.add("delete");
                return true;
            }

            @Override
            public IngestResult ingestChunks(IngestRequest req,
                                             org.hayden.ingest.FetchedFile file,
                                             String docId) {
                events.add("write-start");
                firstInside.countDown();
                try {
                    Thread.sleep(150);   // window for the other writer to collide
                } catch (InterruptedException ignored) {
                }
                events.add("write-end");
                return new IngestResult("qdrant", req.kbName(), req.kbName(), docId,
                        "completed", 1, 0, true, "ok", List.of(), null);
            }

            @Override
            public boolean collectionExists(String kbName) {
                return false;
            }
        };
        ColPaliPipeline noVisual = new ColPaliPipeline() {
            @Override
            public boolean isEnabledFor(String kbName) {
                return false;
            }
        };

        FileFetcher fetcher = new FileFetcher();
        setField(fetcher, "maxFileBytes", 1024L * 1024);
        setField(fetcher, "connectTimeoutSeconds", 5L);
        setField(fetcher, "requestTimeoutSeconds", 10L);
        invokeInit(fetcher);

        QdrantBackend racy = new QdrantBackend();
        setField(racy, "fetcher", fetcher);
        setField(racy, "chunks", recordingChunks);
        setField(racy, "pages", noVisual);
        setField(racy, "defaultVisualIndexEnabled", false);
        setField(racy, "syncThresholdPages", Integer.MAX_VALUE);

        String b64 = Base64.getEncoder().encodeToString("same doc".getBytes());
        IngestRequest req = new IngestRequest(
                SourceType.INLINE, b64, "a.txt", "docs", null, 0L, "qdrant", null, false);

        Thread first = new Thread(() -> racy.ingest(req, "shared-doc-id"));
        first.start();
        assertThat(firstInside.await(2, java.util.concurrent.TimeUnit.SECONDS)).isTrue();
        // The first writer is mid-write; the second must now wait at the lock.
        Thread second = new Thread(() -> racy.ingest(req, "shared-doc-id"));
        second.start();
        first.join(5000);
        second.join(5000);

        // Two whole delete+write sections, never interleaved — the second's
        // delete must not land between the first's delete and write.
        assertThat(events).containsExactly(
                "delete", "write-start", "write-end",
                "delete", "write-start", "write-end");
    }

    // ---- helpers ------------------------------------------------------------

    /** Builds a backend with the visual path fully wired (sidecar + image store). */
    private static QdrantBackend newBackendWithVisual(String baseUrl, java.nio.file.Path tmpRoot) throws Exception {
        QdrantBackend backend = newBackend(baseUrl);

        // Build the visual side and inject.
        PageRasterizer rasterizer = new PageRasterizer();
        setField(rasterizer, "dpi", 72);
        setField(rasterizer, "imageType", "RGB");

        TextLayerProbe probe = new TextLayerProbe();
        setField(probe, "thresholdLow", 50);
        setField(probe, "thresholdFull", 500);

        org.hayden.backend.qdrant.ColPaliClient sidecar = new org.hayden.backend.qdrant.ColPaliClient();
        setField(sidecar, "baseUrl", baseUrl);
        setField(sidecar, "connectTimeoutSeconds", 5L);
        setField(sidecar, "requestTimeoutSeconds", 10L);
        setField(sidecar, "batchSize", 16);
        setField(sidecar, "objectMapper", new ObjectMapper());
        invokeInit(sidecar);

        QdrantClient qdrant = (QdrantClient) getField(getField(backend, "chunks"), "qdrant");

        org.hayden.backend.qdrant.FilesystemPageImageStore store =
                new org.hayden.backend.qdrant.FilesystemPageImageStore();
        setField(store, "configuredImpl", "filesystem");
        setField(store, "rootPath", tmpRoot.toString());
        invokeInit(store);

        ColPaliPipeline pages = new ColPaliPipeline();
        setField(pages, "rasterizer", rasterizer);
        setField(pages, "textLayerProbe", probe);
        setField(pages, "sidecar", sidecar);
        setField(pages, "qdrant", qdrant);
        setField(pages, "imageStore", store);
        setField(pages, "prefetchMultiplier", 10);
        setField(pages, "multivectorUpsertBatchSize", 8);

        setField(backend, "pages", pages);
        setField(backend, "defaultVisualIndexEnabled", false);
        return backend;
    }

    private static Object getField(Object target, String name) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        return f.get(target);
    }

    /** Pages with no content stream at all: what a scanned PDF looks like to PDFBox. */
    private static byte[] makeBlankPdf(int numPages) throws java.io.IOException {
        try (org.apache.pdfbox.pdmodel.PDDocument doc = new org.apache.pdfbox.pdmodel.PDDocument()) {
            for (int i = 1; i <= numPages; i++) {
                doc.addPage(new org.apache.pdfbox.pdmodel.PDPage(
                        org.apache.pdfbox.pdmodel.common.PDRectangle.LETTER));
            }
            java.io.ByteArrayOutputStream baos = new java.io.ByteArrayOutputStream();
            doc.save(baos);
            return baos.toByteArray();
        }
    }

    private static byte[] makeTinyPdf(int numPages) throws java.io.IOException {
        try (org.apache.pdfbox.pdmodel.PDDocument doc = new org.apache.pdfbox.pdmodel.PDDocument()) {
            for (int i = 1; i <= numPages; i++) {
                org.apache.pdfbox.pdmodel.PDPage page = new org.apache.pdfbox.pdmodel.PDPage(
                        org.apache.pdfbox.pdmodel.common.PDRectangle.LETTER);
                doc.addPage(page);
                try (org.apache.pdfbox.pdmodel.PDPageContentStream cs =
                             new org.apache.pdfbox.pdmodel.PDPageContentStream(doc, page)) {
                    cs.beginText();
                    cs.setFont(new org.apache.pdfbox.pdmodel.font.PDType1Font(
                            org.apache.pdfbox.pdmodel.font.Standard14Fonts.FontName.HELVETICA), 12);
                    cs.newLineAtOffset(50, 700);
                    cs.showText("page " + i);
                    cs.endText();
                }
            }
            java.io.ByteArrayOutputStream baos = new java.io.ByteArrayOutputStream();
            doc.save(baos);
            return baos.toByteArray();
        }
    }

    private static void deleteTree(java.nio.file.Path dir) {
        if (dir == null || !java.nio.file.Files.exists(dir)) return;
        try (java.util.stream.Stream<java.nio.file.Path> walk = java.nio.file.Files.walk(dir)) {
            walk.sorted(java.util.Comparator.reverseOrder()).forEach(p -> {
                try { java.nio.file.Files.deleteIfExists(p); } catch (java.io.IOException ignored) {}
            });
        } catch (java.io.IOException ignored) {
        }
    }

    /** Wire everything by reflection — same pattern as the other tests. */
    private static QdrantBackend newBackend(String baseUrl) throws Exception {
        FileFetcher fetcher = new FileFetcher();
        setField(fetcher, "maxFileBytes", 100L * 1024 * 1024);
        setField(fetcher, "connectTimeoutSeconds", 5L);
        setField(fetcher, "requestTimeoutSeconds", 10L);
        invokeInit(fetcher);

        TextExtractor extractor = new TextExtractor();
        Field maxChars = TextExtractor.class.getDeclaredField("maxChars");
        maxChars.setAccessible(true);
        maxChars.setInt(extractor, 1_000_000);

        Chunker chunker = new Chunker();
        Field s = Chunker.class.getDeclaredField("sizeChars");
        s.setAccessible(true);
        s.setInt(chunker, 30);
        Field o = Chunker.class.getDeclaredField("overlapChars");
        o.setAccessible(true);
        o.setInt(chunker, 5);

        Embedder embedder = new Embedder();
        setField(embedder, "baseUrl", baseUrl + "/v1");
        setField(embedder, "apiKey", "");
        setField(embedder, "model", "test-embed");
        setField(embedder, "batchSize", 64);
        setField(embedder, "connectTimeoutSeconds", 5L);
        setField(embedder, "requestTimeoutSeconds", 10L);
        setField(embedder, "objectMapper", new ObjectMapper());
        invokeInit(embedder);

        QdrantClient qdrant = new QdrantClient();
        setField(qdrant, "baseUrl", baseUrl);
        setField(qdrant, "apiKey", "");
        setField(qdrant, "distance", "Cosine");
        setField(qdrant, "connectTimeoutSeconds", 5L);
        setField(qdrant, "requestTimeoutSeconds", 10L);
        setField(qdrant, "objectMapper", new ObjectMapper());
        invokeInit(qdrant);

        ChunkPipeline chunks = new ChunkPipeline();
        setField(chunks, "extractor", extractor);
        setField(chunks, "chunker", chunker);
        setField(chunks, "embedder", embedder);
        setField(chunks, "qdrant", qdrant);
        setField(chunks, "upsertBatchSize", 128);
        setField(chunks, "chunkStrategy", "sliding");

        StructuredExtractor structuredExtractor = new StructuredExtractor();
        setField(structuredExtractor, "maxChars", 10_000_000);
        setField(structuredExtractor, "headingFontRatio", 1.15);
        setField(chunks, "structuredExtractor", structuredExtractor);

        StructuralChunker structuralChunker = new StructuralChunker();
        setField(structuralChunker, "sizeChars", 500);
        setField(structuralChunker, "breadcrumbMaxChars", 120);
        setField(structuralChunker, "slidingFallback", chunker);
        setField(chunks, "structuralChunker", structuralChunker);

        // Existing tests use the text path only and don't enable visual index.
        // Wire a no-op ColPaliPipeline that reports the KB has no visual index
        // and treats the sidecar as unhealthy; with defaultVisualIndexEnabled=false
        // these never get exercised in the existing test cases.
        ColPaliPipeline pages = new ColPaliPipeline();
        setField(pages, "rasterizer", new PageRasterizer());
        setField(pages, "textLayerProbe", new TextLayerProbe());
        setField(pages, "qdrant", qdrant);
        setField(pages, "prefetchMultiplier", 10);
        // sidecar + imageStore stay null — they're only touched when visual is enabled.

        // Wire FusionEngine with strategies + ConfidenceCalculator. Existing
        // tests that hit the search path go through this even though most
        // exercise text-only mode (no visual index → mode resolves to text_only).
        ConfidenceCalculator confidence = new ConfidenceCalculator();
        setField(confidence, "weightText", 0.4);
        setField(confidence, "weightVisual", 0.4);
        setField(confidence, "weightAgreement", 0.2);
        setField(confidence, "thresholdHigh", 0.7);
        setField(confidence, "thresholdMedium", 0.4);
        setField(confidence, "textScoreFloor", 1.0);
        setField(confidence, "visualScoreFloor", 50.0);

        FusionEngine fusionEngine = new FusionEngine();
        setField(fusionEngine, "chunks", chunks);
        setField(fusionEngine, "pages", pages);
        setField(fusionEngine, "confidence", confidence);
        setField(fusionEngine, "strategies",
                new TestInstance<>(java.util.List.of(new RrfFusion(), new WeightedScoreFusion())));
        setField(fusionEngine, "defaultMode", "auto");
        setField(fusionEngine, "defaultStrategyName", "rrf");
        setField(fusionEngine, "rrfK", 60);
        setField(fusionEngine, "weightedText", 0.5);
        setField(fusionEngine, "weightedVisual", 0.5);
        setField(fusionEngine, "textScoreFloor", 1.0);
        setField(fusionEngine, "visualScoreFloor", 50.0);
        setField(fusionEngine, "nTextMultiplier", 4);
        setField(fusionEngine, "nPagesMultiplier", 2);
        ResultDeduper deduper = new ResultDeduper();
        setField(deduper, "enabled", true);
        setField(fusionEngine, "deduper", deduper);
        setField(fusionEngine, "dedupHeadroom", 2);

        // Async queue — wired but kept off the hot path for existing tests
        // (threshold = Integer.MAX_VALUE means every PDF runs synchronously).
        IngestQueue queue = new IngestQueue();
        java.nio.file.Path queueDir;
        try {
            queueDir = java.nio.file.Files.createTempDirectory("qb-queue-");
        } catch (java.io.IOException e) {
            throw new RuntimeException(e);
        }
        setField(queue, "persistencePath", queueDir.toString());
        setField(queue, "maxRetries", 3);
        setField(queue, "objectMapper",
                new ObjectMapper().registerModule(
                        new com.fasterxml.jackson.datatype.jsr310.JavaTimeModule()));
        try {
            var init = IngestQueue.class.getDeclaredMethod("init");
            init.setAccessible(true);
            init.invoke(queue);
        } catch (Exception e) {
            throw new RuntimeException(e);
        }

        QdrantBackend backend = new QdrantBackend();
        setField(backend, "fetcher", fetcher);
        setField(backend, "chunks", chunks);
        setField(backend, "pages", pages);
        setField(backend, "fusion", fusionEngine);
        setField(backend, "queue", queue);
        setField(backend, "defaultVisualIndexEnabled", false);
        setField(backend, "syncThresholdPages", Integer.MAX_VALUE);
        return backend;
    }

    /** Minimal CDI Instance<T> stand-in for tests. Iterates over a backing list. */
    private static final class TestInstance<T> implements jakarta.enterprise.inject.Instance<T> {
        private final java.util.List<T> backing;

        TestInstance(java.util.List<T> backing) {
            this.backing = backing;
        }

        @Override public java.util.Iterator<T> iterator() { return backing.iterator(); }
        @Override public jakarta.enterprise.inject.Instance<T> select(java.lang.annotation.Annotation... a) { throw new UnsupportedOperationException(); }
        @Override public <U extends T> jakarta.enterprise.inject.Instance<U> select(Class<U> c, java.lang.annotation.Annotation... a) { throw new UnsupportedOperationException(); }
        @Override public <U extends T> jakarta.enterprise.inject.Instance<U> select(jakarta.enterprise.util.TypeLiteral<U> t, java.lang.annotation.Annotation... a) { throw new UnsupportedOperationException(); }
        @Override public boolean isUnsatisfied() { return backing.isEmpty(); }
        @Override public boolean isAmbiguous() { return false; }
        @Override public void destroy(T instance) { }
        @Override public jakarta.enterprise.inject.Instance.Handle<T> getHandle() { throw new UnsupportedOperationException(); }
        @Override public Iterable<? extends jakarta.enterprise.inject.Instance.Handle<T>> handles() { return java.util.Collections.emptyList(); }
        @Override public T get() { return backing.isEmpty() ? null : backing.get(0); }
    }

    private static void invokeInit(Object o) throws Exception {
        var m = o.getClass().getDeclaredMethod("init");
        m.setAccessible(true);
        m.invoke(o);
    }

    private static void setField(Object target, String name, Object value) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        f.set(target, value);
    }
}
