# Proposal: compiled text layers for the ColPali sidecar

| | |
|---|---|
| Date | 2026-12-22 |
| Status | **For external review.** The code is in this branch. It is off by default and not deployed. |
| Branch | `colpali-compiled-text-layers`, from `main` at 85324cd |
| Result | **+21 % to +25 % pages per minute** for the complete sidecar on one A100 |
| Condition | New pages must agree with the pages that are already in the index |

## Problem

The GPU cards limit a bulk ingest. The model is `TomoroAI/tomoro-colqwen3-embed-4b` (a
Qwen3-VL model) in `bfloat16`, with batches of up to 12 pages and up to 1,280 image tokens
for each page.

A profile of one batch shows where the GPU time goes:

| GPU work | Share | Can it be faster? |
|---|---|---|
| Matrix multiplication | about 50 % | Not with the same model and precision |
| Attention | about 15 % | PyTorch already selects its FlashAttention kernel |
| Multiply, add, power, copy, type change | about 25 % to 30 % | **Yes: many small kernels that can be joined** |
| Other | the rest | Small |

The small kernels come from the normalization, the rotation of positions and the residual
steps. Each one reads and writes the full tensor in GPU memory. `torch.compile` joins them.

## Architecture

```mermaid
flowchart TB
  subgraph S["ColPali sidecar, one process"]
    EP["POST /embed_pages<br/>event loop thread"] --> H["TomoroColQwen3Handle<br/>_page_embeddings"]
    EQ["POST /embed_query<br/>thread pool"] --> HQ["TomoroColQwen3Handle<br/>embed_query"]
    H -->|"inside pages()"| D{"PageCompile<br/>each of the 36 text layers"}
    HQ -->|"outside pages()"| D
    D -->|"page thread, enabled"| C["Compiled forward<br/>joined kernels"]
    D -->|"query thread, or disabled"| E["Eager forward<br/>present code"]
    H --> V["Vision tower<br/>present code"]
    F["Compiler fault"] -.->|"disable, run the batch again"| E
    I["GET /info: compile"] -.-> D
  end
```

| Part | File | Function |
|---|---|---|
| `COLPALI_COMPILE` = `off` or `text` | `config.py` | The switch. The default is `off`: the present code, with the same vectors |
| `PageCompile` | `page_compile.py` (new) | Gives each text layer an eager and a compiled forward. A thread-local flag selects one |
| `_page_embeddings` | `tomoro.py` | The one path for page batches. Handles a compiler fault |
| `_warm_up` | `tomoro.py` | Compiles before `/healthz` reports ready |
| `compile` in `/info` | `schemas.py`, `main.py` | Shows the real state, also after a fault. The Java client ignores unknown fields |
| `gcc`, `libc6-dev` | `Dockerfile.cuda` | `torch.compile` builds a small helper at run time. Without a compiler it fails |

### Design decisions

1. **Only the text layers.** To compile the vision parts too gives more speed, but the
   vectors change more (see "Search results").
2. **Queries stay on the eager path.** Thus query vectors do not change at all. The flag is
   thread-local, because queries run in a thread pool next to a page batch.
3. **`dynamic=True`.** 23 of 30 random batches contain pages of different sizes. Without
   this option, each new size starts a compile of up to about 5 s, and PyTorch has a limit
   for the number of compiled versions.
4. **A compiler fault does not stop the ingest.** The sidecar writes an error to the log,
   goes back to eager code until its next start, and repeats the batch. An out-of-memory
   error is not a compiler fault. It goes to the client as before.
5. **The key/value cache is off with this setting.** The model does not generate text. The
   change alone gives 0.6 % and bit-identical vectors.

## Results

### Speed of the complete sidecar

One A100 80 GB with no other load. 360 random pages of the corpus, 12 pages for each
request, `f32b64` answers, 3 clients for each process, 40 s after a 12 s start.

| Processes on the card | `off`, pages/min | `text`, pages/min | Gain | GPU busy, `off` / `text` |
|---|---|---|---|---|
| 1 | 334 | 352 | 5 % | 68 % / 59 % |
| 2 | 422 | **528** | **25 %** | 98 % / 99 % |
| 3 | 422 | 510 | 21 % | 100 % / 100 % |

- One process cannot fill the card, because image work and GPU work share one thread.
- **A third process gives no more speed.** Two processes are sufficient on this card.
- The warm-up took 7.5 to 14.7 s.

Each case ran one time for 40 s. The gain of the model run alone was 17 % (27 batches,
an earlier form of the change). The gain with two and three processes is higher, and the
reason is not known. A longer run is necessary for a precise value.

### Search results

360 pages and 40 queries. The reference is the present code with batches of 12. The next
section explains the procedure and each column.

| Version | Mean shift | Mean change | Top 10 the same | Mixed index, top 10 the same |
|---|---|---|---|---|
| Present code, batch of 4 | 0.000 | 0.007 | 98.5 % | 99.3 % |
| Present code, batch of 1 | 0.000 | 0.010 | 98.2 % | 99.0 % |
| **This proposal** | +0.008 | 0.017 | **98.5 %** | **99.5 %** |
| Not proposed: vision parts compiled too | +0.008 | 0.038 | 96.0 % | 98.2 % |

- The batch size already changes the vectors a little today. This proposal keeps the search
  results within that range.
- The mean change of the scores is larger than with a batch of 1, and there is a small shift
  in favor of new pages. In the mixed index, new pages held 49.0 % of the top 10 places,
  the same as before.
- All 40 query vectors are bit-identical to the present code.
- On a set of 48 pages, the present code and the compiled code have the same distance to a
  full-precision run (mean token cosine 0.983 for both). The new vectors are different, but
  not less accurate.

### How "top 10 the same" is measured

This test answers one question: **does the change give the same pages as the present code?**
It does not measure if those pages are relevant.

```mermaid
flowchart LR
  P["360 page images"] --> A["Present code<br/>batches of 12"]
  P --> B["Version under test"]
  Q["40 queries<br/>present code"] --> SA["Score of each query<br/>with each page"]
  Q --> SB["Score of each query<br/>with each page"]
  A --> SA --> TA["10 best pages<br/>for each query"]
  B --> SB --> TB["10 best pages<br/>for each query"]
  TA --> C["Count the pages<br/>in both lists"]
  TB --> C
```

1. **Pages.** The source is the page images of the documents that were on the GPU host for
   an ingest trial. The test takes each 23rd file with a page number below 50, up to 4,000
   files. It then selects 360 at random (seed 9). They come from 293 documents, with at most 3
   pages from one document. All versions get the same pages in the
   same order, and thus the same batches.
2. **Queries.** 40 short English queries, written for this test before the results were
   known. They are at the end of this document. The present code embeds them one time, and
   all versions use the same query vectors.
3. **Embedding.** Each version embeds the 360 pages on the A100. The test removes padding
   tokens and stores the full vectors (`original`) as `float16`.
4. **Score.** The usual late interaction score (MaxSim). For each query token, take the
   highest dot product with the tokens of the page. Then add these values:
   `score = (query @ page.T).max(dim=1).values.sum()`.
   The test calculates it for all 40 x 360 pairs, without an approximate search.
5. **Comparison.** For each query, take the 10 pages with the highest scores from both
   versions. Count the pages that are in both lists. Their order in the list does not count.
   The result is the total for all queries, divided by 400.

| Column | Meaning |
|---|---|
| Mean shift | Mean of (new score - reference score) / spread. The spread is the standard deviation of the reference scores of one query over the 360 pages. A positive value means that new pages get higher scores |
| Mean change | The same, with absolute values |
| Top 10 the same | Step 5, when all pages come from the version under test |
| Mixed index | Step 5, when each second page comes from the version under test and the others from the reference. This is the state after a deploy into an existing index |

The percentages as counts, and the first result:

| Version | Same places, of 400 | Mixed index, of 400 | Same first page, of 40 queries |
|---|---|---|---|
| Present code, batch of 4 | 394 | 397 | 39 |
| Present code, batch of 1 | 393 | 396 | 39 |
| **This proposal** | **394** | **398** | **39** |
| Not proposed: vision parts compiled too | 384 | 393 | 38 |

The present code is repeatable: in a separate test with 48 pages, a second run with the same
batches gave bit-identical vectors. So the differences above come from the change, and not from
chance between runs.

**Why the batch size is the limit.** Production already mixes batch sizes: the last batch of
a document has 1 to 12 pages. The present code gives slightly different vectors for each
size. A change within that variation adds no new type of difference to the index.

**Limits of this test**

- **It is small.** One place of 400 is 0.25 %. The test cannot separate 393 from 394, and it
  cannot exclude a small loss. It can show a clear difference, such as 384.
- **360 pages are not the full index.** In an index with millions of pages, the scores of
  the best pages are nearer to each other. More places can then change.
- **It uses the full vectors only.** The production search first selects candidates with the
  pooled vectors, and then uses quantized vectors. The test does not contain these steps.
- **It is not a random sample of the corpus.** The pages come from the trial documents, and
  only from the first 49 pages of each document.
- **There are no relevance labels.** If a page leaves the top 10, the test does not show if
  the result is better or worse. The protocol in
  [retrieval-eval.md](../eval/retrieval-eval.md) can answer that.

### Tests

`cd sidecar && pytest`: 78 tests pass, 6 of them new. They check the selection for each
thread, the return to eager code, the setting and `/info`.

## Not tested

- The build of `Dockerfile.cuda` with the new packages. The GPU tests used the present image
  with the same two packages added by hand.
- The return to eager code after a real compiler fault. Only its logic has a unit test.
- Queries at the same time as page batches on a real GPU.
- Other cards. The result applies to the A100.
- Retrieval on the full index, or with relevance labels.
- A run of several hours.

## Options that were rejected

| Option | Reason |
|---|---|
| Compile the vision parts too (about +25 % for the model run) | Top 10 agreement falls to 96.0 %. Suitable for a new index |
| Matrix multiplication in place of `Conv3d` | At most 2.6 %, and it changes the vectors |
| Group images of one size in the vision tower | Bit-identical, but only 0.5 % with the cache change |
| Batches with pages from several documents | The time for each page is the same for batches of 1 to 12 |
| Fewer image tokens | Changes the search quality and needs a new index |

## Rollout and rollback

1. Build the image. Keep the present image under a second tag.
2. Start one replica with `COLPALI_COMPILE=text`. Check `/info`: `compile` must be `text`.
3. Compare its rate and its log with the other replicas for one hour.
4. Change the other replicas one at a time. Test two processes for each card.
5. Rollback: set `COLPALI_COMPILE=off` and start the replica again. Pages that the compiled
   code embedded can stay in the index.

## Questions for the reviewer

1. Is the agreement of the search results sufficient for an index that mixes old and new
   pages, or is a test with relevance labels necessary first?
2. Is a replacement of `layer.forward` acceptable, or is a different hook better for
   later versions of `transformers`?
3. After a compiler fault, must the sidecar continue with eager code, or stop?
4. Is it correct to keep queries on the eager path, or must both sides use the same kernels?
5. Is `gcc` in the runtime image acceptable, or is a separate build step better?

## Appendix: the 40 test queries

1. wind tunnel test of a delta wing at high angle of attack
2. radar cross section measurement of aircraft
3. budget table by fiscal year
4. sonar array signal processing
5. fatigue crack growth in aluminum alloy
6. list of references
7. electronic warfare jamming techniques
8. computer program source listing
9. graph of pressure versus time
10. approved for public release distribution unlimited
11. soviet naval forces
12. infrared detector noise
13. medical treatment of burn injuries
14. organization chart
15. map of a military installation
16. photograph of test equipment
17. circuit diagram of an amplifier
18. finite element analysis of a plate
19. neural network training results
20. software cost estimation
21. helicopter rotor blade vibration
22. solid propellant combustion
23. personnel training effectiveness
24. report documentation page form 298
25. table of contents
26. antenna radiation pattern
27. ocean current measurements
28. laser beam propagation in the atmosphere
29. environmental contamination of soil and groundwater
30. composite material strength
31. missile guidance and control
32. satellite communication system
33. statistical analysis of survey data
34. chinese military strategy
35. underwater explosion shock
36. semiconductor fabrication process
37. queueing theory model
38. explosive hazard safety procedures
39. human factors in cockpit design
40. logistics and supply chain management
