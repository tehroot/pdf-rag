# M7: relationships on the map, g1 extension (2026-12-16)

Plan: [docs/plans/corpus-map-heatmap-v1.md](../../plans/corpus-map-heatmap-v1.md) §4.5 (M7) and
§4.5.1 (file formats). Code: [`mapbuild/src/mapbuild/m7.py`](../../../mapbuild/src/mapbuild/m7.py).
P1 build of g1: [../corpus-map-p1/README.md](../corpus-map-p1/README.md).

Status: built and checked; the output is in `/tank/map/work/g1/edges` on the C240. The
publish into `/tank/map/g1` and S3 is the coordinator's operator step (not done here).

## What and why

The user wants lines between the dots and a filter by the relations between documents. M7
adds four public relation files to g1, without a new layout and without new topics:

```mermaid
flowchart LR
  S["g1 export: summaries (935k × 320)"] -- "pass 1: exact kNN k = 64 (A4500)" --> G["exact-duplicate groups (cos ≥ 0.99999)"]
  S -- "pass 2: exact kNN k + 2 against the dedup index" --> E["edges/ (CMEG): 10 distinct neighbors per page"]
  G --> DU["dup_groups.bin (CMDU)"]
  G --> E
  PUB["published g1: pages/, docs.bin, lookup.bin, meta.json"] --> E
  E -- "per topic pair" --> TG["topic_graph.json"]
  E -- "per document pair; common groups left out" --> DG["doc_graph.bin (CMDG)"]
  PUB --> DP["docpaths/ (CMDP): page order per document"]
```

The steps read only the export and the **published** g1 files, so the page indices, doc
indices, topics and positions are the same as those the browser has.

## Effect on data and hosts

- No Qdrant access (the summaries are the P1 export).
- big-dumb: GPU 1 (RTX A4500) only, unit `map-g1-m7` (`MemoryMax=48G`), 2 min 14 s, host
  peak 6.7 GB. Inputs copied to `/srv/map-gpu/g1/pub` (`meta.json`, `pages/`, `docs.bin`,
  `lookup.bin`, 54 MB; `lookup.bin` sha256 = the g1 value). Output `/srv/map-gpu/g1/m7` (67 MB).
- C240: output copied to `/tank/map/work/g1/edges` (66 MB, 48 MB on disk after lz4); the
  shard hashes match big-dumb. `/tank/map/g1` is not changed.
- User go (2026-12-16) for the branch `corpus-map/m7-edges` (+ merge of the design branch)
  and for this host run.

## Commands

```bash
# big-dumb (scripts/run_m7_gpu.sh, as a unit)
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1
M=/srv/map-gpu/faiss-venv/bin/mapbuild; G=/srv/map-gpu/g1
$M edges       --export $G/export --gen-dir $G/pub --out $G/m7
$M topic-graph --gen-dir $G/pub --out $G/m7
$M doc-graph   --gen-dir $G/pub --out $G/m7
$M docpaths    --gen-dir $G/pub --out $G/m7     # added after worker B found kind 2 needs a file
$M m7-report   --gen-dir $G/pub --out $G/m7
# C240, after the copy: the public manifest
mapbuild relations --gen-dir /tank/map/g1 --out /tank/map/work/g1/edges
# copy to the C240 (stream through the Mac)
ssh big-dumb 'tar -C /srv/map-gpu/g1 -cf - m7' | ssh c240 'tar -C /tank/map/work/g1/edges --strip-components=1 -xf - m7'
```

## Results (`m7.json`)

### Tests

36 pytest tests pass (Mac). Golden vectors of CMEG, CMDU, CMDG and CMDP (§4.5.1) also pass
on big-dumb. An end-to-end test builds a synthetic generation with a copied document and a
blank page in 30 documents, and checks the groups, the distinct neighbors, the document
graph (the copy is the top relation with `dup` = 12; the blank group makes no duplicates)
and the document paths (each record = the lookup position and topic).

### Page edges (kind 1)

| Item | Value |
|---|---|
| Pass 1 (k = 64, all pages) / pass 2 (k + 2, dedup index) | 61.3 s / 52.3 s on the A4500 |
| Dedup index | 829,180 page contents (of 934,834 pages) |
| Recall at k = 10 (2,000 pages, exact check, ties count) | **1.0**; max similarity error 1.1e-6 |
| Empty slots | 0 |
| Similarity p1 / median | 0.71 / 0.84; $q = 255$ share 1.3 % (10 % before the duplicate rule) |
| In-degree min / median / p99 / max | 0 / 7 / 57 / 413; 128,850 pages with none (105,654 of them are group members that are not the group id page, so they are never a target) |
| Same-document edges | 38.2 % |
| Reciprocal edges | 43.7 % |
| Map length of an edge, median / p90 | 0.003 / 0.19; **13.3 % of the edges are longer than 0.1** of the map width (where the 2-D layout misleads) |
| Size | 229 shards, 50,486,532 B |

### Exact-duplicate groups

17,096 groups, 122,750 pages (13.1 %), 3,652 groups of 2 pages, largest group 354 pages in
169 documents. Two groups are larger than the pass-1 depth (64), but `missed_duplicate_links`
= 0: the connected components join them anyway. `dup_groups.bin` = 627,788 B.

| Pages | Documents | Example | Topic terms (what the group is) |
|---|---|---|---|
| 354 | 169 | ADA534227 p. 5 | unbiased, converted, … (a standard page) |
| 64 | 64 | AD0007711 p. 3 | ltr, authority, unclassified, authorized (authority letter) |
| 61 | 61 | AD0009153 p. 2 | the same |
| 60 | 60 | AD0006691 p. 1 | declassified, … dowhgraded (declassification stamp) |
| 59 | 59 | AD0006864 p. 1 | the same |
| 46 | 46 | ADA524624 p. 6 | blank, intentionally (blank page) |
| 45 | 45 | AD0008422 p. 2 | authority letter |
| 45 | 45 | ADA509295 p. 7 | blank page |
| 44 | 44 | ADA620385 p. 4 | blank page |
| 38 | 38 | AD0009287 p. 1 | declassification stamp |

The large groups are standard pages, not duplicate reports. This is why the document graph
leaves out groups in more than 20 documents (16 groups, 965 pages, 10,174 edges).

### Topic graph (kind 3)

3,351 links (density 0.72 %) of 97,538 topic pairs with any edge; no isolated topic; degree
2 / 6 / 20 (min / median / max); $w$ median 0.023, max 0.167. 43.9 % of all edges cross a
topic border; the share of a topic's edges that stay inside it is 0.17–1.0 (median 0.55).
331,285 B.

### Document relations (kind D)

12,163 documents, 20 slots, all documents have at least one relation (median 20 filled);
top-1 strength median 0.046, p95 0.30, max 0.54. 6,661 document pairs share exact-duplicate
groups; 1,316 documents have a duplicate relation (`dup` > 0). 1,946,096 B.

### Document paths (kind 2)

256 shards, 15,253,352 B (25–128 KB per shard); 12,163 documents, 934,834 pages, 1–1,765
pages per document (median 43); no repeated page number.

### Files for the operator step (publish set, about 68.6 MB)

`relations.json` (the public manifest, plan §4.5.1; made later with `mapbuild relations
--gen-dir /tank/map/g1 --out /tank/map/work/g1/edges` on the C240, after the coordinator
asked for it) lists the five items below with their hashes and the build parameters.

| Path | Bytes | sha256 |
|---|---|---|
| `relations.json` (mutable since 2026-12-16; this row = the current version with `positions`) | 1,927 | `ff25ee47484025a74fcdf4a225feddcaf9a3fc26f8c3cae192ddc43b66c42519` |
| `edges/` (229) | 50,486,532 | of the shard hashes `3c8450c12563e48319ccf2be76837dc7f92170f51ca79a42dbbbe72a708833d4` |
| `dup_groups.bin` | 627,788 | `888e88a94bb16b3f997d2672e7d16affe5fc8a0a0496e770533fc79ff6da7d1d` |
| `topic_graph.json` | 331,285 | `e6993506d4d9fa47d6f0030d8d3fa802c81b5d406e2c950a6a272d0b26a8b128` |
| `doc_graph.bin` | 1,946,096 | `b60447b00a80c3ecb1382da439f9b9a1f0d424cdc41df645d5758ca641ae6c17` |
| `docpaths/` (256) | 15,253,352 | of the file hashes `e64995d9385fcd4659ca973cde46ccd71e2fac17e5e8f1367315c923023c43ca` |

| `positions/` (229) | 7,482,336 | of the shard hashes `e923d5e62b3466a9a6419059a4735994ca3805804df706f80eeaa5b9dd3406a5` |

`m7.json` and the `*.stats.json` files are the report; they are not in the publish set.

### Positions (added 2026-12-16, branch `corpus-map/m7-positions`)

Worker B found that the browser cannot place the neighbors of an edge: no public file gives
the map position by page index. `positions/{s}.bin` (CMPO, plan §4.5.1) gives x, y and topic
per page index, read from the published `lookup.bin`.

```bash
# C240, unit map-g1-positions (MemoryMax=16G): 5.5 s, peak 1.2 GB
M=~/map-work/mapbuild/.venv/bin/mapbuild; G=/tank/map/g1; O=/tank/map/work/g1/edges
$M positions --gen-dir $G --out $O
$M m7-report --gen-dir $G --out $O
$M relations --gen-dir $G --out $O
```

- Before the run: copies of the published `relations.json`
  (`relations.published-2026-12-16.json`, sha256 `fc4f0a42…`) and of `m7.json` in the work
  folder.
- After the run: the five earlier kinds in `relations.json` are unchanged (format, bytes,
  sha256), the parameters are unchanged; new: `positions` and `cache_rule`.
- `relations.json` is mutable from now on (coordinator rule, plan §4.5.1): `no-cache` with
  ETag, invalidated on each update; the data files stay immutable.
