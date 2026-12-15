# TF2: the split query with 18 data segments (2026-12-07)

Follow-up of [TF](tf-pooled-nvme.md) §7.5 and §8, on the file system of
[TP2](tp2-storage-levers.md) (XFS, `read_ahead_kb` 64). The user said
"do 2" on 2026-12-07 (TF2 from the list of open items). Host: C240
`vector-store`, `10.40.0.167`. Claude runs all commands.

State: **done** 2026-12-07 17:39:15–21:42:02 (unit `tq-tf2`, `## end
rc=0`). The user saw the scripts and said "go ahead". Results in §6.
The 4 collections stay (§7).

## 1. Questions

1. Production has 18 data segments; TF and TP2 had 1. How many f32 rows
   does a prefetch read with 18 segments? TF assumed up to 18 × the
   TF volume (about 295 MB per query). Qdrant samples the limit per
   segment (`segments_searcher.rs:238`,
   `find_search_sampling_over_point_distribution`), so the real volume
   can be lower.
2. Does Qdrant read the 18 segments in parallel? On the NVMe this
   changes the cold time much more than on the HDDs.
3. Cold and warm time of the split query (Xp18) against today's single
   query (S18), both with 18 segments. This is the best estimate of the
   production split before the purchase.
4. Quality: do 18 segments change the answers (against R and against
   the 1-segment paths)?

## 2. Facts that shape the method (checked 2026-12-07)

| Fact | Source | Effect on TF2 |
|---|---|---|
| A new collection gets `default_segment_number` empty appendable segments | `lib/collection/src/shards/local_shard/mod.rs:673-679` | create with 18 |
| Each upsert goes to the smallest appendable segment | `lib/shard/src/update/points/upsert.rs:261` | the points spread evenly: about 2,783 per segment |
| When the segment count is ≥ `default_segment_number`, the indexing optimizer indexes 2 segments together | `lib/shard/src/optimizers/indexing_optimizer.rs:181-200` | with 18 the build gives about 9 segments; thus `default_segment_number` 36 for the build |
| The merge optimizer merges the smallest segments down to `default_segment_number` − 2 | `lib/shard/src/optimizers/merge_optimizer.rs:132` | with 36: (19 + 2) − 36 < 0, no merge |
| Production keeps 18 segments with `default_segment_number` 18, probably because 3 of its segments together are larger than `max_segment_size` (100 GB; a segment holds about 110 GB of f32 `original` [estimate]) | CLAUDE.md, live facts; the size check is an inference from `merge_optimizer.rs`, not checked live | the test copies are small, so the size cap does not hold them; 36 does |
| Telemetry shows the segments only at `details_level` 4 | live check, 17:36 | `tf2_copy.py` logs the layout from it |

Difference from production: a TF2 segment has about 2,783 points, a
production segment about 52,000. The rescore reads per segment are the
same kind (the candidates of each segment), but the HNSW walk on a small
segment is shorter. Thus TF2 measures the read side of 18 segments
well, and the CPU side too low [estimate].

## 3. Configuration

| Collection | Instance, storage | Source | Segments |
|---|---|---|---|
| `tq50k` (exists) | `qdrant-tq`, `wdtest` (WD HDD mirror) | T2 | 1 data + 1 empty |
| `tq50k_pooled` (exists) | `qdrant-pf`, XFS `/pftest`, `read_ahead_kb` 64 | TF, copied to XFS in TP2 | 1 data + 1 empty |
| `tq50k_s18` (new) | `qdrant-tq`, `wdtest` | copy of `tq50k`: all 3 vectors and the payload, the payload indexes | 18 data + 1 empty (expected) |
| `tq50k_pooled_s18` (new) | `qdrant-pf`, XFS `/pftest` | copy of `tq50k_pooled`: `pooled_rows`, `pooled_cols`, no payload | 18 data + 1 empty (expected) |

The new collections take the config of their source at run time (HNSW,
quantization, WAL, vectors). Only the optimizer differs:
`default_segment_number` 18 at creation, `indexing_threshold` 0 during
the copy, then 20,000 and `default_segment_number` 36 (§2).

Query paths ([`scripts/tf2_bench.py`](scripts/tf2_bench.py), the bodies
of TF §3.4, rs2 prefetch, binary rerank):

| Path | Prefetch | Rerank |
|---|---|---|
| S1 | in the single query to `tq50k` | in the same query |
| S18 | in the single query to `tq50k_s18` | in the same query |
| Xp1 | batch to `tq50k_pooled` (NVMe) | `has_id` query to `tq50k` |
| Xp18 | batch to `tq50k_pooled_s18` (NVMe) | `has_id` query to `tq50k_s18` |

## 4. Steps

One unit: `sudo systemd-run --unit=tq-tf2 --collect sh tf2_run.sh`
([`scripts/tf2_run.sh`](scripts/tf2_run.sh)). Output in
`~/tq-t2/results-<date>/tf2/`.

| Step | What | Time [estimate] |
|---|---|---|
| 0 | Preflight: `/pftest` is XFS, `read_ahead_kb` 64, `qdrant-pf` storage, binaries, ≥ 200 GB free on `wdtest/qdrant-tq` (318 GB now), both sources green | seconds |
| 1 | [`tf2_copy.py`](scripts/tf2_copy.py) `pooled`: copy (NVMe to NVMe, 64 points per call), build, layout, config check | 10–20 min |
| 2 | `tf2_copy.py full`: copy per document, 4 workers, 8 points per call, checkpoint `tf2_copy_full.done`; build of 18 segments; layout; config check | copy 1–2 h (it reads and writes the same 2 HDDs); build 30–60 min (T2: 46.5 min for 1 segment of 50,087 points) |
| 3 | Quality (all 4 paths, 1 client, warm) and warm (S18, Xp18 at 1 and 8 clients, 3 passes; S1, Xp1 at 1 client, 1 pass) | about 10 min |
| 4 | 2 cold rounds: Xp18 S18 Xp1 S1, then the reverse. A cold run: stop both containers, export and import `wdtest`, unmount and mount `/pftest` (`read_ahead_kb` 64), start both, wait for green of the 4 collections, 1 pass | S18 is the long pass: up to about 40 min each, if the HDD reads grow 18 × (TF: 2.7 s per query with 1 segment) |

Total: about 4–5 h [estimate].

Per pass: mean, p50, p90 of the total, prefetch and rerank time; Qdrant's
own `time` per request; reads (count and MB) per query from the WD
partitions and from the NVMe partition; candidates per query.

## 5. Effect on the host

| Kind | What |
|---|---|
| **New** | `tq50k_s18` on `qdrant-tq` (about 83 GB on `wdtest/qdrant-tq`, quota 400G); `tq50k_pooled_s18` on `qdrant-pf` (about 5 GB on `/pftest`); `~/tq-t2/tf2_copy_full.done` |
| **Only read** | `tq50k`, `tq50k_pooled` (the copies and the queries) |
| **Restarted** | `qdrant-tq` and `qdrant-pf` 8 times (cold runs), with an export and import of `wdtest` and an unmount and mount of `/pftest` |
| **Load** | step 2 reads about 83 GB and writes about 83 GB on the two WD disks of `wdtest`; the index builds use up to 5 optimizer threads |
| **Not touched** | production Qdrant (no request), `tank` (no I/O), the host settings (`read_ahead_kb` of the test NVMe stays 64, as since TP2) |

Removal after TF2: `DELETE` of the two new collections, or
[`scripts/tf_restore.sh`](scripts/tf_restore.sh) (removes all of
`/pftest`). Not part of the run.

## 6. Results

Logs: [`logs/tf2-2026-12-07.log`](logs/tf2-2026-12-07.log),
[`logs/tf2_results-2026-12-07.jsonl`](logs/tf2_results-2026-12-07.jsonl)
(one line per pass), `logs/tf2_raw-2026-12-07.jsonl.gz` (ids, times and
candidates per query). Scripts (sha256, first 16): `tf2_run.sh`
`e857539351036d25`, `tf2_copy.py` `42279fa6a41a287c`, `tf2_bench.py`
`9efe196374fe4d62`.

### 6.1 Build (17:39–21:18)

| Step | Time | Result |
|---|---|---|
| Preflight | 17:39:15 | PASS: XFS, `read_ahead_kb` 64, the same binary `984f46488bca713d` in both containers, `qdrant-pf` advice `random`, 318 GB free on `wdtest/qdrant-tq` |
| Copy `tq50k_pooled_s18` | 626 s (80 points/s, as TF) | exact count 50,087; 18 segments of 2,759–2,784 points |
| Build `tq50k_pooled_s18` | 90 s | green, **18 indexed segments + 1 empty**, 100,174 indexed vectors; config = source |
| Copy `tq50k_s18` | 9,006 s (2.5 h, 4.4–5.7 points/s), 0 mismatches | exact count 50,087; 18 segments of 2,778–2,787 points |
| Build `tq50k_s18` | 3,408 s (57 min) | green, **18 indexed segments + 1 empty**, 150,261 indexed vectors; config = source |

The method of §2 works: no segment pairs, no merges. The full copy was
slower than the estimate: the two WD disks were 76–86 % busy (about
34 MB/s read and 33 MB/s write each), and each Python worker used about
one core to decode the multivectors. After the run: `wdtest/qdrant-tq`
165 GB used, `/pftest` 29 GB used.

### 6.2 Quality (1 client, 21:18–21:22)

| Path | top-1 = S1 | top-10 overlap with S1 | top-1 = R | top-10 overlap with R |
|---|---|---|---|---|
| S1 | 1 | 1 | 0.58 | 0.712 |
| Xp1 | 0.94 | 0.946 | 0.58 | 0.710 |
| S18 | 0.92 | 0.940 | **0.60** | **0.726** |
| Xp18 | 0.92 | 0.950 | **0.60** | **0.728** |

Candidates per query: 144.0 (Xp1), 144.1 (Xp18); 92.4 % of the Xp18
candidates are also Xp1 candidates. **18 segments do not make the answer
worse; against the exact reference they are slightly better.** A
possible cause: each segment returns its own best candidates, so the
union covers more of the space [inference]. The split equals today's
query with 18 segments too (Xp18 = S18 against R).

Note: this pass ran first after the build. For S1 and S18 it read from
the HDDs (37 and 70 MB per query), so its times are not warm times.

### 6.3 Warm (21:22–21:24; 0 disk reads)

| Path | Clients | q/s | p50 | p90 | Prefetch p50 | Rerank p50 |
|---|---|---|---|---|---|---|
| S1 | 1 | 3.75 | 264 ms | 298 ms | – | – |
| Xp1 | 1 | 5.54 | 178 ms | 202 ms | 109 ms | 69 ms |
| S18 | 1 | 7.75–7.96 | 123–128 ms | 142–146 ms | – | – |
| Xp18 | 1 | 8.81–9.00 | 111–113 ms | 124–126 ms | 89–91 ms | 22–24 ms |
| S18 | 8 | 26.0–29.1 | 240–265 ms | 312–423 ms | – | – |
| Xp18 | 8 | 31.8–40.1 | 172–227 ms | 246–324 ms | 137–174 ms | 34–42 ms |

**Qdrant searches the segments in parallel.** With 18 segments, the warm
query at 1 client takes about half the time (S 264 → 126 ms, Xp 178 →
112 ms): the walk and the rescore of 18 small segments run on several
cores at the same time. The rerank (`has_id`) also falls, 69 → 23 ms.
At 8 clients the cores are shared, and the gain is smaller; the split
stays ahead (32–40 against 26–29 q/s).

This gain is too large for production. A TF2 segment has 2,783 points, a
production segment about 52,000: the HNSW walk per segment is longer in
production, and 18 walks of a production segment cost more CPU than 18
walks of a TF2 segment [estimate].

### 6.4 Cold (2 rounds, 21:24–21:42)

| Path | Round | Mean | p50 | p90 | Reads per query | MB per query |
|---|---|---|---|---|---|---|
| Xp18 | 1 / 2 | **140 / 138 ms** | 133 / 128 ms | 180 / 181 ms | 1,292 (NVMe) | 68.8 |
| Xp1 | 1 / 2 | 238 / 238 ms | 229 / 230 ms | 274 / 271 ms | 263 (NVMe) | 16.7 |
| S18 | 1 / 2 | 2.48 / 2.47 s | 0.59 / 0.56 s | 9.39 / 9.30 s | 624 (WD) | 81.4 |
| S1 | 1 / 2 | 2.88 / 2.88 s | 2.73 / 2.73 s | 4.49 / 4.49 s | 289 (WD) | 37.5 |

The two rounds agree within 2 %. Xp1 repeats TP2 (237 ms) and S1 repeats
TF (2.74 s p50, 37.5 MB).

**The cache fills during a pass.** The f32 pooled vectors of the test
collection are only about 4.1 GB; a cold pass of S18 reads 50 × 81 MB ≈
4 GB, of Xp18 50 × 69 MB ≈ 3.4 GB. Thus the later queries of a pass find
most rows in the cache. Mean time per query by position in the pass
(round 1; round 2 is the same within 3 %):

| Path | Query 1 | Queries 1–10 | 11–25 | 26–50 | Warm |
|---|---|---|---|---|---|
| Xp18 | 0.27 s | **0.19 s** | 0.135 s | 0.124 s | 0.112 s |
| Xp1 | 0.32 s | **0.27 s** | 0.237 s | 0.226 s | 0.178 s |
| S18 | 31.8 s | **9.87 s** | 1.03 s | 0.39 s | 0.126 s |
| S1 | 6.0 s | **4.32 s** | 2.89 s | 2.30 s | 0.264 s |

Production has 78 GB of f32 pooled vectors, so its cache does not fill
in this way. The queries 1–10 are the better model of a production cold
query than the pass mean. Query 1 also includes the first access to the
files of all segments.

### 6.5 What the numbers say

1. **Read volume (question 1): 18 segments read 4.1 × the rows of one
   segment, not 18 ×.** Xp18 reads 68.8 MB in 1,292 reads per query,
   Xp1 16.7 MB in 263 reads. On ZFS (S): 81.4 against 37.5 MB (2.2 ×,
   because the 128K records of ZFS already read more than needed with 1
   segment). The probabilistic sampling of Qdrant gives each segment a
   smaller limit than 200.
2. **Parallel reads (question 2): yes.** Xp18 makes 1,292 reads per
   query in a prefetch of 80–85 ms (Qdrant's own time). At about 100 µs
   per read (TP2, one read at a time) the reads alone would take about
   130 ms in series. Thus the reads overlap [inference from the two
   numbers]. The NVMe serves 4.9 × the reads of Xp1 in less time.
3. **NVMe against HDD with 18 segments (question 3):** in the first 10
   queries, Xp18 0.19 s against S18 9.9 s (52 ×); against S1 (today's
   layout in TF) 4.3 s. With 18 segments the HDD path gets worse at the
   start (S1 4.3 → S18 9.9 s), the NVMe path gets better (Xp1 0.27 →
   Xp18 0.19 s). The NVMe uses the parallel reads; the 2 HDDs cannot.
4. **Quality (question 4):** no loss; against R, 18 segments are
   slightly better (top-1 0.60, top-10 overlap 0.726–0.728).
5. **Production estimate for the split, cold:** the read side scales
   to production, because the sampling depends on the share of each
   segment (18 equal segments in TF2 and in production): about 70 MB and
   1,300 reads per query [estimate]. The CPU side does not scale: a
   production segment is about 19 × larger, so the int8 walk is longer.
   TP2 measured an 81 ms walk for one segment of 50,087 points; 18 such
   walks on separate cores take about the same wall time if the cores
   are free. **Estimate: 0.25–0.4 s for a cold split query in
   production** (TF2 queries 1–10: 0.19 s, plus the longer walks), against
   13.2 s for the visual search today [estimate; it assumes free cores
   and the same NVMe]. TF estimated 1.2–3.9 s on ZFS.

## 7. State after TF2

- `qdrant-tq` (`wdtest`): `tq50k` (1 data segment) and `tq50k_s18`
  (18 data segments), both green. `wdtest/qdrant-tq` 165 GB used.
- `qdrant-pf` (XFS `/pftest`, `read_ahead_kb` 64, advice `random`):
  `tq50k_pooled` and `tq50k_pooled_s18`, both green. 29 GB used.
- Output on the C240: `~/tq-t2/results-2026-12-07/tf2/`;
  `~/tq-t2/tf2_copy_full.done`.
- Removal: `DELETE` of `tq50k_s18` and `tq50k_pooled_s18` when not
  needed, or `tf_restore.sh` for all of `/pftest`. Not done.
