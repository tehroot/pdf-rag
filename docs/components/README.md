# Component walkthroughs

One doc per core part of the application. Read whichever maps to the change
you're making — each is self-contained.

## The data path (Qdrant backend with visual indexing enabled)

```
                                ingest
                                ──────
agent ──MCP──► IngestTools.ingest_document
                  │
                  ▼
              IngestService (dispatcher: picks backend by name)
                  │
                  ▼
              QdrantBackend.ingest  ◄── orchestrator: generates doc_id,
                  │                      validates mode consistency,
                  │                      hard-fails on sidecar-down
                  ├──► FileFetcher (URL / path / inline → bytes)
                  │
                  ├──► ChunkPipeline.ingestChunks
                  │       │
                  │       │   strategy=sliding (default)        strategy=structural
                  │       │   ─────────────────────────         ─────────────────────────
                  │       ├──► TextExtractor.extractPerPage  │  StructuredExtractor.extractBlocks
                  │       │    (PDFBox per-page)             │  (Tika XHTML / PDF font heuristics)
                  │       ├──► Chunker.chunkPerPage          │  StructuralChunker.chunkBlocks
                  │       │    (page-tagged chunks)          │  (heading breadcrumbs; falls back
                  │       │                                  │   to sliding per-file on failure)
                  │       │    (a PDF with no text layer → 0 chunks when visual is on;
                  │       │     NoTextLayerException otherwise)
                  │       ├──► Embedder.embed (llama-server / vLLM) — embeds Chunk.embeddingText()
                  │       ├──► QdrantClient.ensurePayloadIndexes (idempotent, every ingest)
                  │       └──► QdrantClient.upsertPoints  → <kb> collection
                  │
                  └──► ColPaliPipeline.ingestPages   (if enable_visual_index=true)
                          │
                          ├──► PageRasterizer (PDFBox PDFRenderer → PNG)
                          ├──► TextLayerProbe (text_quality classification)
                          ├──► PageImageStore.store  → filesystem PNG store
                          ├──► ColPaliClient.embedPages  → Python sidecar (base64 float32 back)
                          └──► QdrantClient.upsertMultivectorPoints  → <kb>_pages
                               (QdrantGrpcUpserter, gRPC :6334, REST fallback)

                                search
                                ──────
agent ──MCP──► IngestTools.search_documents (retrieval_mode arg)
                  │
                  ▼
              IngestService.search
                  │
                  ▼
              QdrantBackend.search  ──► FusionEngine.search
                                          │
                  ┌───────────────────────┴───────────────────────┐
                  ▼                                               ▼
              ChunkPipeline.searchChunks                  ColPaliPipeline.searchPages
              (Embedder embed_query → Qdrant)             (ColPaliClient embed_query
                  │                                         → Qdrant multistage query
                  │                                           with prefetch+rerank)
                  │                                               │
                  └──────────────┬────────────────────────────────┘
                                 ▼
                          FusionStrategy.fuse  (RrfFusion or WeightedScoreFusion)
                          returns top_k × dedup headroom hits
                                 │
                                 ▼
                          ResultDeduper.collapse  (drop overlapping chunks,
                                 │                 backfill to top_k)
                                 ▼
                          ConfidenceCalculator.annotate
                                 │
                                 ▼
                          SearchResponse: fused hits + per-hit + response-level
                                          confidence + warnings + fusion_mode

         (INGEST_SEARCH_DEBUG_CANDIDATES=true logs the pre-fusion candidate
          lists and post-fusion scores at INFO — see ../eval/retrieval-eval.md)
```

## Pieces — Java side

| Layer | Doc | Class(es) |
|-------|-----|-----------|
| Agent-facing | [mcp-tools.md](mcp-tools.md) | `IngestTools` (7 tools: `ingest_document`, `search_documents`, `list_knowledge_bases`, `get_file_status`, `get_ingest_status`, `inspect_page`, `drop_visual_index`) |
| Routing | [dispatcher.md](dispatcher.md) | `IngestService`, `Backend` interface |
| Shared input | [file-fetcher.md](file-fetcher.md) | `FileFetcher` |
| DjVu input | [djvu-converter.md](djvu-converter.md) | `DjvuConverter` |
| OCR of DjVu files and scanned PDFs | [ocr.md](ocr.md) | `OcrEngine`, `ScannedPdfOcr` |
| Orchestration | [qdrant-backend.md](qdrant-backend.md) | `QdrantBackend` (mode validation, sync/queue routing, per-doc locks, no-text-layer handling) |
| Text pipeline | [text-extractor.md](text-extractor.md) | `TextExtractor` (Tika + PDFBox per-page; `NoTextLayerException`) |
| Text pipeline | [chunker.md](chunker.md) | `Chunker` (page-tagged chunks) |
| Text pipeline | **[structured-extractor.md](structured-extractor.md)** | `StructuredExtractor` + `Block` (Tika XHTML / PDF font heuristics) |
| Text pipeline | **[structural-chunker.md](structural-chunker.md)** | `StructuralChunker` (block packing + heading breadcrumbs) |
| Text pipeline | [embedder.md](embedder.md) | `Embedder` (llama-server / OpenAI-compat) |
| Visual pipeline | **[page-rasterizer.md](page-rasterizer.md)** | `PageRasterizer` (PDF → PNG) |
| Visual pipeline | **[text-layer-probe.md](text-layer-probe.md)** | `TextLayerProbe` (text_quality 0/1/2) |
| Visual pipeline | **[page-image-store.md](page-image-store.md)** | `PageImageStore` + `FilesystemPageImageStore` |
| Visual pipeline | **[colpali-client.md](colpali-client.md)** | `ColPaliClient` (HTTP → sidecar; base64 float wire encoding, one retry, `SidecarUnavailableException`) |
| Visual pipeline | **[colpali-pipeline.md](colpali-pipeline.md)** | `ColPaliPipeline` (orchestrator for visual ingest+search) |
| Visual pipeline | **[visual-dataflow.md](visual-dataflow.md)** | The cross-host data path: worker → balancer → sidecar (any host) → worker → Qdrant (ingest host); bytes and cost per hop, operating rules |
| Vector store | [qdrant-client.md](qdrant-client.md) | `QdrantClient` (REST: collections + points + multivector + multistage) |
| Vector store | [qdrant-client.md § QdrantGrpcUpserter](qdrant-client.md#qdrantgrpcupserter--multivector-upserts-over-grpc) | `QdrantGrpcUpserter` (multivector page upserts as packed float32 over gRPC, default transport; REST fallback) |
| Search-side | **[fusion-engine.md](fusion-engine.md)** | `FusionEngine` + `FusionStrategy` + `RrfFusion` + `WeightedScoreFusion` + `ConfidenceCalculator` |
| Search-side | **[result-deduper.md](result-deduper.md)** | `ResultDeduper` (collapse overlapping chunks in results) |
| Async ingest | **[ingest-queue.md](ingest-queue.md)** | `IngestJob` + `IngestQueue` + `IngestWorker` (visual-only jobs, transient requeue, requeue on shutdown) |
| Open WebUI pipeline | [openwebui-backend.md](openwebui-backend.md) | `OpenWebUiBackend` + helpers |
| Directory ingest (REST) | **[directory-ingest.md](directory-ingest.md)** | `DirectoryIngestService` + `IngestResource` (`POST /ingest/directory`) |
| Upload ingest (REST) | **[upload-ingest.md](upload-ingest.md)** | `UploadIngestService` + `UploadedDocumentStore` + `JobSourceSnapshots` + `UploadResource` (`POST /ingest/upload`) |
| Transports | [transports.md](transports.md) | `server-stdio`, `server-http` |
| Public search service | **[server-search.md](server-search.md)** | `server-search` module: `/v1/search`, `/v1/page`, `/v1/overlay`, `/healthz` (contract `openapi/search-v1.yaml`) |

**Bolded entries are new in the fusion design.** The others have been updated
to reflect their role in the new architecture.

## The Python sidecar (separate repo, in `sidecar/`)

| Doc | What it covers |
|-----|---------------|
| **[colpali-sidecar.md](colpali-sidecar.md)** | The whole `sidecar/` subdirectory: contract (incl. `f32b64`/`f16b64` wire encodings), model handles, numpy pooling, orjson responses, event-loop caveat, Dockerfiles, hardware/model picker. |

## Structure of each walkthrough

Most docs follow this shape:

1. **What it does** — one paragraph.
2. **Interface** — the public surface (methods, records) other components see.
3. **Internals** — how it works, with the wire shape or algorithm detail.
4. **Failure modes** — what can go wrong and what the caller sees.
5. **Why it's like this** — design notes, alternatives considered, gotchas.
6. **Tests** — what's covered, what isn't.

If you want the executive summary instead, [../architecture.md](../architecture.md)
keeps a 1-page view. To deploy, [../deployment.md](../deployment.md). To wire it
into a client, [../mcp-integration.md](../mcp-integration.md). To understand
the design decisions behind fusion, [../plans/colpali-fusion-v1.md](../plans/colpali-fusion-v1.md).
For the planned lexical (BM25/sparse) + dense hybrid on the text side, see
[../plans/lexical-bm25-hybrid-classic-v1.md](../plans/lexical-bm25-hybrid-classic-v1.md)
(client-side BM25, no new infra) and its learned-sparse follow-on
[../plans/lexical-bm25-hybrid-neu-v1.md](../plans/lexical-bm25-hybrid-neu-v1.md).
- [query-path.md](query-path.md) — one search end to end: the top_k chain, the Qdrant request, per-segment work, speedups in production and proposed.
- [qdrant-segments-and-hnsw.md](qdrant-segments-and-hnsw.md) — segments, per-segment HNSW, storage tiers, ZFS caching, the DTIC measurements and consolidation plan.
