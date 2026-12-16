# Plan: an int8 copy of the text vectors in RAM (text-side latency, draft 1)

Date: 2026-12-16. Status: **measured on a copy; NOT adopted** (int8 was slower under memory
pressure and lost recall without rescore; the user chose to keep f32 and keep the files warm
with `deploy/qdrant-warm/`). Results: run doc, "Text side: int8 test result and the page-cache
watcher". Evidence: run doc
`docs/runs/split-query/README.md`, part 5b (depth), "Text side: where the time goes".

## 1. Problem

The HNSW walk of the text search on `dtic_archive` (2,012,201 chunks, 384-dim) reads mmap
files on `tank`: the f32 vectors (`chunk_*.mmap`) and the graph (`links_compressed.bin`),
3.46 GiB, of which 2.48 GiB were in the page cache. A new query: 124–700 ms; a repeat:
10–30 ms. The payload read is cheap (16–40 ms cold). Search must not depend on page-cache
residency (CLAUDE.md).

## 2. Change under test (option a)

```mermaid
flowchart LR
  Q["text query vector"] --> W["HNSW walk"]
  W -- "TODAY: f32 vectors, mmap on tank" --> T[("tank: page cache / ARC / L2ARC / HDD")]
  W -- "NEW: int8 copy always_ram (≈ 0.75 GB)" --> R[("RAM")]
  W -- "links_compressed.bin: still mmap (measured separately)" --> T
  W --> RS["rescore of the top candidates: f32 from mmap"]
  RS --> T
```

`quantization_config: {scalar: {type: int8, quantile: 0.99, always_ram: true}}` on
`dtic_archive`, the same settings as the pooled vectors. Production code sends no search
`params` for the text search, so the change works with the server defaults; the test measures
the defaults and, for comparison, `rescore: true` with `oversampling` 2.0.

## 3. Where the copy lives

A test instance `qdrant-texttest` (v1.19.2, the production image) on a new ZFS dataset
`tank/qdrant-texttest` (quota 50 GB, recordsize as `tank/qdrant`), port 127.0.0.1:6337 only.
Reason: the same storage path as production (tank: ARC, L2ARC, HDD). A copy on the NVMe
would be faster cold in any case and would hide the effect. Production collections are only
read (scroll with the read-only key).

For the cold numbers, the test dataset gets `primarycache=metadata` and
`secondarycache=metadata` (no ARC and no L2ARC for its data) plus a container restart and
`fadvise DONTNEED` on its files: every page-cache miss reads the HDDs. That is the worst
case; production, with ARC and L2ARC, is faster or equal.

## 4. Steps (each host write with the user's go)

| Step | Action | Effect |
|---|---|---|
| T1 | `zfs create -o quota=50G tank/qdrant-texttest`; start `qdrant-texttest` (docker run, the production image, 127.0.0.1:6337) | new dataset and container; production untouched |
| T2 | create `dtic_archive` on the test instance with the production config (384 Cosine, HNSW m 16 / ef_construct 100, `on_disk_payload`, 8 segments); copy the 2,012,201 points with payload (scroll from production, read-only key; parallel ranges like `pooled_backfill.py`); verify counts | reads production (as H6: tank cache load, search latency watched) |
| T3 | baseline: latency cold and repeat, limit 40 and 400, 20 new query texts + the 50 benchmark texts | none on production |
| T4 | PATCH the TEST collection: the int8 quantization; wait for green; the same latency runs; the links file alone (cold, after a restart, `fincore`) | none on production |
| T5 | quality: recall@40 and @400 vs exact f32 (`params.exact: true`) for the baseline and int8 (defaults and `rescore` + oversampling 2.0); top-10 overlap of int8 vs the f32 answers | none |
| T6 | report; delete the test container and dataset (with the user's go) | frees the space |
| P1 | only with a separate go: the PATCH on production `dtic_archive`, in a planned window, outside an optimizer round; rollback: PATCH `quantization_config` to null | production |

## 5. Gates for the production proposal

| Gate | Pass |
|---|---|
| quality | recall@40 and @400 vs exact within 0.01 of the f32 baseline; top-10 overlap with today's answers ≥ 0.95 |
| cold latency (worst case, HDD) | limit 40 and 400: p50 at least 3 × lower than the baseline |
| warm latency | not worse than the baseline by more than 5 ms |
| RAM | the int8 copy ≤ 1 GB in RSS; ≥ 100 GB available after |

## 6. Risks

- The copy reads 5.3 GB from production (`tank`); during the copy, cold searches can be
  slower (H6 showed +24 % warm latency at 8 processes; a smaller copy).
- The HNSW graph (`links_compressed.bin`) stays mmap; if it dominates the cold cost, int8
  alone does not meet the cold gate. Then the follow-up is the graph in RAM (`hnsw_config.on_disk:
  false` is already set; the residency question is the same) or the NVMe instance (option b).
- The production PATCH re-optimizes 2M points (quantization build, minutes); search keeps
  working on the old segments meanwhile.
