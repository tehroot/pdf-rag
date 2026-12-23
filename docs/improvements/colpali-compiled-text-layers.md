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

Each case ran one time for 40 s. The two values for two and three processes agree with the
gain of the model run alone (17 %, 27 batches), but a longer run is necessary for a precise
value.

### Search results

360 pages and 40 queries. The reference is the present code with batches of 12. "Change" is
in units of the spread of the page scores. In the mixed index, half of the pages use the
new code and half use the present code.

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
