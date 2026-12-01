# Test plan additions: asymmetric binary, full-MaxSim truth, MUVERA

Discussion record. 2026-10-27.

Related plan: [`docs/plans/turboquant-vnni-test-v1.md`](../plans/turboquant-vnni-test-v1.md)
(T2 test collection, T3 pooled matrix, T4 `original` matrix). Related record:
[`2026-10-26-qdrant-multivector-guidance-overlap.md`](2026-10-26-qdrant-multivector-guidance-overlap.md)
§4 items 1–3, which found these three gaps.

Scope: what each addition is, why we want it, how it fits the plan, and what is
still open. Nothing here changes the plan yet; the user reviews first.

**Legend.** **[measured]** = a fact from this repo or the live deployment.
**[external]** = from a third-party source, not tested here. **[idea]** = a
proposal, not built. **[estimate]** = a judgement or a calculation, not a
measurement.

## Summary

| Addition | Question it answers | Where in the plan | Discussion state |
|---|---|---|---|
| A1. Asymmetric binary on `original` | Can an 8-bit query on the 1-bit pages fix the rerank (top-1 agreement 0.54) with no disk reads? | new rows in T4 | explained |
| A2. Exact full-MaxSim ground truth | How much do pooling and the 1-bit rerank lose against the model's own answer? | a third truth in T2 step 5 | explained; needs a deeper discussion |
| A3. MUVERA prefetch | Can one single-vector HNSW walk replace the two pooled multivector walks? | new rows next to T3 | next to discuss |

## A1. Asymmetric binary on `original`

**Now.** `original` stores each page token as 1 bit per dimension (the sign of
each of the 320 values), encoded with (B1) in
[`qdrant-internals.md`](../components/qdrant-internals.md) §7.3. The query token
is also cut to 1 bit, and the score is (B3): XOR + popcount, `s = D − 2h`. Both
sides lose detail. The rerank's top-1 agrees with the f32 rescore for only 0.54
of the queries, and top-5 overlap is 0.696 [measured, upgrade step 0].

**The change.** The same binary quantization, with the query at 8 bits
(`query_encoding: scalar8bits`). The stored pages do not change, so the RAM does
not change. The score is (B4), for each (query token, page token) pair:

1. Each of the query token's 320 values is quantized to 8 bits (0–255). Bit plane
   `p` is bit `p` of all 320 values: 8 bit strings of 320 bits.
2. Each plane is XORed with the page token's 320 sign bits and popcounted. That
   counts where the plane disagrees with the page's signs.
3. The 8 counts are weighted by 2^p, summed and divided by 255. This gives a
   graded disagreement `h` from 0 to 320.
4. `s = D − 2h`, as in (B3). MaxSim then runs on `s` as before.

A large query value that disagrees with a page sign costs a lot; a value near
zero costs almost nothing. With a 1-bit query both cost the same. That is the
precision gain. Qdrant's Cohere Embed 5 post reports 99.2 % against 97.1 % for an
8-bit against a 1-bit query on 1-bit pages, at 512 dims [external].

**Why it matters for us.** The only fix for the 0.54 today is a rescore from the
f32 copy on the mirrors: p50 2.34 s against 0.32 s [measured]. Asymmetric binary
reads nothing from disk.

**Cost.** About 8 popcounts per token pair instead of 1. The multivector binary
path in Qdrant 1.19.2 has an SSE kernel only, no AVX2 or AVX-512
(`qdrant-internals.md` §7.3 table), so the rerank uses more CPU.

**Proposed T4 rows** [idea]:

| ID | `original` quantization | Fits production RAM? |
|---|---|---|
| O5 | binary 1-bit pages, `scalar8bits` query, `rescore: false` | yes, same codes as O0 |
| O6 | binary 1-bit pages, `scalar4bits` query, `rescore: false` | yes, same codes as O0 |

Measure as for the other T4 rows: top-1 agreement and top-5 overlap against the
f32 rank of the fixed candidate set, rerank p50 and p90 at 1 and 8 clients, CPU
time per query.

**Open.**
- Does a change of `query_encoding` need a segment rebuild, and does the
  per-vector `PATCH` accept it on a multivector field?
- If the query encoding is a search-time parameter in 1.19.2, O5 and O6 need no
  rebuild at all. Check this in the source before T4.

## A2. Exact full-MaxSim ground truth

**What the plan has now** (`turboquant-vnni-test-v1.md`, "Two ground truths"):
- **Pooled truth:** exact f32 MaxSim top-100 over the 50,000 pages for each pooled
  vector. It measures the HNSW and quantization error of the prefetch against
  exact *pooled* search.
- **Rerank truth:** the f32 rank of a fixed set of 200 prefetch candidates. It
  measures the rerank's error *inside* that set.

**What neither can see.** The loss from pooling itself. A page that matches the
query through one token can rank low after 1,280 tokens are averaged into 32 rows.
If the prefetch drops that page, the rerank never sees it, and both truths still
look good.

**The addition: a third truth.** MaxSim of the full f32 query tokens against all
f32 `original` tokens of each of the 50,000 pages, with no pooling and no
quantization. That is the model's own answer. It gives two new numbers:
- **prefetch recall against the full truth** = pooling loss + HNSW loss;
- **final top-k against the full truth** = the whole pipeline, including the
  1-bit rerank.

Then we know which stage is the weak link. Qdrant's demo measured exactly this on
21k pages: mean pooling nDCG@20 0.952 against exact search on the original vectors
[external].

**Cost, and why the plan's objection does not hold** [estimate]. The plan says an
exact scan "reads about 80 GB per query". That is true per query, but one pass can
score all 50 queries:
- read: up to 80 GB of f32 `original` once (up to 1,280 tokens × 320 × 4 B per
  page). From the spinning mirrors this takes minutes; from RAM, under a minute;
- compute: up to about 410 GMAC per query, about 20 TMAC for 50 queries. At the
  measured 3.03 T fp32 FMA/s of the C240, that is under a minute.

So the third truth is an offline job of minutes, run once per test collection.
It runs outside Qdrant, with our own scan.

**Limit.** This is the *model's* truth, not human relevance. It shows what our
shortcuts lose against the model. Whether the model's answer is right still needs
the gold query set.

**Open — to discuss in detail next.**
- Export: how to get the f32 `original` tokens out of Qdrant for 50,000 pages
  (gRPC scroll to `.npy`; REST JSON is too large).
- The scan: a CPU f32 kernel (AVX-512 FMA), streaming page blocks, all 50 queries
  per block; or a GPU when one is available.
- Variable token counts per page (up to 1,280); padding or an offset table.
- Metrics: recall@k of the prefetch and nDCG@k of the final list against the
  truth ranks; how to treat ties.
- Where it runs and where the truth files are stored, so that every later test
  reuses them.

## A3. MUVERA prefetch

**What it is** [external, MUVERA article and course module 3]. MUVERA turns a
multivector into one fixed-size vector (a "fixed-dimensional encoding", FDE), so
that normal single-vector HNSW can index it:
1. Draw `k_sim` random hyperplanes. Their sign pattern splits the token space
   into `2^k_sim` buckets.
2. For a page: put each token in its bucket and average the tokens of each bucket
   (an empty bucket takes its nearest token). For a query: sum the query tokens
   of each bucket.
3. Project each bucket's vector to `dim_proj` dims with a random matrix.
4. Repeat steps 1–3 `r_reps` times with new random draws, and concatenate.
   Size = `r_reps × 2^k_sim × dim_proj`.

The dot product of a query FDE and a page FDE approximates MaxSim. Then: HNSW on
the FDEs gives candidates, and the full MaxSim rerank orders them.

**Why we might want it.** Our prefetch runs two multivector HNSW walks
(`pooled_rows`, `pooled_cols`), each scoring 20 query rows × 32 page rows per
candidate. An FDE walk scores one dot product per candidate, inside Qdrant, with
no extra service. It is the main alternative to the brute-force prefetch service
(see the overlap record, §6 item a).

**Evidence** [external]. On NFCorpus (text ColBERT): FDE alone about 70 % of the
full nDCG@10; FDE + MaxSim rerank 0.343 against 0.347, about 7× faster. Nobody
has tested it on a visual model or at our scale.

**Size for 934,834 pages** [estimate]:

| FDE dims | f32 | int8 | binary |
|---|---|---|---|
| 10,240 | 38 GB | 9.6 GB | 1.2 GB |
| 40,960 (the course example) | 153 GB | 38 GB | 4.8 GB |

For comparison: the int8 pooled copies are about 19 GB in RAM [measured]. So an
int8 or binary FDE of moderate size fits; an f32 FDE at 40,960 does not.

**Proposed test** [idea], on the 50,000-page collection:
1. Compute the FDEs from the f32 `original` tokens (the same export as A2).
2. Add a named vector `muvera` (single vector, int8 `pinned`), at two or three
   sizes.
3. Measure prefetch recall@100 against the pooled truth and against the full
   truth (A2), latency at 1, 8 and 16 clients, RAM, and build time.
4. Compare with P0 (int8 pooled, production) in T3.

**Open.**
- Does FastEmbed's `Muvera` accept a model that FastEmbed does not ship? If not,
  the algorithm is short enough to implement in NumPy.
- Good values of `k_sim`, `dim_proj` and `r_reps` for 320-dim tomoro tokens.
- HNSW build time for the full corpus at the chosen size.
- Is a query FDE of a 20-token query stable enough, or does it need a larger
  `k_sim`?

## Order of the work

1. A1 first: the cheapest test, and it targets the largest measured loss (0.54).
2. A2 next: the export and the scan are also the input of A3.
3. A3 last: it needs the A2 export and both truths.

## Sources

- Qdrant internals in this repo: `docs/components/qdrant-internals.md` §7.3
  (equations B1–B4, kernel table)
- Measured values: `docs/plans/qdrant-upgrade-1.19-v1.md` (log, step 0),
  `~/bench-2026-10-11/` on vector-store (FMA and bandwidth)
- Qdrant blog, Cohere Embed 5: https://qdrant.tech/blog/cohere-embed-5-qdrant/
- Qdrant course, multi-vector search, module 3:
  https://qdrant.tech/course/multi-vector-search/
- MUVERA article: https://qdrant.tech/articles/muvera-embeddings/
- Qdrant demo: https://github.com/qdrant/demo-colpali-optimized
