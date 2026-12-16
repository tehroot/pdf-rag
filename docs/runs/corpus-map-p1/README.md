# P1: map build, generation g1 (2026-12-15)

Plan: [docs/plans/corpus-map-heatmap-v1.md](../../plans/corpus-map-heatmap-v1.md) §4.1 (formats),
§4.2 (`lookup.bin`), §6 phase P1. Code: [`mapbuild/`](../../../mapbuild/). P0:
[../corpus-map-p0/README.md](../corpus-map-p0/README.md).

Status: done 2026-12-15. Both builds pass the gate; the user chose the GPU build, and
`/tank/map/g1` is assembled from it. `/tank/map/current` is not written (operator step).

## What and why

P1 builds the first map generation `g1` of `dtic_archive_pages` (934,834 pages): one
summary vector per page, two levels of k-means (topics, regions), a 2-D UMAP layout, topic
labels, the public tiles and tables, and the server-side `lookup.bin`. The test gate is a
build report (topic size spread, kNN-15 neighbourhood preservation) and a quality
comparison of the CPU build and the GPU build.

```mermaid
flowchart LR
  subgraph C240["C240 (vector-store)"]
    Q["Qdrant (READ ONLY)<br/>dtic_archive_pages, dtic_archive"]
    EP["export-pages<br/>unit map-export-pages"]
    EC["export-chunks<br/>unit map-g1-cpu"]
    CPU["cluster + layout (cpu)<br/>FAISS CPU + umap-learn<br/>MemoryMax=32G"]
    LB["labels (c-TF-IDF)"]
    RP["report"]
    AS["assemble → /tank/map/g1"]
  end
  subgraph BD["big-dumb (A4500, GPU 1)"]
    GPU["cluster (FAISS GPU venv)<br/>layout (cuML venv)"]
  end
  Q --> EP --> S["/tank/map/work/g1/export<br/>summaries.f32, keys, doc, pageno, docs.jsonl"]
  Q --> EC --> CH["/tank/map/work/g1/chunks"]
  S --> CPU --> R1["work/g1/cpu"]
  S -- "via the Mac" --> GPU --> R2["work/g1/gpu"]
  R1 --> LB
  CH --> LB --> RP --> AS
  R2 -- "via the Mac" --> RP
```

## Effect on data and Qdrant

- Production Qdrant: reads only. `export-pages` and `export-chunks` call
  `POST /points/scroll` and `POST /points/count` (exact), one request at a time with
  0.2 s between requests. No upsert, no payload change, no collection or config change.
- New ZFS dataset `tank/map` (user go 2026-12-15): `quota=200G`, `recordsize=1M`, owner
  `markcardish`. Work files in `/tank/map/work/g1/`, the generation in `/tank/map/g1/`.
- C240: venv `~/map-work/mapbuild/.venv` (faiss-cpu 1.16.1, umap-learn 0.6.0,
  scikit-learn 1.10.0, numpy 2.5.5). CPU steps run in a systemd unit with
  `MemoryMax=32G MemorySwapMax=0` (rule after the P0 host reset).
- big-dumb: `/srv/map-gpu/` (code, the FAISS GPU venv `faiss-venv` with
  faiss-gpu-cu12 1.14.1.post1, 1.3 GB; data). The P0 cuML venv
  `/srv_big/p0-bench/.venv` got only an editable link to `mapbuild` (`--no-deps`).
- The build does not write the live pointer `/tank/map/current`. The operator writes it
  (one line, for example `g1`) with an atomic rename after the generation passes its gate.

## Commands

```bash
# C240: page export (read only), as a unit
sudo systemd-run --unit=map-export-pages --collect --uid=markcardish --gid=markcardish \
  -p MemoryMax=4G -p MemorySwapMax=0 \
  -p StandardOutput=append:/tank/map/work/g1/export.log -p StandardError=append:/tank/map/work/g1/export.log \
  ~/p0-bench/.venv/bin/python -I ~/map-work/export_pages.py --out /tank/map/work/g1/export

# C240: chunk export + CPU build, one unit, waits for the page export
sudo systemd-run --unit=map-g1-cpu --collect --uid=markcardish --gid=markcardish \
  -p MemoryMax=32G -p MemorySwapMax=0 sh /home/markcardish/map-work/run_g1_cpu.sh
#   (scripts/run_g1_cpu.sh: chunk test 2,048 → full chunk export → cluster → layout
#    → labels → report)

# big-dumb: GPU build on the A4500 (PCI bus order index 1)
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1
/srv/map-gpu/faiss-venv/bin/mapbuild cluster --export E --run R --backend gpu
/srv_big/p0-bench/.venv/bin/mapbuild layout --export E --run R --backend gpu

# compare, then assemble the chosen run
mapbuild compare work/g1/cpu work/g1/gpu --out work/g1/compare
mapbuild assemble --export work/g1/export --run work/g1/<chosen> --gen g1 --out /tank/map/g1
```

## Results

### Tests

24 pytest tests pass on the Mac and on the C240 (19 on big-dumb, formats only). The
`lookup.bin` writer produces the golden vector of plan §4.2 byte for byte (76 bytes, g0).

### Export (pages)

2,048-row test: 15 s, unit-length summaries, 2,048 unique keys, `bad_doc_id` 0. Full run:
18:35:44 to 19:57:12 EST (81 min), 155–191 rows/s (slower than P0's 220 rows/s; Qdrant
was restarted at 17:40 EST and its caches were cold). 934,834 rows = the exact count
before and after; `bad_doc_id` 0; 1.2 GB summaries.

### Export (chunks)

19:58:01 to 20:17:07 EST (19 min), about 1,757 chunks/s. 2,012,201 chunks = the exact count
before and after; 1.51 GB `chunks.jsonl`. This was the last Qdrant read of P1.

### Small runs (code check, not the gate)

| Run | Data | k-means | Layout | Topic size min / median / max | Mean cos. dist. | kNN-15 |
|---|---|---|---|---|---|---|
| C240 CPU | first 2,048 exported pages, k1 45 | 0.03 s | 21.6 s | 3 / 47 / 80 | 0.2225 | 0.327 |
| big-dumb A4500 | P0 100 k sample, k1 316 | 1.0 s (FAISS GPU) | 1.6 s (cuML) | 84 / 298 / 813 | 0.1899 | 0.122 |

The GPU run with FAISS GPU gives the even topics of the P0 CPU run (min 84, 0.1899), not
the tiny cuML topics (min 2). The cuML size-floor fallback is therefore not used.

### Notes

- macOS only: FAISS and numba in one process can deadlock (two OpenMP runtimes). On the
  C240 each step runs as its own process anyway.
- umap-learn 0.6.0: `compatibility_layout=True` is set, so the layout keeps the 0.5.x
  pipeline of the P0 baseline.
- The CPU layout is not bit-repeatable (unseeded, multi-threaded; see plan §4.1).

### g1 builds and gate

Both runs use the same export, seed 1234, k1 = 967 (round √N), k2 = 40, 20 k-means
iterations, UMAP n_neighbors 15, min_dist 0.1.

| Metric | CPU (C240, FAISS CPU + umap-learn) | GPU (A4500, FAISS GPU + cuML UMAP) |
|---|---|---|
| Pages exported / exact count before / after | 934,834 / 934,834 / 934,834 | same |
| Pages not on map / duplicate keys | 0 / 0 | 0 / 0 |
| Documents / without accession | 12,163 / 0 | 12,163 / 0 |
| Topics / empty | 967 / 0 | 967 / 0 |
| Topic size min / p5 / median / p95 / max | 14 / 410 / 932 / 1,624 / 3,527 | 14 / 416 / 932 / 1,620 / 3,519 |
| Topics under 5 / 10 / 20 pages | 0 / 0 / 1 | 0 / 0 / 1 |
| Regions: pages min / median / max | 309 / 22,074 / 57,747 | 309 / 22,440 / 57,752 |
| Mean cosine distance to centroid | 0.1709 | 0.1709 |
| kNN-15 preservation (5,000 points) | 0.1937 | **0.1955** |
| k-means / UMAP time | 14.8 s / 113.6 s | 4.1 s / 19.0 s |
| Peak memory | unit ≤ 32 GB limit, labels 2.3 GB RSS | GPU 2.8 GB; host unit 6.6 GB |
| Seeded (repeatable) | no | yes |

Gate (both runs): pages not on map 0, duplicate keys 0, count stable, no empty topic.
Topic agreement CPU vs GPU: ARI 0.978 (information only). Raw:
`/tank/map/work/g1/{cpu,gpu}/build_report.json`, `/tank/map/work/g1/compare.{md,json}`.

The kNN-15 preservation is higher than at 100 k in P0 (0.12–0.13); at 935 k the 15 nearest
neighbours are closer, so a 2-D layout keeps more of them.

Labels: 2,011,561 of 2,012,201 chunks match a page (640 do not). Topic 207 (335 pages) has
no label terms: no chunk of the text pipeline points to its pages (very likely pages
without a text layer). Some topic labels are OCR noise (for example "ilatioii aircritt");
region terms are often generic ("figure", "fig"). LLM titles stay optional (plan §4.1).

### g1 (user choice: the GPU build)

Assembled 2026-12-15 21:32 EST (unit `map-g1-assemble`, 7 s, 180 MB peak):

| File | Size | Check |
|---|---|---|
| `lookup.bin` | 20,566,380 B = 32 + 22 × 934,834 | sha256 `2cd0b43487fbec3f2a402d4ede0f6f754c645dee0537fb29e4fa1e36a8f86277`; sorted, 0 duplicates, topic 0..966 |
| `tiles/` | 3,541 tiles, 30,005,400 B, + `index.json` | zmax 6, cap 8,192; z6 holds all 934,834 pages (largest tile 7,021) |
| `pages/` | 229 shards, 33.66 MB | 934,834 entries |
| `docs.bin` | 389,232 B | 12,163 docs, 0 without accession |
| `meta.json` | 355,501 B | `publish_set` = meta.json, tiles/, pages/, docs.bin |

Publish set: 64.6 MB uncompressed, 3,774 files.
