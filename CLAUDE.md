# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

An MCP server that ingests documents into a vector store and lets an agent
search them. Two pluggable backends:

- **Qdrant** (default) — text pipeline (Tika + Chunker + Embedder) PLUS an
  optional parallel visual pipeline (PDFBox renderer → ColPali sidecar →
  Qdrant multivector collection). Search fuses both via RRF or weighted
  score and returns hits with per-hit + response-level confidence.
- **Open WebUI** — legacy / parallel target. Upload the raw file, poll
  until processing completes, attach the file id to a KB. No direct search.

Java 21, Quarkus 3.33.1, `quarkus-mcp-server` 1.12.0. Python 3.11+ for the
sidecar. Maven via `mvnvm`.

## Commands

```bash
mvn package                              # build everything; runs all Java tests
mvn package -DskipTests                  # skip tests
mvn -pl core test                        # core tests only — fast, no external services
mvn -pl core test -Dtest=RrfFusionTest   # single class
mvn -pl core test -Dtest=QdrantClientTest#queryMultistage_sendsExpectedShape_andParsesHits  # single method
mvn -pl server-http -am package -DskipTests   # rebuild one transport + deps

# Run (Qdrant backend: needs QDRANT_URL, EMBED_BASE_URL, EMBED_MODEL,
#                     plus COLPALI_SIDECAR_URL if visual indexing enabled)
java -jar server-stdio/target/quarkus-app/quarkus-run.jar    # stdio transport
java -jar server-http/target/quarkus-app/quarkus-run.jar     # Streamable HTTP at :8080/mcp
mvn -pl server-http quarkus:dev                              # HTTP transport, live reload

# Python sidecar
cd sidecar
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q                       # 32 tests, no torch needed (uses FakeModelHandle)
.venv/bin/pip install -e ".[ml]"          # add real ml deps for actual model loading
.venv/bin/colpali-server                   # run sidecar on :8090

# Whole stack via Docker. A committed docker-compose.override.yml symlink →
# docker-compose.gpu.yml is auto-loaded, so plain compose is GPU-by-default on
# an NVIDIA host. On a CPU host, bypass the override with an explicit base file.
docker compose up -d                       # GPU host: qdrant + llama + colpali(cuda) + pdf-rag-http
docker compose -f docker-compose.yml up -d # CPU host: ignores the GPU override

# Dev-pipeline wrappers (scripts/, see scripts/README.md) — handle .env, the
# GPU overlay, model download, and health checks for you:
scripts/bootstrap.sh                       # one-time: .env + embedding model + ./incoming
scripts/up.sh [--gpu]                      # start the stack (CPU, or CUDA sidecar)
scripts/status.sh / logs.sh / down.sh      # health probes / logs / teardown
scripts/build-images.sh [--gpu]            # docker compose build (no local Maven needed)
scripts/test.sh [--core|--full|--sidecar]  # run test suites
scripts/smoke.sh                           # end-to-end wiring check against a running stack
scripts/pipeline.sh [--gpu]                # full loop: test → build images → up → smoke
```

Tests are plain JUnit 5 + WireMock — **not** `@QuarkusTest`. They construct
beans by hand, set `@ConfigProperty` fields by reflection, and reflectively
invoke `@PostConstruct init()`. `mvn -pl core test` is under 15 seconds and
needs no live Qdrant, sidecar, or Open WebUI.

## Module layout

```
core/          ALL Java logic: backends, tool surface, fusion, tests.
server-stdio/  thin: core + quarkus-mcp-server-stdio
server-http/   thin: core + quarkus-mcp-server-http
server-search/ public search only: core + quarkus-rest-jackson, NO MCP, no ingest
               (docs/components/server-search.md; contract openapi/search-v1.yaml)
sidecar/       Python ColPali HTTP service (separate venv / image)
```

Quarkus MCP ships stdio and HTTP as **separate, mutually-exclusive Maven
artifacts**, so a single app can't expose both. All real code (`@Tool`
methods included) lives in `core` as CDI beans; each transport module is a
near-empty shell. **To add or change a tool, edit `core` only** — both
transports pick it up via CDI.

One exception: `server-http` also hosts a plain JAX-RS REST surface
(`server-http/src/main/java/org/hayden/rest/`, `quarkus-rest-jackson`
dependency) for the directory-ingest endpoint, served on the same port as
`/mcp`. The *logic* stays backend-agnostic in `core`
(`DirectoryIngestService`); only the HTTP binding is in `server-http` (stdio
has no REST). See [docs/components/directory-ingest.md](docs/components/directory-ingest.md).

## Architecture

```
core/src/main/java/org/hayden/
├── tools/IngestTools.java              # MCP @Tool surface (8 tools)
├── ingest/
│   ├── IngestService.java              # dispatcher: picks Backend by arg / default; ingest(req) + ingest(req, explicitDocId)
│   ├── IngestRequest / SearchRequest   # tool input records
│   ├── IngestResult / SearchResponse / SearchHit / InspectPageResult / PageText / DropVisualIndexResult
│   ├── DirectoryIngestService.java     # scan a dir → per-file ingest (REST endpoint backs onto this)
│   ├── DirectoryIngestRequest / DirectoryIngestResponse / DirectoryFileOutcome
│   ├── UploadIngestService.java        # POST /ingest/upload orchestration: store → per-file ingest
│   ├── UploadedDocumentStore.java      # durable store: sanitize, atomic write, conflicts, ZIP, delete
│   ├── JobSourceSnapshots.java         # hardlink-pin a queued job's bytes; released on terminal status
│   ├── BatchIngestExecutor.java        # shared bounded-parallel fan-out (directory + upload)
│   ├── UploadIngestRequest / UploadIngestResponse
│   ├── FileFetcher.java                # url / path / inline → FetchedFile (shared)
│   └── IngestException.java            # + SourceConflict(409) / InsufficientStorage(507) / PayloadTooLarge(413) subtypes
├── jobs/
│   ├── IngestJob.java                  # record: status + request + result + retry counter
│   ├── JobStatus.java                  # enum: QUEUED / IN_PROGRESS / COMPLETED / FAILED
│   ├── IngestQueue.java                # in-memory + file-backed persistence
│   └── IngestWorker.java               # background thread pool draining the queue
└── backend/
    ├── Backend.java                    # interface: name() / ingest() / search() / listKnowledgeBases()
    ├── KnowledgeBaseSummary.java
    ├── qdrant/
    │   ├── QdrantBackend.java          # thin orchestrator
    │   ├── ChunkPipeline.java          # text side: extract → chunk → embed → upsert
    │   ├── ColPaliPipeline.java        # visual side: render → embed → upsert
    │   ├── PageHit.java
    │   ├── TextExtractor.java          # Tika (single-blob) + PDFBox (per-page for PDFs)
    │   ├── Chunker.java                # sliding window, page-tagged chunks
    │   ├── StructuredExtractor.java    # block extraction: Tika XHTML / PDF font heuristics
    │   ├── StructuralChunker.java      # packs Blocks into chunks + heading breadcrumbs
    │   ├── Block.java                  # HEADING/PARAGRAPH/LIST/TABLE + headingPath
    │   ├── Embedder.java               # OpenAI-compatible /v1/embeddings
    │   ├── QdrantClient.java           # REST: collections + points + multivector + multistage
    │   ├── PageRasterizer.java         # PDFBox PDFRenderer → PNG
    │   ├── TextLayerProbe.java         # per-page text_quality 0|1|2
    │   ├── ColPaliClient.java          # HTTP client for the Python sidecar
    │   ├── PageImageStore.java         # interface for out-of-Qdrant PNG storage
    │   ├── FilesystemPageImageStore.java   # v1 impl
    │   ├── UuidV5.java                 # deterministic point IDs
    │   ├── Chunk.java
    │   └── fusion/
    │       ├── FusionStrategy.java     # interface
    │       ├── RrfFusion.java          # default
    │       ├── WeightedScoreFusion.java
    │       ├── FusionConfig.java
    │       ├── ConfidenceCalculator.java
    │       ├── ResultDeduper.java      # collapses overlapping chunks in results
    │       └── FusionEngine.java       # resolves mode + dispatches + annotates
    └── openwebui/
        ├── OpenWebUiBackend.java       # implements Backend
        ├── OpenWebUiClient.java        # REST: /knowledge, /files, multipart upload
        ├── KnowledgeService.java       # find-or-create KB
        ├── FileUploadService.java      # upload + poll until processed
        ├── OpenWebUiException.java
        └── dto/
```

`IngestTools` exposes eight `@Tool` methods, all `@Blocking`:
`ingest_document`, `search_documents`, `list_knowledge_bases`,
`delete_document` (Qdrant; by doc_id), `get_file_status` (Open WebUI),
`inspect_page` (Qdrant visual), `get_ingest_status` (async queue),
`drop_visual_index` (admin).

`server-http` additionally exposes a plain REST surface (`org.hayden.rest.*`,
`quarkus-rest-jackson`) for bulk/operational use: `POST /ingest/directory`,
`POST /ingest/upload` (multipart push into the durable `/documents` store;
see [docs/components/upload-ingest.md](docs/components/upload-ingest.md)),
DjVu files are converted to PDF with OCR in the worker, see
[docs/components/djvu-converter.md](docs/components/djvu-converter.md),
`GET /ingest/status/{jobId}`, `GET /ingest/jobs` (list, `?status=` filter),
`DELETE /ingest/document` (by `doc_id` or `source_path`; add
`&delete_source=true` — `doc_id` only — to also remove the stored file), plus KB status on
`GET /kb` (listing with per-KB + total distinct-document counts via the
Qdrant facet API), `GET /kb/{name}`, and `DELETE /kb/{name}?confirm=true`
(full teardown: chunk + pages collections, page images, queued jobs). Logic is in `core`
(`DirectoryIngestService`, `IngestService`); see
[docs/components/directory-ingest.md](docs/components/directory-ingest.md).
In the Docker deployment, paths in `POST /ingest/directory` resolve *inside
the container*: the `./incoming` inbox is at `/docs` (`INGEST_INBOX`) and the
host's `$HOME` at `/host` (`INGEST_HOST_ROOT`, compose-level var — set `/` on
Linux for the whole host FS), both read-only.

`IngestService.ingest()` / `.search()` pick a `Backend` by `req.backend()`
or the configured default (`ingest.backend.default`, env `INGEST_BACKEND`),
then delegate.

### Qdrant ingest pipeline

`QdrantBackend.ingest`:

1. `FileFetcher` resolves URL / path / inline → `FetchedFile`.
2. Generate `docId = UUID.randomUUID()`.
3. Validate mode consistency (KB has visual index? request has visual? must match).
4. Pre-flight sidecar health check if visual requested → hard-fail if down.
5. **Always:** `ChunkPipeline.ingestChunks(req, file, docId)` →
   `TextExtractor.extractPerPage` → `Chunker.chunkPerPage` → `Embedder.embed`
   → `QdrantClient.upsertPoints` to `<kb>` collection. With
   `ingest.chunk.strategy=structural` the extract+chunk steps become
   `StructuredExtractor.extractBlocks` → `StructuralChunker.chunkBlocks`
   (heading-aware packing; embedded text gets a heading-breadcrumb prefix via
   `Chunk.embeddingText()`, stored `text` stays clean, payload gains
   `heading_path`); falls back to sliding per-file on extraction failure.
   Payload indexes (doc_id, filename, chunk_index, page_start, page_end) are
   ensured idempotently on every ingest.
6. **If `enable_visual_index=true`:** `ColPaliPipeline.ingestPages(req, file, docId)`
   → `PageRasterizer.renderAll` → `TextLayerProbe.probe` →
   `PageImageStore.store` → `ColPaliClient.embedPages` →
   `QdrantClient.upsertMultivectorPoints` to `<kb>_pages` collection
   (named vectors: `original` + `pooled_rows` + `pooled_cols`, MAX_SIM
   comparator; `original` is rerank-only: HNSW off, binary quantization
   `always_ram`, full vectors `on_disk` — RAM holds only BQ codes + pooled).

### Sync vs async routing (split visual ingest)

After step 4 (sidecar health check) and before step 5, `QdrantBackend.ingest`
calls `shouldQueue(file, visualRequested)`:

- **Fully sync** (steps 5+6 run immediately, returns full `IngestResult`) if
  any of: text-only ingest, non-PDF file, PDF below
  `ingest.queue.sync_threshold_pages` (default 20).
- **Split** otherwise: `<kb>_pages` is created eagerly (dim from sidecar
  `/info` — keeps the visual-capability flag truthful for mode validation
  while jobs drain), step 5 (text) runs **synchronously**, and only step 6
  (visual) is queued as a `JobKind.VISUAL` job. Returns
  `IngestResult.queuedVisual{jobId, "queued", N chunks, 0 pages}` — the doc
  is text-searchable immediately; the queue is a pure VLM lane (continuous
  GPU work, no Tika/bge gaps). Chunks and pages join at search time via the
  shared docId, so no ingest-time link is needed.

Queued jobs persist to `${INGEST_QUEUE_PATH}/<jobId>.json` and are drained by
the `IngestWorker` thread pool (`ingest.queue.worker_threads`, default 1;
`2` overlaps one worker's rasterizing with another's GPU embedding — the GPU
compose overlay defaults to 2). The
worker re-fetches the file from the persisted request and dispatches on
`job.effectiveKind()`: `VISUAL` → pages only; `FULL` (legacy jobs persisted
before the split, `kind == null`) → both pipelines as before. The agent polls
`get_ingest_status(job_id)` to track progress.

At-least-once on restart: any `IN_PROGRESS` job at startup is requeued
(`retryCount++`) up to `ingest.queue.max_retries` (default 3). A sidecar-down
failure mid-drain is transient, not terminal: the worker requeues the job with
no retry penalty and backs off 5–60 s (`SidecarUnavailableException`); compose
also gates `pdf-rag-http` on the sidecar's `service_healthy`. See
[docs/components/ingest-queue.md](docs/components/ingest-queue.md) and
[docs/plans/split-visual-ingest-v1.md](docs/plans/split-visual-ingest-v1.md).

### Qdrant search pipeline (fusion)

`QdrantBackend.search` → `FusionEngine.search`:

1. Resolve `retrieval_mode` (auto / fusion / text_only / colpali_only) against
   KB capability. Apply fallback matrix, collect warnings.
2. Run the right pipelines (text + visual for fusion; just one for the others).
3. Pre-fusion list sizes: `nText = 4 × top_k`, `nPages = 2 × top_k`.
4. Apply `FusionStrategy` (`RrfFusion` default, `WeightedScoreFusion`
   alternative). Joins chunks to pages via `(docId, pageStart..pageEnd)`.
   Strategies return `top_k × ingest.search.dedup.headroom` hits;
   `ResultDeduper` then collapses overlapping chunks of the same doc
   (char-range overlap when offsets present, chunk-index adjacency otherwise)
   back down to `top_k`, backfilling from deeper candidates.
   Set `INGEST_SEARCH_DEBUG_CANDIDATES=true` to log pre-fusion candidate
   lists + post-fusion scores at INFO on every search (the retrieval-accuracy
   debugging substrate; see docs/eval/retrieval-eval.md).
5. Annotate via `ConfidenceCalculator`:
   `0.4 × text * text_trust + 0.4 × visual + 0.2 × agreement`,
   bucketed high (>0.7) / medium (>0.4) / low. Response confidence = max of
   per-hit. `text_trust = text_quality / 2.0` from the chunk's source page.

### Open WebUI pipeline

Unchanged. `OpenWebUiBackend.ingest`: find-or-create KB → multipart upload
→ poll `/files/{id}/process/status` until completed → `POST
/knowledge/{id}/file/add`. `OpenWebUiBackend.search()` throws unsupported.

### Python sidecar

`sidecar/` — separate Python project. FastAPI service exposing the contract
`ColPaliClient` consumes: `/healthz`, `/info`, `/embed_pages`, `/embed_query`.
Runs ColPali / ColQwen2 / ColSmolVLM / ColFlor via the `colpali-engine`
library, plus TomoroAI colqwen3 models (Qwen3-VL backbone, 320-dim head) via
`trust_remote_code` in a dedicated handle — `loader.handle_class_for` routes
"tomoro" names BEFORE the "colqwen" substring match, or the checkpoint gets
forced through Qwen2-VL modeling and crashes. Qwen3-VL-class models use
sequence-bucket pooling (dynamic resolution, no square grid) and the
`COLPALI_MAX_VISUAL_TOKENS` cap (default 1280). Model name is configurable
(`COLPALI_MODEL`). The Java side stays model-agnostic via `/info`.

## Gotchas (non-obvious, will bite you)

- **`HttpClient` must be pinned to HTTP/1.1.** `OpenWebUiClient.init()`,
  `FileFetcher.init()`, `Embedder.init()`, `ColPaliClient.init()`,
  `QdrantClient.init()` all call `.version(HTTP_1_1)`. Without this,
  `java.net.http` sends a cleartext h2c upgrade trio that uvicorn (sidecar +
  Open WebUI) and llama-server both reject.

- **Open WebUI async processing race.** `POST /api/v1/files/` returns
  immediately; content extraction + embedding happen in the background.
  Don't `/file/add` until status reports `completed`.
  `FileUploadService.waitUntilProcessed` is the guard.

- **Qdrant collection dim is immutable.** Switching `EMBED_MODEL` or
  `COLPALI_MODEL` without re-creating collections fails loudly at
  `ensureCollection` time.

- **Mode mismatch on existing KB is hard-rejected.** Ingesting
  `enable_visual_index=false` into a visual-enabled KB (or vice versa)
  throws with a clear "create a new KB" message. No `force_mode_change` in v1.

- **Sidecar-down asymmetry.** Ingest with visual requested + sidecar down →
  hard-fail. Search with visual-enabled KB + sidecar down → soft-degrade to
  `text_only_fallback` with a warning.

- **Cross-module CDI discovery needs a Jandex index.** `core/pom.xml` runs
  `jandex-maven-plugin`, and each transport module's `application.properties`
  has `quarkus.index-dependency.core.*`. Without both, `tools/list` returns `[]`.

- **stdio: stdout is sacred.** It carries JSON-RPC framing only.
  `server-stdio/application.properties` routes logs to stderr and disables
  the banner. Never `System.out.println` from `core/`.

- **`/api/v1/knowledge/` returns `{items, total}`**, not a bare array. Open
  WebUI's real shape drifts from its docs. `KnowledgePage` wraps it.

- **Point IDs are UUID v5, deterministic — and docId is random EXCEPT for
  directory ingest.** `UuidV5.forChunk(docId, chunkIndex)` /
  `forPage(docId, pageNumber)` produce identical IDs given identical inputs.
  The MCP `ingest_document` path uses `QdrantBackend.ingest(req)` → a fresh
  `docId = UUID.randomUUID()` every call, so re-ingesting the same file ALWAYS
  creates new points and the old copy's chunks remain. The **directory-ingest**
  path instead supplies a deterministic `docId = UuidV5.forSource(kb, absPath)`
  via `ingest(req, explicitDocId)`, so re-scanning a directory overwrites each
  file's points in place (idempotent). `doIngest` **deletes the docId's prior
  points before writing** (`chunks.deleteDoc` / `pages.deleteDoc`), so a changed
  file that yields fewer chunks leaves no stale tail; on the random-docId MCP
  path that delete matches nothing (a cheap no-op — the old copy under the
  previous random id still remains). Before/after chunking comparisons still
  want fresh KBs (see docs/eval/retrieval-eval.md); no dedupe by source URL.

- **`trust_remote_code` checkpoints must be revision-pinned.** The sidecar
  *executes* code shipped by the model repo (`modeling_colqwen3.py` for the
  tomoro handle). With no `revision`, `from_pretrained` tracks `main`, so an
  upstream push changes what production runs with zero change on our side. On
  2026-08-14 `TomoroAI/tomoro-colqwen3-embed-4b` migrated to transformers 5.x
  and the next container recreate died at startup with `AttributeError: 'list'
  object has no attribute 'items'` (its code now expects `_tied_weights_keys`
  to be a dict; transformers 4.x gives a list). `COLPALI_MODEL_REVISION` pins
  it; `bf790bd8780b098b86453444632a184bb770be1a` is the last 4.x-compatible
  revision. Same weights, same 320-dim head — pinning needs no re-index.
  Note the sidecar's `transformers>=4.57.2,<5.0` pin is now behind the
  ecosystem: colpali-engine 0.3.18+ requires `transformers>=5.3`.

- **`<kb>_pages` is the visual-index capability flag.** Implicit state.
  `ColPaliPipeline.isEnabledFor(kbName)` calls `qdrant.getCollection(<kb>_pages)
  != null`. No separate metadata store.

- **Uploads are durable; `/documents` is the corpus of record.** There is no
  reaper and no retention window — `POST /ingest/upload` writes to a permanent
  store that queued jobs re-read and re-indexes depend on. Never "clean up"
  `/documents` in code; deletion is `DELETE /ingest/document?delete_source=true`
  (doc_id only) or an operator. Related invariants: `kb_name` is validated as a
  single path segment BEFORE any path is built; a queued visual job's persisted
  request points at a hardlink under `<root>/.jobs/<jobId>/` so a replace-upload
  can't swap its bytes; and `QdrantBackend.doIngest` holds a per-doc-id lock
  across deleteDoc + write — don't "simplify" any of these away.

- **A Qdrant key fault never falls back to REST.** The gRPC page upsert falls
  back to REST on a transport fault (WARN line), but gRPC `UNAUTHENTICATED` /
  `PERMISSION_DENIED` throws `QdrantAuthException` and fails the batch: a wrong
  or read-only key must not hide behind the fallback. Keys come from the
  `docker-compose.auth.yml` overlay (D12); see docs/deployment.md "Qdrant API keys".

- **Multivector upserts MUST stay batched small.** A ColQwen2-class page point
  is ~1.5–2 MB as JSON (original + pooled multivectors) and Qdrant rejects
  request bodies over its ~32 MB cap — an unbatched multi-page upsert fails
  with an I/O error *after* all render/embed work is spent (this killed 100+
  real visual jobs before `ingest.qdrant.multivector-upsert-batch-size`
  existed). The text side's `INGEST_QDRANT_UPSERT_BATCH=128` is tuned for
  ~8 KB chunk points; never reuse it for pages.

- **Concurrent ingests race on collection creation.** Parallel directory
  ingest and multi-worker visual queues can both GET-404 then PUT-create the
  same collection; `ensureCollection`/`ensureMultivectorCollection` tolerate
  the loser's conflict by re-reading and validating. Don't "simplify" that
  try/catch away.

## Live deployment facts (R530 "huge-dumb", 192.168.1.76) — as of 2026-09-23

Read this before touching the R530. Details and the reasoning:
[docs/components/qdrant-segments-and-hnsw.md](docs/components/qdrant-segments-and-hnsw.md),
[docs/deployment.md](docs/deployment.md) "Bulk directory loads".

- **Layout.** Repo clone `/srv/pdf-rag` (tracks `main`); `.env` pins
  `COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.pool.yml`
  (without it a recreate silently drops the sidecar pool: verify
  `COLPALI_SIDECAR_URL=http://colpali-lb:8090` on `pdf-rag-http` after any
  `up`). Qdrant data `QDRANT_DATA_DIR=/tank/qdrant` (ZFS dataset on two
  spinning mirrors); `tank/qdrant-old` is the pre-consolidation copy kept
  until the user says to destroy it. Page images `/tank/page-images`,
  corpus `/tank/documents/archive-org-dtic`.
- **Knowledge base `dtic_archive`.** 12,167 PDFs, 934,834 pages, 2,012,201
  chunks (exact counts via `POST /collections/<c>/points/count` with
  `exact: true`; the collection-info counters are approximate).
  `dtic_archive_pages`: 18 segments, `default_segment_number` 18,
  `max_segment_size` 100 GB, `indexing_threshold` 20,000; `original`
  binary-quantized in RAM + f32 on disk; pooled vectors f32 on disk with
  an int8 `always_ram` copy (done 2026-09-23). Service prefetch defaults:
  `hnsw_ef` 128, oversampling 2.0 with f32 rescoring — do not drop the
  oversampling on a quantized collection (top-1 falls to 0.94). Never raise
  `indexing_threshold` for a load without also setting the segment cap,
  and never `PATCH` `optimizers_config` mid-round: it cancels the merges
  in flight.
- **Memory budget.** 188 GB RAM: Qdrant ~62 GB anonymous (binary
  originals) + int8 pooled ~19 GB, ARC capped at 24 GiB at runtime
  (`/etc/modprobe.d/zfs.conf` still says 64/63 GiB → reverts at reboot),
  ingest JVM `-Xmx48g` during loads. Page-cache residency of mapped files
  is not guaranteed and search must not depend on it.
- **NVMe.** Samsung 970 EVO 2 TB (S6S2NS0W323712L) = L2ARC on `tank`
  (persistent; warm with a sequential read of the hot files with
  `l2arc_noprefetch=0`, then restore 1). ADATA 2L44291A9GEG: blank spare.
  ADATA 2L422L142JKP (nvme1n1): defective, do not use. WD Black: Windows.
- **Accelerators.** The prefetch service contract, fleet benchmarks and
  the Xeon Phi material are centralized in `docs/accelerators/`; read it
  before touching the GPU index, the Phi, or `ColPaliPipeline`'s prefetch.
- **Benchmark assets** in `/srv/pdf-corpus/ingest/recall/`: 50 embedded
  queries, exact top-100 ground truth per pooled vector, `recall_check.py
  <ef>`, `concurrency.py <clients> <secs> <ef> [vector]`, `rescore_check.py
  agree|load N`. Operational scripts and logs in `/srv/pdf-corpus/ingest/`
  (bulk runner copy `ingest_runner2.py`, dup audit, systemd units used for
  long tasks: `systemd-run --unit=<name> ...`; never run long jobs from a
  laptop-side shell loop).
- **Sidecar pool.** `colpali-lb` (nginx) → local `colpali-server` (A4500)
  + 8 replicas on big-dumb 192.168.1.45 (:8100-8103, :8110-8113); the
  balancer's `/healthz` probes only the local replica (1 s timeout), so a
  busy local sidecar can make submits report "sidecar unreachable". The
  chat LLM on big-dumb is stopped while the replicas run.
- **Model.** `TomoroAI/tomoro-colqwen3-embed-4b` @ bf790bd, 320-dim, up to
  1,280 visual tokens per page (`max_visual_tokens`, ~32 px per token at
  150 dpi render); `pooled_rows` / `pooled_cols` are 32-bucket
  *sequence* pools (contiguous / strided), not image rows and columns.

## Configuration

Env vars (consumed via `@ConfigProperty`, see
`core/src/main/resources/application.properties`):

| Var | Purpose | Default |
|---|---|---|
| `INGEST_BACKEND` | `qdrant` or `openwebui` (when tool omits `backend`) | `qdrant` |
| `INGEST_DEFAULT_VISUAL_INDEX` | per-KB visual default (when tool omits `enable_visual_index`) | `true` |
| `RETRIEVAL_MODE` | search default | `auto` |
| `FUSION_STRATEGY` | `rrf` / `weighted` | `rrf` |
| `QDRANT_URL` | Qdrant REST root | `http://localhost:6333` |
| `QDRANT_API_KEY` | `api-key` header on REST and gRPC; with `docker-compose.auth.yml` also Qdrant's full key | *(empty)* |
| `QDRANT_READ_ONLY_API_KEY` | Qdrant's read-only key (`docker-compose.auth.yml`); for server-search and read-only tools | *(none)* |
| `EMBED_BASE_URL` | OpenAI-compatible embeddings root | `http://localhost:8081/v1` |
| `EMBED_API_KEY` | `Authorization: Bearer …` | *(empty)* |
| `EMBED_MODEL` | model name | `bge-large-en-v1.5` |
| `EMBED_BATCH_SIZE` | batch size per `/embeddings` | `64` |
| `INGEST_CHUNK_SIZE_CHARS` | chunk size in characters (compose defaults it to `700` — bge's 512-token cap) | `1500` |
| `INGEST_CHUNK_OVERLAP_CHARS` | adjacent-chunk overlap | `200` |
| `INGEST_CHUNK_STRATEGY` | `sliding` or `structural` (heading-aware + breadcrumbs) | `sliding` |
| `INGEST_CHUNK_HEADING_FONT_RATIO` | PDF heading threshold vs body font | `1.15` |
| `INGEST_CHUNK_BREADCRUMB_MAX_CHARS` | cap on breadcrumb prefix in embedded text | `120` |
| `INGEST_QDRANT_UPSERT_BATCH` | chunk points per Qdrant upsert call (text side) | `128` |
| `INGEST_QDRANT_MULTIVECTOR_UPSERT_BATCH` | page points per multivector upsert (visual side; see gotcha) | `8` |
| `INGEST_DIRECTORY_PARALLELISM` | files ingested concurrently per `POST /ingest/directory` | `4` |
| `INGEST_UPLOAD_ROOT` | upload document store root (container: `/documents`) | `~/.pdf-rag-ingest/documents` |
| `INGEST_DOCUMENTS_DIR` | compose volume/bind for `/documents` (R530: `/tank/documents`) | `documents` |
| `INGEST_UPLOAD_PARALLELISM` | files ingested concurrently per `POST /ingest/upload` | `4` |
| `INGEST_UPLOAD_MAX_FILES` | parts accepted per upload request | `200` |
| `INGEST_UPLOAD_MAX_REQUEST_BYTES` | app-level request cap; keep equal to `UPLOAD_MAX_BODY_SIZE` | `2147483648` |
| `INGEST_UPLOAD_MIN_FREE_BYTES` | store free-space reserve (breach → HTTP 507) | `10737418240` |
| `INGEST_UPLOAD_FSYNC` | fsync each stored file before the atomic rename | `true` |
| `INGEST_UPLOAD_REQUIRE_MOUNT` | refuse uploads when the root isn't a mount point | `true` |
| `INGEST_UPLOAD_ZIP_ENABLED` | expand uploaded `.zip` parts | `true` |
| `INGEST_UPLOAD_ZIP_MAX_ENTRIES` | entries per archive | `500` |
| `INGEST_UPLOAD_ZIP_MAX_UNCOMPRESSED_BYTES` | zip-bomb cap | `2147483648` |
| `UPLOAD_MAX_BODY_SIZE` | Quarkus HTTP body cap (primary 413 defence; server-http) | `2G` |
| `UPLOAD_TMP_DIR` | multipart temp dir — must share the store's dataset | `<root>/.tmp`; compose: `/documents/.tmp` |
| `COLPALI_PREFETCH_MULTIPLIER` | multistage prefetch = N × top_k | `10` |
| `COLPALI_RERANK_RESCORE` | rescoring on the `original` rerank, always sent; Qdrant's default flips to true at 1.16.1 | `false` |
| `QDRANT_POOLED_URL` | split query (P5 5f): the pooled-vector Qdrant (`qdrant-pooled`, compose profile `pooled`); `off` = no dual write, no split | `off` |
| `QDRANT_POOLED_QUERY_TIMEOUT_MS` | split prefetch timeout; past it the query falls back to one instance | `3000` |
| `INGEST_COLPALI_POOLED_WRITE` | dual write of new pages to `<kb>_pages_pooled` | `false` |
| `INGEST_COLPALI_SPLIT_QUERY` | split read: prefetch on the pooled instance, rerank on the main one | `false` |
| `INGEST_SEARCH_VISUAL_MAX_PAGES` | result depth (P5 5b): the most pages the visual side ranks on the split path; 0 = no cap (server-search sets 200) | `0` |
| `INGEST_SEARCH_VISUAL_MAX_PAGES_SINGLE` | the same on the single-instance path, the split fallback and the open breaker (server-search sets 20) | `0` |
| `COLPALI_PREFETCH_MAX` | the most prefetch candidates per pooled vector after the multiplier; 0 = no cap (server-search sets 400) | `0` |
| `INGEST_SPARSE_ENABLED` | create new KBs with `text_bm25` sparse vectors and write sparse vectors on ingest (does not gate search) | `false` |
| `INGEST_SPARSE_MODE` | active `SparseEncoder` implementation (`bm25`) | `bm25` |
| `INGEST_SPARSE_FUSION` | server-side Qdrant fusion for hybrid dense+BM25 text search (`rrf` or `dbsf`) | `rrf` |
| `INGEST_SPARSE_PREFETCH_MULT` | per-leg prefetch multiplier for hybrid text search | `5` |
| `INGEST_SPARSE_PREFETCH_MAX` | per-leg prefetch cap for hybrid text search; 0 = no cap (server-search sets 400) | `0` |
| `INGEST_SPARSE_INDEX_ON_DISK` | store new sparse inverted indexes on disk (`false` = RAM-resident) | `false` |
| `INGEST_SPARSE_BACKFILL_WORKERS` | UUID-sharded parallel workers for `POST /kb/{name}/lexical/backfill` (`1, 2, 4, 8, 16`) | `4` |
| `INGEST_SPARSE_BM25_K1` / `_B` / `_AVGLEN` | client-side BM25 parameters (`avg-len` measured at 86.1 on 11.61M DTIC chunks) | `1.5` / `0.75` / `90.0` |
| `INGEST_COLPALI_SPLIT_FALLBACK_HOLD_SECONDS` | circuit breaker: after a pooled instance fault (I/O, timeout, 5xx) skip the split for N s, then one probe; 0 = no hold | `30` |
| `INGEST_SEARCH_DEBUG_CANDIDATES` | log candidate lists + scores at INFO | `false` |
| `INGEST_SEARCH_DEDUP` | collapse overlapping chunks in results | `true` |
| `COLPALI_SIDECAR_URL` | sidecar root | `http://localhost:8090` |
| `COLPALI_BATCH_SIZE` | client-side batch for `/embed_pages` | `8` |
| `COLPALI_PAGE_WINDOW` | pages that a worker renders, embeds and stores as one group; bounds the memory of a job; `0` = whole document | `24` |
| `INGEST_PAGE_STORE_IMPL` | `filesystem` (only v1) | `filesystem` |
| `INGEST_PAGE_STORE_ROOT` | filesystem root for PNGs | `${user.home}/.pdf-rag-ingest/page-images` |
| `OPEN_WEBUI_BASE_URL` | (legacy backend) | `http://localhost:3000` |
| `OPEN_WEBUI_API_KEY` | (legacy) Bearer token | *(empty)* |
| `PORT` | server-http port | `8080` |
| `MCP_CORS_ORIGINS` | CORS allow-list (Streamable HTTP) | `*` |
| `SWAGGER_UI_ALWAYS_INCLUDE` | serve Swagger UI on the built server-http, not just dev (build-time; `/q/openapi` schema is always served) | `true` |

Many more tunables (poll backoffs, fusion weights, confidence thresholds,
text_quality thresholds, etc.) are `ingest.*` keys in the same file. Full
list in [docs/architecture.md](docs/architecture.md).

## Qdrant REST contract (used by `QdrantClient`)

| Method | Path | Use |
|---|---|---|
| GET | `/collections` | list |
| GET | `/collections/{name}` | get (returns 404 → null) |
| PUT | `/collections/{name}` | create (single-vector or multivector named) |
| DELETE | `/collections/{name}` | delete (idempotent on 404) |
| PUT | `/collections/{name}/index?wait=true` | create payload index (idempotent via payload_schema diff) |
| PUT | `/collections/{name}/points?wait=true` | upsert (single or multivector) |
| POST | `/collections/{name}/points/delete?wait=true` | delete points by `doc_id` filter |
| POST | `/collections/{name}/points/search` | single-vector ANN search |
| POST | `/collections/{name}/points/query` | multistage prefetch+rerank query |
| POST | `/collections/{name}/facet` | distinct doc_id count (NOT under `/points` — verified live) |

## ColPali sidecar contract (used by `ColPaliClient`)

| Method | Path | Use |
|---|---|---|
| GET | `/healthz` | liveness; reports `ready: bool` |
| GET | `/info` | self-report (model_name, vector_dim, batch_size, device) |
| POST | `/embed_pages` | embed page images (base64 PNG → multivectors) |
| POST | `/embed_query` | embed query string → multi-token vectors |

## Smoke-testing

stdio: pipe JSON-RPC frames into the jar (`initialize` →
`notifications/initialized` → `tools/call`). Logs on stderr, JSON-RPC on
stdout. `list_knowledge_bases` is the cheapest auth+wiring check.
`ingest_document` with a small PDF URL exercises the whole pipeline
(extraction, embedding, optional visual side via sidecar, Qdrant collection
creation, upsert).

HTTP: `docker compose up -d` (GPU host; on a CPU host use `docker compose -f
docker-compose.yml up -d` to skip the GPU override), then point an MCP client
at `http://localhost:8080/mcp`. The same port also serves the REST surface
(`/ingest/*`) and its OpenAPI docs — Swagger UI at
`http://localhost:8080/q/swagger-ui`, schema at `http://localhost:8080/q/openapi`
— which double as a quick "is the REST layer up?" check.

## Component walkthroughs

Detailed per-class docs in `docs/components/` — start with
[docs/components/README.md](docs/components/README.md) for the index and
data-flow diagram. The most consequential new pieces:

- `docs/components/fusion-engine.md` — RRF + weighted strategies + confidence
- `docs/components/colpali-pipeline.md` — visual ingest + search orchestration
- `docs/components/colpali-sidecar.md` — the Python service
- `docs/components/qdrant-backend.md` — the orchestrator pattern
- `docs/components/qdrant-client.md` — multivector + multistage REST shapes
