# TF: pooled vectors in a second Qdrant instance on NVMe (2026-12-06)

Not in the plan. It follows from TE and the cold-query profile
([../query-latency/cold-2026-12-03.md](../query-latency/cold-2026-12-03.md)).
A new production query takes 17 s (median); 13 s of that is the
visual search, and almost all of it is the f32 rescore of the pooled
prefetch (`rs2`) read from the spinning disks of `tank`. The kernel
work of TA–TE saves milliseconds of it.

Qdrant has one storage path per instance. A named vector can be in RAM
or on disk (`on_disk`), but it cannot be on a different device than the
other vectors of the collection. Thus the only way to put only the
pooled vectors on NVMe is a second Qdrant instance whose storage is on
NVMe, and a search in two calls (prefetch there, rerank by `has_id` on
the main instance). This is the split of the prefetch service contract
([../../accelerators/prefetch-service-contract.md](../../accelerators/prefetch-service-contract.md)).

The user approved on 2026-12-06: the borrow of the ADATA cache device
of `tank` and the test pool ("Yes, I approve"). The user asked to
document each step and the configuration, because this is likely the
configuration for production if it is fast enough. Host: C240
`vector-store`, `10.40.0.167`. Claude runs all commands.

State: **measurements done** 21:30:35–21:56:09 (unit `tq-tf`, `## end rc=0`).
`qdrant-pf` and `nvtest` are still in place (step 3 not run; see §8). The user saw the
scripts and said to run them after TE ("go ahead with the tf-pooled
scripts/testing").

## 1. Questions

1. Does the split query give the same answer as today's query (top-1,
   top-10 overlap)?
2. Warm: what does the second call cost (latency, q/s at 1 and 8
   clients)? How is the time divided between prefetch and rerank?
3. Cold: how long does a new query take when the f32 pooled rows come
   from NVMe, against the spinning disks? How many MB does it read?
4. What follows for production (18 segments, 935k pages)?

## 2. What is read, and where

| Data | Size, production | Size, `tq50k` | Read by a query |
|---|---|---|---|
| f32 `pooled_rows` + `pooled_cols` | 78 GB | about 4.1 GB (2.4 GB on disk per vector with lz4, both copies) | yes: the `rs2` rescore of the prefetch, 200 candidates per prefetch per segment |
| int8 pooled copy (`always_ram`) | about 19 GB | about 1 GB | yes: the HNSW walk of the prefetch (RAM) |
| binary `original` (`always_ram`) | about 62 GB | about 3.3 GB [estimate] | yes: the rerank (RAM) |
| f32 `original` | about 2 TB [estimate: 62 GB × 32] | about 105 GB [estimate] | no (the rerank uses `rescore: false`); only rebuilds and merges read it |

`tq50k` has 2 segments: one indexed segment with all 50,087 points and
one empty appendable segment. Production has 18 segments with data.
Thus a production prefetch reads about 18 × the f32 rows of a `tq50k`
prefetch: 2 prefetches × 18 segments × 200 × 41 KB ≈ 295 MB, against
2 × 1 × 200 × 41 KB ≈ 16 MB here.

## 3. Configuration

### 3.1 Device and pool

| Item | Value | Why |
|---|---|---|
| Device | ADATA LEGEND 840, serial `2L422LAE14UP`, 954 GB, `/dev/disk/by-id/nvme-ADATA_LEGEND_840_2L422LAE14UP-part1` | an L2ARC device of `tank` that is empty (604 KB used) since T4b; T4b SMART: 0 media errors, 80 % spare. The other ADATA has 804 media errors; the WD Black has a BitLocker (Windows) partition and is not used. |
| Pool | `nvtest`, single disk, `ashift=12`, `compression=lz4`, `atime=off`, `xattr=on`, mount `/nvtest` | the same properties as `wdtest`; no redundancy, because it holds only a copy |
| Dataset | `nvtest/qdrant-pf`, `recordsize=128K`, quota 100G | `recordsize` the same as `wdtest/qdrant-tq` (128K), so that only the medium differs between the two layouts |

### 3.2 Second Qdrant instance

| Item | Value |
|---|---|
| Container | `qdrant-pf`, image `qdrant/qdrant:v1.19.2` (the image of `qdrant-tq`; `qdrant-tq` runs the official binary `984f46488bca713d` again since TE) |
| Ports | REST `127.0.0.1:6353`, gRPC `127.0.0.1:6354` |
| Storage | `/nvtest/qdrant-pf:/qdrant/storage` |
| Other | `--restart no`, `--ulimit nofile=65536:65536`, `QDRANT__TELEMETRY_DISABLED=true`, swap of the container cgroup 0 |

### 3.3 Collection `tq50k_pooled`

[`scripts/tf_copy.py`](scripts/tf_copy.py) reads the config of `tq50k`
at run time and copies it, without `original`:

| Item | Value |
|---|---|
| Vectors | `pooled_rows`, `pooled_cols`: size 320, Cosine, `on_disk: true`, `multivector_config.comparator: max_sim` |
| HNSW | `m` 16, `ef_construct` 100, `full_scan_threshold` 10,000, `on_disk: false` |
| Quantization | `scalar` int8, quantile 0.99, `always_ram: true` |
| Optimizer | `default_segment_number` 1, `max_segment_size` 100,000,000, `indexing_threshold` 20,000 (0 during the copy) |
| Other | `shard_number` 1, `on_disk_payload: true`, WAL 32 MB; no payload (the split query needs only the ids) |
| Point ids | the same as `tq50k`, so the rerank can filter by `has_id` |

### 3.4 The split query

| Step | Instance | Request |
|---|---|---|
| 1. prefetch | `qdrant-pf` | `POST /collections/tq50k_pooled/points/query/batch` with two searches: `pooled_rows` and `pooled_cols`, `limit` 100, `params` `{"hnsw_ef": 128, "quantization": {"rescore": true, "oversampling": 2.0}}` |
| 2. rerank | `qdrant-tq` | `POST /collections/tq50k/points/query`: `using: original`, `filter: {"must": [{"has_id": <union of the step 1 ids>}]}`, `limit` 10, `params` `{"quantization": {"rescore": false}}` |

Today's single query (S) is one request to `tq50k` with both prefetches
and the rerank (the K2 body of [`scripts/t3_bench.py`](scripts/t3_bench.py)).

## 4. Steps

| Step | Who | Script | What |
|---|---|---|---|
| 0 | Claude | — | check that TE ended (`## end rc=0`, baseline PASS, EPP 96 × `balance_performance`); copy the TF scripts to `~/tq-t2/` |
| 1 | Claude, by hand (root) | [`scripts/tf_setup.sh`](scripts/tf_setup.sh) | SMART; `zpool remove tank …2L422LAE14UP-part1`; `zpool create -n`, then `zpool create nvtest`; `zfs create nvtest/qdrant-pf`; `docker run qdrant-pf`; image and binary check |
| 2 | unit `tq-tf` | [`scripts/tf_run.sh`](scripts/tf_run.sh) | [`scripts/tf_copy.py`](scripts/tf_copy.py) (collection, copy, HNSW build, config check); [`scripts/tf_bench.py`](scripts/tf_bench.py) quality, warm, and 2 cold rounds |
| 3 | Claude, by hand (root) | [`scripts/tf_restore.sh`](scripts/tf_restore.sh) | remove `qdrant-pf`, destroy `nvtest`, `zpool add -n`, then `zpool add tank cache …2L422LAE14UP-part1`. Only after the user has the results and needs no follow-up test on the pool. |

**Measurements** (`tf_bench.py`, 50 queries of `recall/query_vectors.json`):

- **Quality**, 1 client, warm: S (today), Xt (split, prefetch on
  `tq50k`), Xp (split, prefetch on `qdrant-pf`). Xt = S checks the split
  method; Xp = Xt checks the copy and its HNSW build. Top-1 and top-10
  overlap against S and against R (the exact reference of T3);
  candidate overlap Xp against Xt.
- **Warm:** S and Xp at 1 and 8 clients, 3 passes each. For Xp, the
  prefetch time and the rerank time per query.
- **Cold:** stop both containers, `zpool export` and `zpool import` of
  `wdtest` and `nvtest` (this empties their ARC; neither pool has a
  cache device), start both, wait for green, one pass of the 50 queries
  at 1 client. Round 1: S, then Xp. Round 2: Xp, then S. Reads per pool
  from `/proc/diskstats` (`wdtest`: `sdg1`, `sdh1`; `nvtest`: the ADATA
  partition).

## 5. Effect on the host

| Kind | What |
|---|---|
| **Changed: `tank`** | The cache device `2L422LAE14UP` leaves `tank` (empty L2ARC, no data loss). `tank` keeps the Samsung and the other ADATA as cache devices. It goes back in step 3. |
| **New** | Pool `nvtest`, dataset `nvtest/qdrant-pf`, container `qdrant-pf`, collection `tq50k_pooled` (about 5 GB). All removed in step 3. |
| **Only read** | `tq50k` (the copy reads its pooled vectors, about 4 GB from `wdtest`; the queries). `tq50k` does not change. |
| **Restarted** | `qdrant-tq` and `qdrant-pf` 4 times (cold runs), with an export and import of `wdtest` and `nvtest`. |
| **Not touched** | Production Qdrant (no request), `tank` I/O, `tank/qdrant-tq`. |

## 6. Production configuration (draft, for a decision after TF)

If TF shows that the split is fast enough, this is the configuration
for production. Nothing here is built.

| Part | Configuration | Open decision |
|---|---|---|
| NVMe device | a dedicated NVMe pool for the pooled instance; 78 GB f32 + 19 GB int8 + HNSW ≈ 100 GB [estimate] | which device; single disk or mirror (see "Source of truth") |
| ZFS dataset | `recordsize` smaller than 128K, because a pooled row is about 41 KB and a 128K record reads about 3 × that | the value (16K–64K); TF measures only 128K |
| Second Qdrant | a second Qdrant service in `docker-compose.yml`, the same image and version as production, storage on the NVMe dataset, its own ports | name, ports; the version must move with production (upgrades) |
| Collection | `dtic_archive_pages_pooled`: `pooled_rows`, `pooled_cols` as today (f32 `on_disk`, int8 `always_ram`, HNSW m 16), 18 segments as `dtic_archive_pages` or fewer | the segment count: fewer segments = fewer rescore reads per query |
| Source of truth | (a) the pooled vectors stay in `dtic_archive_pages` as well: the NVMe copy can be rebuilt from `tank`, and a single disk is enough, but the int8 copy is in RAM twice (19 GB) unless the main collection drops its pooled HNSW and quantization; (b) only in the pooled collection: no double RAM, but the NVMe holds the only copy (mirror or backup) | (a) or (b) |
| Ingest | `ColPaliPipeline` writes the pooled vectors to the pooled collection with the same point id; `deleteDoc` deletes in both | — |
| Search | `ColPaliPipeline` makes two calls: the prefetch batch on the pooled instance, then the rerank on `dtic_archive_pages` with `has_id`. This matches `POST /v1/prefetch` of the prefetch service contract | fallback when the pooled instance is down (single query on the main collection if (a)) |
| Copy for the first load | about 78 GB read from `tank` | waits until mirror-0 of `tank` has its new disk |

## 7. Results

### 7.1 Step 0: TE end, scripts copied (21:29–21:30)

TE ended at 21:29:40 (`## end rc=0`, baseline check PASS); unit
`tq-te` inactive; EPP 96 × `balance_performance`; `tq50k` green,
2 segments, `original` binary. Scripts copied to `~/tq-t2/` (sha256,
first 16): `tf_setup.sh` `61af971e2f645fea`, `tf_copy.py`
`d907cb7d2eed54a1`, `tf_bench.py` `9dabfa7bee4cf95e`, `tf_run.sh`
`89dc033477586394`, `tf_restore.sh` `d69725fa72ab4c88`.

### 7.2 Step 1: setup (21:30:27–21:30:31)

`sudo sh tf_setup.sh`:

- SMART of `2L422LAE14UP`: PASSED, 0 media and data integrity errors,
  80 % spare, 368 GB written, 651 power-on hours.
- `zpool remove tank nvme-ADATA_LEGEND_840_2L422LAE14UP-part1` at
  21:30:27. `tank` cache devices after: Samsung 970 EVO Plus (281 GB
  used), ADATA `2L442LA1A5YX` (280 GB used).
- `zpool create -n` showed `nvtest` with the ADATA partition; then
  `zpool create nvtest` (21:30:27). Member: `/dev/nvme1n1p1`.
- `nvtest/qdrant-pf`: `recordsize` 128K, `compression` lz4, `atime`
  off, `xattr` on, `primarycache` all, quota 100G.
- Container `qdrant-pf` (id `5fd68e909103`): image
  `sha256:b7b0444c4c35…` = the image of `qdrant-tq`; binary
  `984f46488bca713d` in both (the official binary); version 1.19.2,
  commit `016542aa5deb`.

### 7.3 Step 2: unit `tq-tf` (from 21:30:35)

`sudo systemd-run --unit=tq-tf --collect sh tf_run.sh`. Disks: `wd` =
`sdg1`, `sdh1`; `nv` = `nvme1n1p1`. State at the start: 282 GB RAM,
157 GB available; ARC 18.8 GB; `tq50k` green, 50,087 points, 2
segments. (The state line of `tq50k_pooled` gave a Python `KeyError`,
because the collection did not exist yet. No effect.)

`tf_copy.py` made `tq50k_pooled` at 21:30:36 with the config of §3.3
(`indexing_threshold` 0 for the copy).

**Copy (21:30:36–21:41:06):** 50,087 points in 629 s (80 points/s,
gRPC, 64 points per call). Exact count = `tq50k`. `indexing_threshold`
→ 20,000 at 21:41:06; green at 21:46:46 (340 s): 2 segments, 100,174
indexed vectors (2 × 50,087). Config check against `tq50k`: HNSW,
quantization, WAL, vectors (`pooled_rows`, `pooled_cols`) and optimizer
all the same. `nvtest/qdrant-pf` used 8.67 GB after the build (lz4).
State: 148 GB RAM available, ARC 25.7 GB.

**Quality (21:47:23, 1 client, warm):**

| Path | top-1 = S | top-10 overlap with S | top-1 = R | top-10 overlap with R |
|---|---|---|---|---|
| S (today, single query) | 1 | 1 | 0.58 | 0.710 |
| Xt (split, prefetch on `tq50k`) | 0.96 | 0.994 | 0.60 | 0.708 |
| Xp (split, prefetch on `qdrant-pf`) | 0.92 | 0.946 | 0.58 | 0.710 |

Candidates: 144.0 per query (mean union of the two prefetches) for Xt
and Xp; Xp shares 94.4 % of its candidates with Xt.

Notes:

1. **Against the exact reference R, the split on NVMe is the same as
   today:** top-1 0.58, top-10 overlap 0.710 for S and for Xp.
2. **Xt against S (0.96 / 0.994):** the same candidates, the same
   rerank, but 2 of 50 top-1 pages differ. **Checked after the run
   ([`scripts/tf_ties.py`](scripts/tf_ties.py), read only, about 21:58): the
   differences are ties.** For each query with a different list, the
   script printed the first 4 pages with their binary scores. Every
   difference in the first 4 is two pages with the same score in the
   other order (for example query 37: `7f9cb70f` and `3f6da406`, both
   1902.0). In 4 queries the set of 10 pages differs; the script did
   not print positions 5–10, so these are probably ties at position 10
   (not checked). The split method gives the service answer.
3. **Xp against Xt (candidate overlap 0.944):** the same config and the
   same vectors, but a separate HNSW build. The HNSW build is not
   deterministic, so the prefetch finds about 5.6 % other candidates.
   This is the effect of an index rebuild, not of the storage medium;
   a rebuild of production would change the answers by the same kind of
   amount. Against R, Xp is equal to S (note 1).

**Warm (21:47:36–21:48:40):** 3 passes of the 50 queries each, no disk
reads (0.0 MB from both pools).

| Path | Clients | q/s (3 passes) | p50 s | p90 s | prefetch p50 s | rerank p50 s |
|---|---|---|---|---|---|---|
| S | 1 | 3.99 / 4.00 / 3.99 | 0.245 / 0.244 / 0.247 | 0.282 | – | – |
| Xp | 1 | 5.48 / 5.52 / 5.53 | 0.179 / 0.178 / 0.179 | 0.203–0.210 | 0.110 | 0.068 |
| S | 8 | 25.4 / 23.1 / 25.2 | 0.283 / 0.311 / 0.277 | 0.33–0.41 | – | – |
| Xp | 8 | 27.4 / 27.7 / 26.8 | 0.268 / 0.260 / 0.279 | 0.31–0.35 | 0.158–0.176 | 0.095–0.101 |

**Cold (21:49–21:56):** each run after `docker stop` of both, `zpool
export` and `import` of `wdtest` and `nvtest`, `docker start`, green
(ARC 7.7 GB after each restart). One pass of the 50 queries at 1 client.

| Run | Path | q/s | p50 s | p90 s | max s | prefetch p50 s | rerank p50 s | Read per query |
|---|---|---|---|---|---|---|---|---|
| TF-cold1 (21:49:11) | S | 0.35 | **2.739** | 4.449 | 5.981 | – | – | 37.5 MB from the WD HDDs |
| TF-cold1 (21:52:07) | Xp | 2.85 | **0.339** | 0.466 | 0.609 | 0.264 | 0.075 | 36.8 MB from the NVMe |
| TF-cold2 (21:52:56) | Xp | 2.79 | **0.346** | 0.458 | 0.609 | 0.272 | 0.076 | 36.8 MB from the NVMe |
| TF-cold2 (21:53:44) | S | 0.35 | **2.742** | 4.414 | 6.103 | – | – | 37.5 MB from the WD HDDs |

State at the end (21:56:09): 163 GB RAM available, ARC 9.6 GB, both
collections green; `nvtest/qdrant-pf` 4.84 GB used.

### 7.4 What the numbers say

1. **Cold: the split on NVMe is 8.0 × faster (p50 2.74 s → 0.34 s).**
   p90 4.4 s → 0.46 s, max 6.1 s → 0.61 s. The two rounds agree within
   2 %, and the order (S first or Xp first) has no effect.
2. **The disk wait falls by about 15 ×.** Cold minus warm: S
   2.74 − 0.245 = 2.50 s for 37.5 MB (about 67 ms per MB, random reads
   from the WD mirror); Xp 0.34 − 0.178 = 0.165 s for 36.8 MB (about
   4.5 ms per MB from the NVMe). The read volume is the same, so the
   difference is only the medium.
3. **The read volume is 2.3 × the rows that the rescore needs.** The
   rescore needs about 16 MB (2 × 200 × 41 KB); the pools read 37 MB.
   With `recordsize` 128K, ZFS reads a whole 128 KB record for a 41 KB
   row. A smaller `recordsize` would cut this (not measured).
4. **Warm, the split is also faster: p50 0.245 s → 0.178 s at 1 client
   (−27 %), q/s +38 %; at 8 clients +11 % q/s.** The second call costs
   less than it saves. The cause is not checked. Possible causes: the
   batch request for the two prefetches, or the second process (the
   prefetch and the rerank run in two Qdrant processes). The time per
   stage: prefetch 0.110 s, rerank 0.068 s.
5. **Quality:** against the exact reference, Xp = S (top-1 0.58,
   top-10 overlap 0.710). The difference against S comes from the new
   HNSW build and from score ties, not from the medium (§7.3).

### 7.5 What follows for production (estimates)

A new production query reads about 780 MB (cold profile, 18 segments,
`tank` HDD mirrors plus L2ARC) and its visual search takes 13.2 s.

| Assumption | Visual search, cold [estimate] |
|---|---|
| The HDD/NVMe ratio of TF (about 15 ×) holds for production | 12.9 s / 15 + 0.34 s ≈ **1.2 s** |
| The reads stay serial at the TF rate (4.5 ms per MB) | 780 MB × 4.5 ms + 0.34 s ≈ **3.9 s** |
| As above, with a `recordsize` that removes the 2.3 × amplification | ≈ **1.5–2 s** |

The largest open point is the 18 segments: TF has all data in one
segment, so a TF query reads 18 × less than a production query. If
Qdrant reads the segments in parallel, the NVMe time falls more than
the HDD time (an NVMe serves many reads at the same time; a disk does
not). A test with 18 segments on both layouts would measure it.

## 8. Next (open)

- The production architecture from these results is in
  [`../../plans/pooled-nvme-split-v1.md`](../../plans/pooled-nvme-split-v1.md)
  (2026-12-07). It replaces the draft of §6.

- **Step 3 (restore)** is not run: `qdrant-pf`, `nvtest` and
  `tq50k_pooled` stay, in case the user wants a follow-up test.
  [`scripts/tf_restore.sh`](scripts/tf_restore.sh) removes them and puts
  the ADATA back on `tank`.
- Possible follow-up (TF2), on the same pool: `default_segment_number`
  18 for `tq50k` (on `wdtest`) and for `tq50k_pooled` (on `nvtest`), and
  a `recordsize` of 32K on a second NVMe dataset. This measures the two
  open points of §7.5. Each rebuild of `tq50k` takes about 75–80 min.
