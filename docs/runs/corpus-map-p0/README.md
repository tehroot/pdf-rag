# P0: map build benchmark (2026-12-15)

Plan: [docs/plans/corpus-map-heatmap-v1.md](../../plans/corpus-map-heatmap-v1.md) §6, phase P0.

## What and why

The map build (§4) runs k-means (about $\sqrt{N}$ topics, then 40 regions) and UMAP on one
summary vector per page. Decision B keeps two backends: CPU (FAISS + umap-learn) and
GPU (cuML). P0 measures both on all available targets before the first real build, and
answers the open question from §4: the FP32 rate of the CMP 170HX.

```mermaid
flowchart LR
  subgraph C240["C240 (vector-store)"]
    EX["p0_export_sample.py"] -- "Qdrant READ ONLY" --> NPY["summaries_100k.npy"]
    CPU["p0_bench.py, backend cpu<br/>(systemd, MemoryMax=32G)<br/>FAISS CPU k-means + umap-learn"]
  end
  subgraph BD[big-dumb]
    NPY2["summaries_100k.npy (same file)"]
    GPU["p0_bench.py, backend gpu<br/>GPU 0 CMP 170HX 065b234b (114 SM)<br/>GPU 2 CMP 170HX bde0d3b9 (108 SM)<br/>GPU 1 RTX A4500"]
  end
  NPY -- "via the Mac" --> NPY2
  NPY --> CPU
  NPY2 --> GPU
```

| Target | Host | Software |
|---|---|---|
| C240 CPU | vector-store, 2 × Gold 6252, 48 threads (one socket's worth) | faiss-cpu 1.16.1, umap-learn 0.6.0, numba 0.68.1, numpy 2.2.6 |
| CMP 170HX × 2, A4500 | big-dumb, driver 610.43.03 (CUDA 13.3) | cuML 26.12.00, CuPy 14.2.0, numpy 2.4.6 |

## Effect on data and Qdrant

- `p0_export_sample.py` reads `pooled_rows` of the first 100,000 points (scroll order)
  of `dtic_archive_pages`. Read only, 0.2 s between requests. No write to Qdrant.
- Outputs only in `~/p0-bench` (C240) and `/srv_big/p0-bench` (big-dumb; folder made
  with sudo, owned by the user). The cuML venv takes 4.2 GB on `/srv_big` (97 % full after).

## Incident: C240 reset during the first CPU run

| Time (EST) | Event |
|---|---|
| 14:01 | export starts (read only) |
| 14:08:46 | CPU run on 1 M random vectors starts (umap-learn, 48 threads, **no memory limit**); other work also ran on the host |
| 14:13:26 | last journal line; SSH and Qdrant stop answering, ping still answers |
| 14:15:11 | reset (SEL: `BIOS_POST_CMPLT` absent), about 105 s later: fits the 120 s IPMI watchdog. No watchdog SEL entry, no OOM line in the journal |
| 14:18:56 | POST complete; kernel 6.12.121 boots (was 6.12.118) |
| 14:32 | Qdrant ready; exact counts 934,834 pages and 2,012,201 chunks (unchanged) |

Cause not proven (a memory or I/O stall can stop the journal before it logs). After the
reset: tank and wdtest ONLINE, 0 errors; all 8 disks SMART clean. The CIMC HDD6 and HDD11
faults are the standing faults from 2026-12-02, raised again at POST.

Changes after the incident: the other work was stopped by the user for the rerun; the
CPU run ran as `systemd-run -p MemoryMax=32G -p MemorySwapMax=0` on the 100 k sample
only. It peaked at 4.3 GB, load average ≤ 15, and Qdrant `/readyz` answered in about 1 ms
during the whole run. The 1 M random CPU run was not repeated.

## Commands

See `scripts/p0_run.sh` (the sequence) and the scripts in `scripts/`. The rerun used:

```bash
# C240
.venv/bin/python -I p0_export_sample.py --n 100000 --out summaries_100k
sudo systemd-run --unit=p0-cpu --uid=markcardish --gid=markcardish \
  --working-directory=/home/markcardish/p0-bench -p MemoryMax=32G -p MemorySwapMax=0 \
  --setenv=NUMBA_NUM_THREADS=48 --setenv=OMP_NUM_THREADS=48 --setenv=OPENBLAS_NUM_THREADS=48 \
  .venv/bin/python -I p0_bench.py --backend cpu --target c240-cpu --threads 48 \
  --data summaries_100k.npy --save-layout layout_c240.npy --out p0_results.jsonl
# big-dumb, per GPU index (0, 2, 1)
CUDA_VISIBLE_DEVICES=$i .venv/bin/python -I p0_bench.py --backend gpu --target $name \
  --data summaries_100k.npy --save-layout layout_$name.npy --out p0_results.jsonl
```

## Results

Raw: `logs/p0_results_bigdumb-2026-12-15.jsonl`, `logs/p0_results_c240-2026-12-15.jsonl`,
`logs/export-2026-12-15.log`.

### Export

100,000 summaries in 456 s (about 220 pages/s), 128 MB.

### (a) 1 M random unit vectors, 320 dims: time only (no cluster structure)

| Target | k-means 1,000 topics | k-means 40 regions | UMAP |
|---|---|---|---|
| CMP 170HX (114 SM) | 4.7 s | 0.02 s | 8.9 s |
| CMP 170HX (108 SM) | 5.8 s | 0.02 s | 15.3 s |
| A4500 | **1.1 s** | 0.02 s | 10.6 s |
| C240 CPU | not measured (the run of the incident) | | |

k-means is FP32 matrix work: the A4500 is 4–5 × faster than the CMP cards. This agrees
with the limited FP32 rate of the CMP 170HX (the open question in §4).

### (b) 100 k real page summaries: time and quality

| Target | k-means 316 topics | UMAP | Peak memory | Mean cos. dist. to centroid | Topic size min / median / max | kNN-15 preservation |
|---|---|---|---|---|---|---|
| CMP 170HX (114 SM) | 0.17 s | 1.06 s | 1.3 GB GPU (whole card) | 0.1905 | 8 / 295 / 1,167 | 0.123 |
| CMP 170HX (108 SM) | 0.21 s | 1.38 s | 0.7 GB GPU | 0.1904 | 8 / 290 / 1,059 | 0.124 |
| A4500 | 0.17 s | 1.07 s | 0.8 GB GPU | 0.1905 | 2 / 286 / 1,240 | 0.123 |
| C240 CPU | 1.5 s | **86.9 s** | 4.3 GB RAM | **0.1899** | **84 / 299 / 820** | **0.132** |

## Findings

1. **Quality is the same on all three GPUs.** The CMP SM asymmetry and the patched driver
   do not change the result.
2. **FAISS k-means gives more even topics** (smallest topic 84 pages, not 2–8) and a
   slightly tighter fit (0.1899 vs 0.1905). cuML keeps very small clusters. For the map,
   even topics are better (fewer tiny topics that fall under the public threshold k).
   Option for P1: on GPU, use FAISS GPU k-means, or re-seed clusters under a size floor.
3. **UMAP: GPU is about 80 × faster** (1.1 s vs 87 s at 100 k). umap-learn's spectral
   initialisation failed on the real data ("too small an eigengap") and fell back to a
   random start; its kNN preservation is still slightly higher (0.132 vs 0.123).
4. **Sizing for 935 k and 17 M (estimates).** At 935 k all targets fit (300 MB f32
   vectors). At 17 M the summaries are 17 M × 320 × 4 B ≈ 22 GB: they do not fit the
   A4500 (20 GB) in one array, but they fit a CMP card (80 GB). With M3 (fit UMAP on 1 M,
   transform the rest) and mini-batch k-means, the A4500 also works.
5. kNN-15 preservation of 0.12–0.13 is the expected order for a 2-D layout of 320-dim
   data. It is the baseline for P1 parameter tuning (`n_neighbors`, `min_dist`).

## O1 visual check (page patch overlay)

Script: `scripts/o1_overlay_check.py` (read only; run with sudo because the page PNGs
belong to root). Per query: sidecar `/embed_query` on the C240 (CPU), Qdrant query
(prefetch `pooled_rows` 50, rerank `original`), retrieve the top hit's `original`, layout
of §4.4, score per square, render over the page PNG. Images: `o1/`, logs:
`logs/o1_results*-2026-12-15.jsonl`.

| Query | Hit | Grid | Zero rows | Layout check | MaxSim recomputed = Qdrant score |
|---|---|---|---|---|---|
| REPORT DOCUMENTATION PAGE | ADA239356 p. 1 | 40 × 31 | 0 | 1,251 = 1,251 ✓ | 9.2971 = 9.2971 ✓ |
| Approved for public release; distribution unlimited | ADA602540 p. 3 | 40 × 31 | 0 | 1,251 = 1,251 ✓ | 13.2768 = 13.2768 ✓ |
| block diagram of the system | AD0406078 p. 10 | 40 × 31 | 8 | 1,259 = 1,259 ✓ | 11.7283 = 11.7283 ✓ |

The layout of §4.4 is correct, also on a page with padding rows. Three overlay versions:

| Version | Files | Result |
|---|---|---|
| all query rows, max per square (the O1 default as decided) | `o1/o1_*_all.jpg` | The matching text lights up, but many **blank squares** light up too; 4 of the top 5 squares of query 1 are in the blank right margin. |
| word tokens only | `o1/o1_*_words.jpg` | Better on page 1 (the heading takes the top squares). Page 3 is still noisy. |
| word tokens + ink mask (squares with mean ink < 0.02 get no color) | `o1/o1_*_ink.jpg` | Clean: the heading, the release line and the figure caption are the strongest; on page 3 the boxes of the block diagram light up as well (correct for the query). |

Why: the processor appends **10 `<|endoftext|>` augmentation tokens** to every query
(14 rows = 4 word tokens + 10). The model also puts page-level context into blank squares,
so blank squares match query words. Neither effect changes the search score (MaxSim stays
the same); they only make the per-square picture noisy.

Change to O1, accepted by the user 2026-12-15 (plan §4.4): overlay from the word tokens
only, and an ink mask from the page image. Both are computed in `server-search`, so the
contract and the browser do not change.

## Open

- The CPU run on 1 M vectors (a) is not repeated. Repeat it only with the memory limit,
  and only when no other work runs on the C240.
