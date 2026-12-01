# Qdrant's multivector guidance: overlap and gaps with our design

Discussion record. 2026-10-26.

Scope: what three Qdrant sources teach about multivector and PDF retrieval, how
much of our built and planned work they already cover, where we fall short, where
their guidance does not fit our scale, and starting points for new work and
architectures. The test plan additions that follow from this record are a separate
discussion.

**Legend.** **[measured]** = a fact from this repo or the live deployment.
**[external]** = from a third-party source, not tested here. **[idea]** = a
proposal, not built. **[estimate]** = a judgement, not a measurement.

## Summary

- Qdrant documents most of our cheap-search recipe: multistage prefetch then
  rerank, `m=0` on the rerank vector, pooled document vectors, int8 with
  oversampling. Our visual pipeline is aligned with it. [external]
- About 35–45 % of our *planned* effort duplicates what Qdrant ships, or depends
  on two tests that we have not run (MUVERA and asymmetric binary). The IVF map
  (Strategy D) is the most duplicated item. [estimate]
- Our three largest gaps: no asymmetric binary rerank, no fidelity measurement
  against exact *full* MaxSim, and no MUVERA test.
- Qdrant's evaluations are small (≤ 21k pages, all vectors in RAM). Our limits are
  residency, page faults and 1.6 MB per page of rerank data at 934,834 pages on
  spinning disks. Their numbers do not transfer to our scale without a test.
- The blocker for every quality decision is still the gold query set.

## 1. Sources

Keys used below:

| Key | Source |
|---|---|
| [C] | Qdrant blog: Cohere Embed 5 with Qdrant |
| [T] | Qdrant tutorial: PDF retrieval at scale |
| [M0]–[M3] | Qdrant course "Multi-vector search", modules 0–3 and their notebooks |
| [MV] | Qdrant article: MUVERA embeddings |
| [DEMO] | `qdrant/demo-colpali-optimized`, notebook "ColPali as a reranker II" |

URLs are in "Sources" at the end.

## 2. What the sources teach

| Technique | What the source says | Key |
|---|---|---|
| Single dense vector per page (Cohere Embed 5) | 2048 dims by default, Matryoshka truncation. Recommended: 512 dims, 1-bit pages, 8-bit query (asymmetric); 99.2 % of full quality on ViDoRe V3 at 64 B per page; rescore the top 20 from f32 vectors stored `cold` with `m=0`. About 610 MB of RAM at 10 M pages. Tested on Qdrant 1.19.2. | [C] [external] |
| ViDoRe V3 nDCG@10 | Embed 5 Pro 65.8, ColEmbed-3B-v2 67.5, ColQwen2.5 61.2. The training data is not published, so a train/test overlap is possible. | [C] [external] |
| Multistage prefetch → rerank | Prefetch 100–1,000 candidates; HNSW off (`m=0`) on the rerank vector; speed-up ≈ collection size ÷ candidates. | [T] [M1] [M3] |
| Row/column mean pooling | Needs a square patch grid (1024 → 32 vectors). Append the special tokens after the pooled rows. Pool documents only; keep queries at full resolution. | [T] [M3] |
| Hierarchical pooling | k-means over a page's tokens, one mean per cluster; works for any model. | [M3] |
| Pooling quality, measured by Qdrant | 21k pages, 1,000 queries, prefetch 200, top 20, against exact search on the *original* vectors: mean pooling nDCG@20 0.952 / recall@20 0.917; max pooling 0.759 / 0.656; binary-quantized pooled prefetch 0.913; more than 10× faster. | [DEMO] [external] |
| Quantization | Scalar int8 is the reliable default. Binary suits 768+ dims; 128 dims "presents unique challenges". Always rescore multivectors: MaxSim compounds quantization error. | [M3] |
| MUVERA (fixed-dimensional encoding) | One fixed-size vector per multivector, indexed by normal HNSW; FastEmbed ≥ 0.7.2, client side. Size = `r_reps × 2^k_sim × dim_proj` (example: 40,960 dims). NFCorpus: MUVERA alone about 70 % of full nDCG@10; MUVERA + MaxSim rerank 0.343 against 0.347, about 7× faster. Roughly doubles storage. | [M3] [MV] |
| Memory tiers (1.19) | `pinned` / `cached` / `cold` per named vector. | [C] |
| Evaluation | recall@k for the prefetch, nDCG for the final ranking, with `ranx`; 50–100 judged queries give a signal. | [M3] |
| Hybrid prefetch | Dense + BM25 candidates, fused, then MaxSim rerank. | [M3] |
| Similarity heat maps | Per-token MaxSim scores shown on the page image. | [M2] |

## 3. Overlap and gaps

| Technique | Our state | Verdict |
|---|---|---|
| Multistage prefetch + rerank, `m=0` on `original` | built (`QdrantClient.queryMultistage`, `ColPaliPipeline`) | ALIGNED |
| Pooled document vectors | built as 32-bucket *sequence* pooling, contiguous and strided (`sidecar/src/colpali_server/pooling.py`); special tokens go into the buckets | ALIGNED, adapted to Qwen3-VL |
| Hierarchical (k-means) pooling | absent | GAP |
| int8 `always_ram` + oversampling 2.0 with f32 rescore on the pooled prefetch | built (`docs/components/qdrant-segments-and-hnsw.md` §7.8) | ALIGNED |
| Binary `original`, 1-bit query, rerank without rescore | built; rescore pinned off (`COLPALI_RERANK_RESCORE=false`) | GAP against [C] and [M3] |
| Asymmetric binary (8-bit query on 1-bit pages) | absent; not in T4 of `docs/plans/turboquant-vnni-test-v1.md` | GAP |
| MUVERA single-vector prefetch | absent; no repo document mentions it | GAP |
| Memory tiers | built through the old `on_disk` / `always_ram` flags | ALIGNED |
| TurboQuant | planned (`docs/plans/turboquant-vnni-test-v1.md`) | ALIGNED |
| Evaluation against exact full MaxSim | absent; our ground truth is exact *pooled* search | GAP |
| Gold query set + `ranx` | harness exists, never run (`docs/eval/retrieval-eval.md`) | GAP |
| Hybrid lexical prefetch | planned (`docs/plans/lexical-bm25-hybrid-*.md`) | ALIGNED |
| Similarity heat maps | idea (`docs/discussions/2026-10-15-constella-and-retrieval-positioning.md` §4) | ALIGNED, not built |
| GPU / VNNI / Phi brute-force prefetch | planned (`docs/accelerators/prefetch-service-contract.md`) | OURS ONLY |
| IVF cluster map (D), cluster heatmap tiers (E), KNL placement (F) | planned (Claude Docs document "Vector-space map and Xeon Phi search strategies") | OURS ONLY |

## 4. Where we fall short

1. **No asymmetric binary rerank.** An 8-bit query against the 1-bit `original`
   (`query_encoding: scalar8bits`) reads nothing from disk. In [C], 1-bit pages
   with an 8-bit query keep 99.2 % against 97.1 % for 1-bit/1-bit (at 512 dims).
   Our rerank without rescore agrees with the rescored top-1 for only 0.54 of the
   queries [measured, step 0 of the upgrade log], so the possible gain is large.
   Cost: the 1.19.2 multivector kernel for this path is SSE only
   (`docs/components/qdrant-internals.md` §7.3), so the rerank uses more CPU.
2. **No fidelity measurement against exact full MaxSim.** Our recall@50 0.99
   compares pooled HNSW with exact *pooled* search. The loss from pooling itself is
   unknown. [DEMO] measures against exact search on the original vectors.
3. **No MUVERA test.** A MUVERA vector could replace the two 32-row MaxSim walks
   (`pooled_rows`, `pooled_cols`) with one single-vector HNSW walk inside Qdrant,
   with no extra service.
4. **Pooling is not compared with alternatives.** Hierarchical pooling at k = 32
   is untested, and so is the placement of special tokens outside the buckets.
5. **The rerank breaks the rescore rule of [M3].** The reason is valid: a rescore
   reads 100 candidates × 1.6 MB from the mirrors, p50 2.34 s against 0.32 s
   without it [measured]. But the quality cost (0.54 agreement) is large.
6. **No gold query set.** Every quality decision waits for it.

## 5. Where Qdrant's guidance does not fit us

1. **Scale.** Their tests use 4 to 21k pages with every vector in RAM. Our limits
   at 934,834 pages are memory residency and page faults on spinning disks.
2. **Grid pooling needs a square grid.** Qwen3-VL uses dynamic resolution; there
   is no fixed grid. Our sequence buckets are the substitute.
3. **Rescore from disk.** [C] assumes about 8 KB per page. Our `original` is about
   1.6 MB per page (up to 1,280 tokens × 320 dims × 4 B).
4. **Binary needs more dimensions.** The guidance assumes ≥ 768 dims, or 2048 with
   Matryoshka. Tomoro tokens have 320 dims. Whether tomoro is Matryoshka-trained
   is not known.
5. **"HNSW cannot work with MaxSim" ([M1], [M3]) is too strong.** [T] itself puts
   HNSW on pooled multivectors, and we measure recall@50 0.99 that way.
6. **MUVERA at our size.** At 40,960 dims, f32 is about 153 GB for 934,834 pages,
   more than our 77 GB of f32 pooled vectors. The HNSW build time at that size is
   unknown.
7. **Embed 5 is a cloud API.** The pages leave the LAN, and one vector per page
   cannot show where on the page the match is.

## 6. Duplication per planned item [estimate]

| Planned item | Duplicated | Reason |
|---|---|---|
| (a) Prefetch service (GPU / VNNI / Phi brute force) | 30–50 %, depends on a MUVERA test | Qdrant has no GPU brute-force scan. If MUVERA or the C240's own throughput is enough at 934k pages, the service is not needed at this size. |
| (b) IVF map (Strategy D) | about 70 % | HNSW already scores about 2,300–4,600 pages per query (ef 128–256 over 18 segments), 0.25–0.5 %, which is less than D's 3 %. D is useful only inside (a), at the 42 M-page scale. |
| (c) Cluster heatmap tiers (Strategy E) | 20–30 % | Qdrant tiers whole named vectors, not clusters. ZFS ARC already caches frequently used blocks, but per file block, not per cluster. |
| (d) KNL placement (Strategy F) | 30–40 % | Qdrant has distributed sharding (general knowledge, not in these sources). MCDRAM placement by heat is ours. |
| (e) TurboQuant test | none | It tests Qdrant's own feature. Only the asymmetric binary case is missing from T4. |
| (f) Earlier vector-design ideas | about 60 % | Hierarchical pooling, TurboQuant `bits4` (covers "4-bit PQ"), binary stage 1 and the query pad cut are documented or shipped. [M3] advises against query pooling, which argues against our k-means of query tokens. PCA is ours; MUVERA and [C] use random projection or Matryoshka instead. |

Measured context for (a): with the pooled query only, the C240 gives 32.4 q/s at
8 clients (oversampling 2.0) and 50–54 q/s at oversampling 1.0 [measured]. The
full service query on the C240 is not yet measured.

## 7. Starting points for new work and architectures [idea]

Each item below is a direction to discuss, not a decision.

1. **Fix the rerank before the prefetch.** The largest measured quality loss is in
   the rerank (0.54 top-1 agreement), not in the prefetch (recall@50 0.99). Two
   routes that read nothing from the mirrors:
   - asymmetric binary on `original` (8-bit query);
   - a fast tier for the f32 `original` rows of the *hot* pages, so that a rescore
     reads them from NVMe or RAM. This applies Strategy E's heatmap to the rerank
     data instead of the prefetch data: the heat unit is the page, not the
     cluster.
2. **A two-level ground truth.** Keep exact pooled search for prefetch recall, and
   add exact full MaxSim on the original vectors for a page subset (for example
   50,000 pages), so that the pooling loss and the rerank loss are separate
   numbers. The GPU can compute the exact full MaxSim offline.
3. **MUVERA as a third prefetch candidate,** next to pooled HNSW and the external
   brute-force service. Size it below 40,960 dims, and quantize it (int8 or
   binary), so that it fits the RAM budget. Measure recall against the same two
   ground truths.
4. **Pooling variants as data, not code.** Hierarchical k = 32 and "special tokens
   apart" are new named vectors on the test collection. The pipeline does not
   change; only the prefetch `using` changes.
5. **Reposition Strategies D, E and F.**
   - D only for the 42 M-page scale, or inside the brute-force service.
   - E first for the rerank data (item 1), then for prefetch clusters.
   - F only after a measurement shows that one C240 cannot serve the target load.
6. **A single-vector page model as stage 0, LAN only.** The Embed 5 recipe
   (Matryoshka, 1-bit pages, 8-bit query, 64 B per page) is attractive at scale,
   but Embed 5 is a cloud API. Look for an open, local model with the same
   properties; until one is found, this stays an idea.
7. **The gold set first.** Items 1–6 all need it to decide anything.

## Open items

- Does a change of `query_encoding` on `original` need a segment rebuild, and does
  the per-vector `PATCH` accept it on a multivector field?
- MUVERA quality on tomoro and DTIC; good FDE parameters; HNSW build time; whether
  FastEmbed's `Muvera` accepts a model that FastEmbed does not ship.
- Do tomoro queries contain pad tokens?
- Tomoro-4b on ViDoRe V3 (not in these sources).
- Embed 5 context length, image limits, price, and whether open weights exist.
- What Qdrant 1.20 adds ([C] links to it; not read).
- The course's "near-identical accuracy" and "94 % at 4×" claims are examples, not
  measurements.

## Sources

- [C] https://qdrant.tech/blog/cohere-embed-5-qdrant/
- [T] https://qdrant.tech/documentation/tutorials-search-engineering/pdf-retrieval-at-scale/
- [M0]–[M3] https://qdrant.tech/course/multi-vector-search/ — module-0 (qdrant-setup,
  installing-dependencies), module-1 (late-interaction-basics, maxsim-distance,
  use-cases-multi-vector, problems-multi-vector, multi-vector-in-qdrant), module-2
  (how-colpali-works, colpali-family, visual-interpretability), module-3
  (multi-stage-retrieval, quantization-techniques, pooling-techniques, muvera,
  evaluating-pipelines, final-project), certification; the 11 lesson notebooks in
  `qdrant/examples`
- [MV] https://qdrant.tech/articles/muvera-embeddings/
- [DEMO] https://github.com/qdrant/demo-colpali-optimized ("ColPali as a reranker II")
- [W] Weller, Boratko, Naim, Lee (Google DeepMind, Johns Hopkins University), "On the
  Theoretical Limitations of Embedding-Based Retrieval", arXiv:2508.21038 (v2,
  2026-03-12), ICLR 2026. https://arxiv.org/abs/2508.21038 — the embedding
  dimension limits how many top-k result sets a single vector can return. On the
  full LIMIT dataset: best single-vector model about 10 % recall@100,
  GTE-ModernColBERT (multivector) 54.8 %, BM25 93.6 % (Table 5). [external]
- Measured values in this repo: `docs/plans/qdrant-upgrade-1.19-v1.md` (log, steps
  0–6), `docs/components/qdrant-segments-and-hnsw.md`, `docs/components/qdrant-internals.md`
