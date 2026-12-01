# Constella and retrieval positioning

Discussion record. Started 2026-10-15, continued 2026-10-19.

Scope: the Qdrant Constella research preview, how our retrieval design compares
with Qdrant and with single-vector embedding models, and the gaps for audio, video
and RF content. The RF dataset survey and the IQ-from-audio discussion that came
after are a separate conversation and are not in this record.

**Legend.** Statements marked **[measured]** are facts from this repo or the live
deployment. Statements marked **[idea]** are proposals that are not built.
Statements marked **[external]** come from a third-party source and were not
tested here.

## Summary

- Constella is a text-only, single-vector dense encoder family. Its main idea is an
  asymmetric encoder: a large model encodes the documents once, and small models
  encode queries into the same vector space. It does not address our visual
  multivector side.
- Our cheap search and Constella save cost at different points. Constella makes
  the query encoder cheap. We make the vector comparison cheap (pooled prefetch,
  then rerank on the full multivectors). The two methods do not exclude each other.
- Qdrant supplies all the building blocks of our cheap search and publishes a
  similar recipe for ColPali. Our own work is the sequence pooling for ColQwen3 and
  the tuning at 934,834 pages.
- We cannot beat Qdrant at its own job. We can be better where a general database
  does not care: one corpus, one hardware fleet, one type of user. The
  prerequisite for every claim is an evaluation on our own corpus.
- A single-vector model also tells you *where* (chunk and page). The real
  difference is precision inside the page, and that needs match highlighting,
  which is not built.
- Audio and video are mostly a pipeline gap, not a design gap. Non-speech audio and
  motion in video are real gaps. Open audio-text models (CLAP) exist. RF models
  exist as research but have no shared text space.

## 1. Does Constella overlap with our approach?

Source: the Qdrant blog post (see [Sources](#sources)). **[external]**

### What Constella is

- **Stella** (400M parameters) encodes the documents once, as 1024-dim dense
  vectors with cosine distance.
- **Zero** is a learned bag of tokens: it looks up each token vector, pools them,
  and normalizes the result. It has no transformer and ignores word order.
- **Nano** is a 12-layer transformer with about 34.5M parameters. It combines
  layers 4, 8 and 12 and projects into Stella's 1024-dim space. It was trained on
  about 200M examples to match frozen Stella query embeddings.
- Zero and Nano reproduce Stella's query embeddings, so the query encoder can
  change per request with no re-embed of the documents.
- Integration: a standard Qdrant collection (`size=1024`, `Distance.COSINE`),
  `query_points`, local encoding through FastEmbed 0.9.0. The post recommends Zero
  plus BM25, fused in Qdrant.
- Status: research preview, in internal review before a full release. The post
  gives no license.

| Model | BEIR-15 nDCG@10 (average) | Warm p50 latency, 20-word query (Apple M5 Pro CPU) |
|---|---|---|
| Zero | 0.4572 | 0.081 ms |
| Nano | 0.5081 | 3.131 ms |
| Full Stella | 0.5614 | 38.952 ms |

Caveats from the post:
- Nano keeps about 91% of Stella's average score.
- Zero beats Nano on FEVER, HotpotQA and Climate-FEVER.
- Stella saw FiQA, ArguAna, FEVER and Climate-FEVER in training, so read the
  scores as comparisons inside the family.
- The latency figures are encoding time only, with synthetic queries on one
  hardware setup.

### Overlap with our design

| Their idea | Our equivalent | Overlap |
|---|---|---|
| Large document encoder, small query encoder in the same space | None. ColQwen3-4B encodes both pages and queries (`/embed_query` on the sidecar) | **Real, as an idea.** This is the most interesting point. |
| Zero + BM25, fused in Qdrant | Lexical hybrid plan (BM25 + dense), designed, not built **[idea]** | **Real.** The same pattern. It supports the plan. |
| Zero pools token vectors | `pooled_rows` / `pooled_cols` pool the document multivectors | **Only the word "pooling."** They pool to make a cheap query encoder. We pool to make a cheap prefetch stage for the documents. |
| Dense 1024-dim text vectors | Text side uses bge-small (384-dim) | **A possible swap.** It needs a full re-embed of 2,012,201 chunks **[measured]**. Their speed gain is on the query side only. |

### Where it could matter for us

A distilled query encoder for the visual side **[idea]**. Each visual search now
sends the query through a 4B VLM on the GPU. A small text-only model that outputs
ColQwen3's 320-dim query token vectors could remove the sidecar from the search
path. That also removes the "sidecar down → text-only fallback" case.

- Constella does not do this. It distils one pooled vector. We need per-token
  multivectors that work with MAX_SIM, so this is a research project.
- The repo has no measured `/embed_query` latency. Measure it first. If query
  encoding is small next to the 73 ms GPU prefetch **[measured]**, the gain is
  small.

### Recommendation

- Treat Constella as support for the BM25 hybrid plan.
- Keep "distilled ColQwen3 query encoder" as an idea for later.
- Do not move the text side to Stella for this.

## 2. Claim: "our approach is better because our vectors are better; the ideas are the same"

The user's claim was that the two ideas are the same, with different levels of
effort to embed tokens. **Correction: partly right, but the two designs save cost
at different points.**

- **Constella makes the query encoder cheap.** Search is one dense vector against
  dense vectors, a normal comparison.
- **We make the search cheap.** The same 4B model encodes pages and queries, so
  query encoding stays expensive. Our saving is in the comparison: pooled vectors
  find candidates, then the `original` multivectors rerank them.

The common idea is "spend much effort once on the documents and little effort per
query." We apply it to the search stage. They apply it to the query encoder. In
principle we can add their method on top of ours.

On "better vectors": ours are **richer**, not proven **better**.
- They are multivectors from page images, so they keep layout, figures and scanned
  pages that text vectors lose.
- We have no head-to-head test on the same data. The two systems target different
  tasks (visual pages against BEIR text).
- Ours cost much more: about 62 GB RAM for the binary originals **[measured]**,
  plus a GPU for each query.

## 3. Does Qdrant offer the same cheap search?

**Yes, mostly.** Our cheap search uses standard Qdrant features, and Qdrant
publishes a similar recipe for ColPali.

What Qdrant supplies (we use all of these):
- Multivector storage with the MAX_SIM comparator.
- Multistage `query`: prefetch on cheap vectors, then rerank on full vectors.
- Binary quantization in RAM, full vectors `on_disk`.
- Oversampling and rescoring on quantized vectors.

What we add:
- **The pooled vectors.** Qdrant does not pool multivectors. The sidecar makes
  `pooled_rows` and `pooled_cols` and sends them as separate named vectors.
  Qdrant's tutorial pools image rows and columns. That does not work for ColQwen3:
  Qwen3-VL uses dynamic resolution and has no square patch grid. So we pool into
  32 buckets over the token sequence **[measured]**.
- **Tuning at our scale** **[measured]**: the int8 `always_ram` copy of the pooled
  vectors, `hnsw_ef` 128, oversampling 2.0 with f32 rescoring, and small batches
  for multivector upserts.
- **The GPU prefetch experiment**: 73 ms/query on the A4500 **[measured]**. Qdrant
  does not offer this.

In short: the method comes from Qdrant. Our work is to apply it to a different
model and to make it run at 934,834 pages **[measured]**.

## 4. Where can we be better than Qdrant?

**Reframe.** Qdrant is a general database, and we are a user of it. We cannot beat
it at its own job. We can be better where a general database does not care: one
corpus, one hardware fleet, one type of user.

| # | Idea | Why Qdrant does not do it | What we have now |
|---|---|---|---|
| 1 | **Evaluation on our own corpus.** A DTIC gold query set, with recall and nDCG. | They publish only public benchmarks (BEIR). | The harness exists but has never run. **Prerequisite: without numbers, we cannot show we are better at anything.** |
| 2 | **Show where on the page the match is.** MAX_SIM tells which page tokens matched each query token. Each token is about 32 px. Return a box or a heat map on the page image. **[idea]** | Qdrant returns a score only. | The page PNGs and the multivectors are stored. |
| 3 | **DTIC metadata extraction.** Read the SF 298 report documentation page: AD number, date, authors, distribution statement, contract number. Store them as payload filters and facets. **[idea]** | Specific to our domain. | Nothing yet. The visual index can read typewritten forms. |
| 4 | **Routing by scan quality.** Trust the visual side more on bad-OCR typewritten scans. Re-OCR the worst pages. **[idea]** | Qdrant has no idea of page quality. | `TextLayerProbe` and `text_trust` exist. |
| 5 | **Corpus-aware query expansion.** Expand military acronyms and old terms with a glossary built from the corpus. Combine with BM25. **[idea]** | They supply BM25, not domain knowledge. | The lexical hybrid plan exists. Nothing is built. |
| 6 | **Links between documents.** Reference lists cite AD numbers. Report series have superseded versions and reprints. Use the links to boost or group results. **[idea]** | Qdrant has no graph features. | The duplicate audit exists. |
| 7 | **Index fitted to our hardware.** GPU prefetch, VNNI int8 brute-force search on the C240, the 64 GB CMP cards. | They design for generic cloud hardware. | Benchmarks done. The prefetch service waits on the user's go. |
| 8 | **Distilled ColQwen3 query encoder** (Constella idea with multivectors). **[idea]** | Constella makes single dense vectors only. | Nothing. Measure `/embed_query` latency first. |
| 9 | **Calibrated confidence.** Make "high" mean, for example, ">90% relevant" on our eval set. **[idea]** | Raw scores are not calibrated. | `ConfidenceCalculator` exists. Its thresholds are guesses. |

**Recommended order:**
1. Do #1 first. Every other claim needs it.
2. Then #2 and #3. They give differences a user can see, and they use what we
   already have.
3. Treat #7 and #8 as engineering projects for when time permits.

## 5. How do we compare embedding models such as EmbeddingGemma with our approach?

Use the existing retrieval-eval harness
([../eval/retrieval-eval.md](../eval/retrieval-eval.md)). Compare models that do
the same job.

**Step 1: choose the right opponent.** EmbeddingGemma-2 (checked 2026-10-07) makes
one 768-dim vector per chunk. It competes with **bge-small on the text side**, not
with ColQwen3.

| Test | KBs | Search mode |
|---|---|---|
| Text model against text model | `eval_bge` vs `eval_gemma` | `text_only` |
| Text against visual | `eval_gemma` vs the visual side | `text_only` vs `colpali_only` |
| Does it improve the full system? | fusion with bge vs fusion with Gemma | `fusion` |

The third test is the one that matters. A better text model can add nothing if
ColQwen3 already finds those pages.

**Step 2: score at the page level.** Gold targets are `(filename, page)`, so text
chunks and visual pages score on the same basis, and chunk boundaries do not
affect the result. Metrics: hit@1, hit@5, MRR.

**Step 3: measure cost and accuracy together.** For each model, record query
latency, ingest pages/s, RAM per million vectors, and the need for a GPU. A small
accuracy loss can still win at 10× lower cost.

**Step 4: examine the losses one query at a time** with
`INGEST_SEARCH_DEBUG_CANDIDATES=true`. Expected: scanned pages, tables and figures
favour ColQwen3. Long dense text favours Gemma (8,192-token context against bge's
512).

**Blockers:**
- The gold set (`eval/queries.json`) does not exist. Only the user can write it:
  20–40 DTIC queries, each with a known answer page.
- EmbeddingGemma-2: llama.cpp bf16 support is not verified (f16 gives NaN).
  `Embedder` needs query and document prefixes.
- The EmbeddingGemma-2 findings doc (`docs/plans/embeddinggemma-2-candidate.md`)
  is on branch `phi/knc-bringup` only. It is not on this branch.

## 6. Tagline claim: "Gemma tells you which files contain information about dogs, but not where"

**Correction: not accurate as written.** We embed chunks, not whole files. Each
chunk has `page_start` and `page_end`, so Gemma also tells you the page. The real
difference is the precision of "where":

- **One vector per chunk (Gemma, bge):** the chunk matches as a whole. You get the
  passage and the page, not the part of the passage that matched.
- **Multivectors (ColQwen3):** each query token matches specific page tokens, about
  32 px each. In principle we can point to the figure, table cell or line on the
  page. This is idea #2 in section 4 **[idea]**.

Candidate taglines:

> "A single-vector model tells you which passage mentions dogs. We show you the dog
> on the page."

> "Other models find the paragraph. We find the spot."

**Warning:** these claims hold only after match highlighting is built. Today our
search returns pages, as the text side does.

## 7. General question: why not use a normal model that gives one 768-dim vector?

A normal embedding model has two limits. Our approach removes both, at a cost.

1. **It needs text, and many pages have no good text.** A text model sees only the
   extraction output. Old typewritten DTIC scans give bad OCR. Figures, charts,
   tables and layout disappear. ColQwen3 reads the page image, so it finds a diagram
   or a scanned table with no usable text layer.
2. **One vector must summarize the whole input.** A 768-dim vector is an average of
   the chunk. A short mention of dogs in a page about cats can disappear in the
   average. ColQwen3 keeps up to 1,280 vectors per page **[measured]**. Each query
   term finds its best match anywhere on the page (MAX_SIM). Small details survive:
   a part number, a rare term, one table cell.
   Weller et al. (ICLR 2026) prove a related limit: the dimension of one vector
   limits how many top-k result sets it can return. On their LIMIT test, the best
   single-vector model reaches about 10 % recall@100, a multivector model 54.8 %
   and BM25 93.6 % **[external]**.

**The cost:**
- **Storage:** up to 1,280 × 320 numbers per page against 768, about 500× more.
- **Hardware:** search needs a GPU to encode each query. The full multivectors
  need special indexing (pooling, quantization, rerank) to stay fast.

**When a normal model is enough:** clean, born-digital text where the answer is in
the prose. That is why we keep both models and fuse the results. The text side
handles clean prose cheaply. The visual side handles what text extraction loses.

One-line answer:

> "A normal embedding model reads extracted text and squeezes it into one vector.
> We read the page itself and keep the detail."

## 8. Claim: "we fall down on multimodal content such as video or audio"

**Correct.** Today the system handles documents only:
- PDFs go through both pipelines.
- Other text formats that Tika reads go through the text side only.
- Audio and video have no pipeline.

Most of this is a **pipeline gap, not a design gap**. Both media map onto the two
existing sides **[idea]**:

| Media | Text side | Visual side | The "page" becomes |
|---|---|---|---|
| Audio (speech) | Transcribe with a speech-to-text model, then chunk and embed as now | None | A time range |
| Video | Transcript of the audio track | Sample key frames, embed with ColQwen3 as page images | A timestamp |
| Image files (PNG, JPG) | OCR, if needed | Send directly to ColQwen3 | The image |

Fusion still works: it joins on `(docId, page range)`, and a time range can fill
the same role.

**Real gaps, not only missing pipelines:**
- **Non-speech audio** (music, engine noise, sonar). A transcript does not capture
  it. It needs an audio embedding model.
- **Motion in video.** Single frames lose actions and events between frames.

Single-vector multimodal models that embed audio or video directly do better
here. A general model is wider; ours is deeper on documents.

The image-file row is probably the cheapest win. It needs little more than a
rasterizer path that accepts images as well as PDFs.

## 9. Are there RF or audio specialized embedding models?

Yes. Audio has mature open models. RF models are mostly research papers. **[external]**

### Audio

| Model | What it does | Search by text? | Notes |
|---|---|---|---|
| **LAION CLAP** (HTSAT fused, larger_clap_general) | Audio and text in a shared space | Yes | Apache-2.0 (official card not checked) |
| **Microsoft CLAP** (`msclap`) | Same idea, 2022 and 2023 versions | Yes | Weights on Hugging Face and Zenodo |
| **AllMusicCaps** (MTG-UPF, 2026) | Music CLAP, 512-dim | Yes | CC BY-NC-SA (non-commercial) |
| BEATs, AST, PANNs, YAMNet | Sound classification embeddings (AudioSet) | No, search by example only | Good for "find sounds like this one" |
| wav2vec 2.0, HuBERT, WavLM | Speech representations | No | Speech needs transcription instead |

CLAP matches our design: a text query finds audio. It makes **one vector per
clip**, as Gemma does, so long recordings need chunks in time.

### RF

Papers found: IQFM, Radio-FM, LWM-Spectro, SpectrumFM, and a multimodal wireless
foundation model. They train encoders on raw IQ samples or spectrograms. Open
weights were not confirmed for any of them (one search only; repositories not
checked).

**The RF gap:** these models train for modulation classification, RF
fingerprinting and beam prediction. They have **no shared text space**, so they
cannot answer a text query such as "find frequency-hopping bursts near 2.4 GHz".
They support:
- **Search by example:** find signals similar to this capture.
- **Search by label:** filter on predicted modulation, emitter and frequency.

An open, usable "CLAP for RF" (RF + text contrastive) does not seem to exist. This
can be an area to excel, if labelled RF captures are available for training
**[idea]**.

**Warning:** ColQwen3 on spectrogram images runs, but it has no RF knowledge. It
matches visual shapes, not signal meaning.

## Open items

- Write the DTIC gold query set (`eval/queries.json`). Owner: the user. Blocks
  every comparison in sections 4 and 5.
- Measure `/embed_query` latency on the sidecar before any work on a distilled
  query encoder.
- Lexical hybrid: waits on the user's go
  ([../plans/lexical-bm25-hybrid-classic-v1.md](../plans/lexical-bm25-hybrid-classic-v1.md),
  [../plans/lexical-bm25-hybrid-neu-v1.md](../plans/lexical-bm25-hybrid-neu-v1.md)).
- GPU prefetch service: waits on the user's go
  ([../accelerators/README.md](../accelerators/README.md),
  [../accelerators/prefetch-service-contract.md](../accelerators/prefetch-service-contract.md)).
- EmbeddingGemma-2: verify llama.cpp bf16, add `Embedder` prefixes (findings doc on
  branch `phi/knc-bringup`).
- RF: continued in a separate discussion (dataset survey, data generation).

## Sources

- [Constella research preview (Qdrant blog)](https://qdrant.tech/blog/constella-research-preview/)
- [On the Theoretical Limitations of Embedding-Based Retrieval (Weller, Boratko, Naim, Lee; arXiv 2508.21038 v2, 2026-03-12; ICLR 2026)](https://arxiv.org/abs/2508.21038)
- [IQFM (arXiv 2506.06718)](https://arxiv.org/pdf/2506.06718)
- [Radio-FM (arXiv 2608.05793)](https://arxiv.org/pdf/2608.05793)
- [LWM-Spectro (arXiv 2601.08780)](https://web3.arxiv.org/abs/2601.08780)
- [Multimodal Wireless Foundation Models (arXiv 2511.15162)](https://arxiv.org/pdf/2511.15162)
- [msclap on PyPI](https://pypi.org/project/msclap)
- [AllMusicCaps (amclap)](https://pypi.org/project/amclap/)
- [AllMusicCaps sigmoid on Hugging Face](https://huggingface.co/mtg-upf/allmusiccaps_sigmoid)
- [LAION CLAP HTSAT fused (directory page)](https://thegtmdirectory.com/models/laion-clap-htsat-fused)
