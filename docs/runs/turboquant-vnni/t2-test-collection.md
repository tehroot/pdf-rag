# T2: build the test collection (2026-12-02)

Plan section: "T2: build the test collection" in
[`../../plans/turboquant-vnni-test-v1.md`](../../plans/turboquant-vnni-test-v1.md).
Host: C240 `vector-store`, `10.40.0.167`, through the jump host
`root@10.30.0.1`. Claude ran all commands; the sudo commands used the
password file on the Mac, as in T1. The user approved T2 and the 84 GB
on `tank` (open question #4) on 2026-12-02.

State: **part 1 done** (plan steps 1–4: the collection is built and
checked; C1–C3 pass). Part 2 (plan steps 5–7: G1 and the two PATCH
round trips) is not started.

## 1. Purpose

All later phases (T3, T4, T5) measure a collection, and they must not
touch production. T2 makes that collection: a copy of about 50,000
pages of `dtic_archive_pages`, in a second Qdrant instance, with the
production config. One test segment holds about the same number of
pages as one production segment (934,834 ÷ 18 ≈ 51,935), so a query on
it does about the work of one production segment.

## 2. Effect on the host

| Kind | What |
|---|---|
| **Created** | ZFS dataset `tank/qdrant-tq` (quota 250G). Container `qdrant-tq` (image `qdrant/qdrant:v1.19.2`, the same digest as production), REST `127.0.0.1:6343`, gRPC `127.0.0.1:6344`, restart policy `no`. Collection `tq50k` in it. `~/tq-t2/` (scripts, `t2_docs.json`, `t2_copy.done`, `t2_verify.json`, `results-2026-12-02/t2.log`). |
| **Changed** | Nothing in production. |
| **Only read** | Production `dtic_archive_pages`: one facet call, then `scroll` of the 660 selected documents, about 84 GB of vectors from the `tank` disks. |
| **Load** | 4 copy processes and production Qdrant for the read; `qdrant-tq` for the write and the build. Production reads its memory-mapped files for the copy; this pushes other files out of the page cache, so production searches are slower after T2 until the cache is warm again. Production had no queries and no ingest jobs (queue: 0 pending). |
| **Firewall** | Not used. The image, the venv and the query files were already on the host. |

Remove all of it: `sudo docker rm -f qdrant-tq`, then
`sudo zfs destroy -r tank/qdrant-tq`, then `rm -rf ~/tq-t2`.

## 3. Concepts

### 3.1 A second Qdrant instance, not a second collection

A second collection in the production instance would share its
process, its memory, its optimizer threads and its WAL. A timing test on
it would include production's background work, and a mistake (a wrong
`PATCH`, a delete) would hit the production instance. A second
container from the same image has its own process and its own dataset.
Both read the same disks and share the CPUs and the page cache; the
plan's timing rules (two windows, a control series) handle that.

### 3.2 The config: the same as production, written the same way

`t2_collection.py` copies the production config. Two values differ:

| Value | Production | `tq50k` | Why |
|---|---|---|---|
| `default_segment_number` | 18 | 1 | one test segment = the work of one production segment |
| `indexing_threshold` | 20,000 | 0 during the copy, then 20,000 | 0 = no HNSW build while the points arrive; one build at the end |
| `max_optimization_threads` | 5 | automatic during the copy, then 5 | no effect with one segment; set equal for a clean comparison |

The quantization keeps the production text `"always_ram": true`, not the
1.19 form `"memory": "pinned"`. Both mean "keep the codes in RAM". But
Qdrant compares the stored config with `!=` (finding F13): a later
`PATCH` "back to the baseline" must write exactly the baseline text, or
it starts a full rebuild. So the baseline is the production text.

### 3.3 Segments, the optimizer and `indexing_threshold`

A collection stores its points in segments. New points go to an
*appendable* segment: plain storage, no HNSW graph. The optimizer later
turns a large appendable segment into an *indexed* segment: it builds
the HNSW graphs and the quantized codes, and makes a new empty
appendable segment for the next writes. `indexing_threshold` is the
size (in KB of vectors) above which it does that; 0 turns indexing off.

So the copy fills one appendable segment fast, with no graph work.
The `PATCH` to 20,000 then starts one build of the whole segment. Its
time is a rebuild sample for Q5. After it, `tq50k` has one indexed data
segment and one empty appendable segment; production has the same
pattern (17 + 1).

### 3.4 Why whole documents, and why a fixed seed

The search service groups and joins by `doc_id`, and a query's best
pages are often near each other in one document. Whole documents keep
that structure; a random sample of single pages would not.
`t2_select.py` sorts the documents by `doc_id`, shuffles them with seed
20261202, and takes them in that order until the sum is at least
50,000 pages. The same corpus and seed give the same list.

### 3.5 How the copy reads and writes

- **`scroll`** reads points in id order with a filter
  (`doc_id = <id>`), 8 points per call, with vectors and payload. It
  does not score anything. It is read-only.
- **`upsert`** writes the same points, with the same ids, to `tq50k`,
  `wait=true`. A repeat writes the same points again, so a restart is
  safe.
- **gRPC, not REST.** 8 pages of `original` are about 12.8 MB as binary
  f32 (8 × 1,251 × 320 × 4 B). As JSON text they are several times
  larger, and Qdrant's REST cap is about 32 MB. The client's gRPC cap is
  4 MB by default; the scripts raise it to 64 MB.
- **8 pages per request:** the multivector batch rule in `CLAUDE.md`.
- **Checkpoint:** one line per finished document in `t2_copy.done`. A
  document with a page count that does not match the selection is not
  written there, so a restart copies it again.

### 3.6 The checks

| ID | Check | Why |
|---|---|---|
| C1 | exact point count = 50,087 | no page lost or added |
| C2 | pages per `doc_id` on `tq50k` = the selection | no document partly copied |
| C3 | 50 random points read from both: same payload, same row count per vector, max \|difference\| ≤ 1e-6 | the values arrived unchanged. Qdrant normalizes `Cosine` vectors at insert; the stored vectors are already normalized, so a second normalization can change a value only in the last bits. 1e-6 allows that and nothing more. |

## 4. Steps

### Step 1: dataset and container (`t2_setup.sh`, root)

```
dataset tank/qdrant-tq made
tank/qdrant-tq  compression     lz4   inherited from tank
tank/qdrant-tq  recordsize      128K  default
tank/qdrant-tq  atime           off   inherited from tank
tank/qdrant-tq  quota           250G  local
tank/qdrant-tq  primarycache    all   default
tank/qdrant-tq  secondarycache  all   default
image production sha256:b7b0444c4c351c970b98e90a6f89c2ee4287c65b44e52b4cb503fa5b2aa927ad
image qdrant-tq  sha256:b7b0444c4c351c970b98e90a6f89c2ee4287c65b44e52b4cb503fa5b2aa927ad
{"title":"qdrant - vector search engine","version":"1.19.2","commit":"016542aa5deb6c66380bb137badf73d54f742bde"}
qdrant-tq ready
```

The dataset properties are the same as `tank/qdrant`.

### Step 2: collection (`t2_collection.py`)

```
--- params: same as production
--- hnsw_config: same as production
--- quantization_config: same as production
--- optimizer_config: DIFFERS
production: {"default_segment_number": 18, ..., "indexing_threshold": 20000, "max_optimization_threads": 5, ...}
tq50k:      {"default_segment_number": 1,  ..., "indexing_threshold": 0,     "max_optimization_threads": null, ...}
```

`max_optimization_threads` was not in the plan. `t2_finish.py` sets it
to 5 with the same `PATCH` as the threshold (section 3.2).

### Step 3: selection (`t2_select.py`)

```
production: 12163 documents, 934834 pages
selected 660 documents, 50087 pages
pages_per_doc: median 42.5, mean 75.9, min 2, max 1765
```

The 12,163 documents are the `doc_id` values of the pages collection
(`CLAUDE.md` gives 12,167 PDFs; the difference was not examined). The
largest document of the corpus (1,765 pages) is in the selection: one
document is 3.5 % of the test pages. This is the result of the random
draw; it was not changed.

### Step 4: dry run (`t2_copy.py --dry-run`)

```
scroll: doc 325a943e-... (16 pages): 8 points, tokens [1251 × 8], original about 12.8 MB f32, 2.11 s
vector names and row counts: {'pooled_cols': 32, 'pooled_rows': 32, 'original': 1251}
upsert of 8 points to tq50k: 0.90 s
```

The payload has 16 fields; all are copied, not only the 3 indexed ones.

### Step 5: copy, build, checks (`t2_run.sh` in unit `tq-t2`)

Started 14:10:57 EST. Before: 282 GB RAM, 119 GB used, 150 GB cache;
ARC 12.7 GB; L2ARC 198 GB with 7.5 M hits; the tank disks had read
21.6 GB since boot.

Full log: [`logs/t2-2026-12-02.log`](logs/t2-2026-12-02.log) (the
`UserWarning` lines removed).

```
15:53:17 end: 660 documents, 50087 pages, 62925223 tokens, 6140 s, 0 mismatches
15:53:18 PATCH indexing_threshold 20000, max_optimization_threads 5 sent
15:53:48 status yellow, optimizer ok, segments 2, indexed vectors 0, points 50087
16:39:49 status green, optimizer ok, segments 2, indexed vectors 150261, points 50087
16:39:49 built: 2791 s from the PATCH
... grpc RESOURCE_EXHAUSTED "Decompressed message larger than max"   (in C3)
```

The copy and the build were correct. Check C3 stopped: it read the 50
sample points in one gRPC call, about 80 MB (50 × 1,256 rows × 1,280 B),
and the client cap is 64 MB. Fix: `t2_finish.py` now reads 8 points per
call, and `--verify-only <build_s>` runs the checks without a new build.
The second run ([`logs/t2-verify-2026-12-02.log`](logs/t2-verify-2026-12-02.log),
[`logs/t2_verify-2026-12-02.json`](logs/t2_verify-2026-12-02.json)):

```
16:41:05 C1 PASS {"count": 50087, "expected": 50087}
16:41:05 C2 PASS {"docs": 660, "expected": 660, "differences": {}}
16:41:05 C3 PASS {"points": 50, "found_src": 50, "found_dst": 50, "payload_equal": true,
                  "rows_equal": true, "max_abs_diff": {"pooled_rows": 0.0, "pooled_cols": 0.0,
                  "original": 1.19e-07}, "zero_rows_in_original": 181}
```

The C3 sample is a new random sample (`sample: random`), not the
sample of the first run.

## 5. Results

### 5.1 The collection

| Item | Value |
|---|---|
| Points | 50,087 pages of 660 documents (C1, C2 pass) |
| `original` rows | 62,925,223, mean 1,256.3 per page |
| Segments | 2: one indexed data segment, one empty appendable segment |
| `indexed_vectors_count` | 150,261 = 3 × 50,087 (all three named vectors) |
| Size on disk | `tank/qdrant-tq` 82.5 GB (quota 250 GB) |
| Values | equal to production: pooled vectors exactly, `original` within 1.19e-7 (C3) |

`1.19e-7` is 2⁻²³, one unit in the last place of an f32 near 1. This is
the second normalization of section 3.6. 181 of about 62,800 sampled
`original` rows are all zero; they come from production as they are
(the copy does not make rows). Their cause was not examined; T2a
must handle a zero row (its norm is 0).

### 5.2 Times

| Phase | Time | Rate |
|---|---|---|
| Copy, 4 workers | 6,140 s (102 min) | 8.2 pages/s, 13 MB/s of `original` f32 |
| Build (PATCH to green) | **2,791 s (46.5 min)** | Q5 rebuild sample: one segment of 50,087 points |
| Checks | about 1 min | |

In the copy, the workers spent 17,594 s in `scroll` (production read)
and 6,525 s in `upsert` (write): 73 % read. The copy speed was set by
the production read from the `tank` disks, not by `qdrant-tq`. The
estimate of 1–2 h from the dry run was correct.

### 5.3 Effect on the host

| Counter | Before (14:10) | After the copy (15:53) | End (16:39) |
|---|---|---|---|
| RAM used / free / cache (GB) | 119 / 16 / 150 | 81 / 3 / 200 | 81 / 86 / 117 |
| **Swap used (GB of 47)** | **0** | **47** | **46** |
| ARC size (GB) | 12.7 | 26.0 | 21.4 |
| L2ARC size (GB) | 198 | 385 | 379 |
| `tank` disks read since boot (GB) | 21.6 | 311.0 | 341.6 |
| `tank` disks written since boot (GB) | 0.4 | 777.7 | 962.0 |

**Swap.** The copy pushed 44 GB of production Qdrant (pid 5750, the
`dtic_archive` container, RSS 149 GB) into swap; `qdrant-tq` has
0.3 GB in swap. Linux chose to swap out anonymous memory (the binary
`original` codes and the int8 pooled codes) to keep the page cache of the
copy, with `vm.swappiness` = 60 (the default). A production search that
touches a swapped page reads it back from the swap device, so production
searches are slower until those pages come back. This is worse than the
page-cache effect that section 2 predicted. See section 7.

**Disk traffic.** The disks read 289 GB for 84 GB of vectors (3.4×) and
wrote 777 GB in the copy and 184 GB in the build. The counters add all
disks: one logical write goes to the two disks of a mirror. Qdrant also
writes each point twice (WAL, then segment). These two facts explain
about 4× of the writes; the cause of the remaining part was not examined
(candidates: partial rewrites of 128K records, ZFS metadata). Swap is
not a candidate: it is an LVM volume on the boot disk, not on `tank`.

### 5.4 Why the swap occurred, and the change to the host

No limit was hit. The production container has no memory limit
(`memory.max`, `memory.high`, `memory.swap.max` all `max`), and
`oom_kill` was 0. The sequence:

1. The copy read 84 GB through production's mmap. On ZFS, mmap data is
   held twice: in the ARC (24 GB cap) and in the Linux page cache.
   `qdrant-tq` wrote 82 GB through the page cache too.
2. The page cache filled RAM: 3 GB free and 200 GB cache at the end of
   the copy. The production container had 124 GB of mapped file pages.
3. Below the free-memory watermark, kswapd frees memory. With
   `vm.swappiness = 60` it can drop page cache or swap out process
   memory, and it takes the pages used least recently.
4. Production had no queries for 1.5 h. Its in-RAM binary and int8 codes
   were idle; the mapped pages of the copy were new. So the kernel
   swapped out 12.3 M pages (47 GB, the full swap device) of Qdrant.
   Only 14,912 pages came back before the fix: nothing searched.
5. Possible contribution, not confirmed: reclaim runs per NUMA node, and
   node 0 had 25 GB free against 63 GB on node 1.

Change (user approval, 2026-12-02):

| Step | Command | Result |
|---|---|---|
| 1 | `/etc/sysctl.d/90-swappiness.conf` with `vm.swappiness = 1`, then `sysctl -p` | live now and after a reboot; the kernel drops page cache first and swaps only in a real shortage |
| 2 | `systemd-run --unit=swap-reload sh -c "swapoff -a && swapon -a"` | 17:13:35 to 17:17:25 (about 4 min, about 200 MB/s); swap 0 used; Qdrant pid 5750 RSS 194 GB, `VmSwap` 0; collection green |

Undo: delete `/etc/sysctl.d/90-swappiness.conf`, then
`sysctl vm.swappiness=60`.

Not done: `memory.swap.max = 0` on the production container. A value
written to the cgroup file is lost when the container restarts; a
persistent limit needs `mem_limit` plus `memswap_limit` in compose,
which is a change to the production stack.

## 5a. Part 2: G1 and the PATCH round trips

Scripts: `t2_g1.py`, `t2_patch.py`, `t2_part2.sh` (unit `tq-t2b`,
started 2026-12-02 20:08:26 EST). Only `qdrant-tq` changes; production
is not read.

### Goal

- **G1** is the correct answer of pooled search: for each query and
  each pooled vector, the exact f32 MaxSim top 100 over all 50,087
  pages. T3 scores each prefetch config by how much of G1 it finds.
- **The PATCH round trips** test the controls that T3 and T4 use: does
  Qdrant accept the PATCH, does the segment really rebuild with the new
  config, and can we return exactly to the baseline? Each rebuild is
  also a Q5 time sample.

### Facts from the v1.19.2 source (read 2026-12-02)

| Item | Fact | Source |
|---|---|---|
| TurboQuant JSON | `{"turbo": {"bits": "bits4", "always_ram": true}}`; `bits` is `bits1`, `bits1_5`, `bits2` or `bits4`; `memory` overrides `always_ram` | `segment/src/types.rs:1081-1120` |
| Per-vector PATCH | replaces the whole quantization config of the vector, no merge | `collection/src/config.rs:611-645` |
| `"Disabled"` | sets the per-vector config to None. None is **not** "no quantization": the optimizer then uses the collection-level config (`.or(global_quantization_config)`). So `"Disabled"` returns a pooled vector to the production form. | `config.rs:640`, `collection/src/optimizers_builder.rs:218-221` |
| Segment config | `GET /telemetry?details_level=4` lists each segment and its quantization config per vector. The appendable segment has the binary config for `original` but none for the int8 pooled vectors: binary and TurboQuant support appendable segments, scalar does not. | `types.rs:1149-1154` (`supports_appendable`) |

### Step 5: G1 (`t2_g1.py`)

Each query: `exact: true` (a full scan, no HNSW) and
`quantization.ignore: true` (f32 scores, no int8 codes).

```
20:08:27 50 queries, tokens per query min 14 max 20, points 50087
20:10:23 G1 done in 116 s
20:10:30 seconds per query {"pooled_rows": {"median": 1.01, "max": 5.93}, "pooled_cols": {"median": 1.07, "max": 6.32}}
20:10:30 R PASS {"pairs": 6, "equal": 6}
20:10:30 M PASS {"scores": 20, "max_abs_diff": 1.14e-06}
20:10:30 full PASS
```

- **R:** the first 3 queries again gave the same ids and scores.
- **M:** for 20 scores (5 queries × 2 vectors × ranks 1 and 100), NumPy
  computed Σᵢ maxⱼ ⟨q̂ᵢ, p̂ⱼ⟩ from the stored vectors. It agrees with
  Qdrant's score within 1.1e-6. So Qdrant's `max_sim` score is exactly
  the formula in [`qdrant-internals.md`](../../components/qdrant-internals.md)
  (M1), with the query tokens normalized.
- One exact query over one segment takes about 1 s (f32 pooled data from
  the page cache). The production ground truth took about 12 s per
  query over 18 segments.

Output: `~/tq-t2/g1.json` (the shape of production's
`ground_truth.json`) and `g1_meta.json`.

### Steps 6 and 7: the PATCH round trips (`t2_patch.py`)

| Step | Vector | PATCH | Purpose |
|---|---|---|---|
| 6a | `pooled_rows` | `{"turbo": {"bits": "bits4", "always_ram": true}}` | the TurboQuant form works on a multivector |
| 6b | `pooled_rows` | `"Disabled"` | back to collection-level int8 |
| 7a | `original` | `{"binary": {"always_ram": true, "query_encoding": "scalar8bits"}}` | F14 live; only one field changes |
| 7b | `original` | `{"binary": {"always_ram": true}}` | exactly the baseline text (F13) |

At the end, `baseline-check` compares the whole config with the config
after part 1.

```
20:10:31 6a-turbo-bits4: PATCH pooled_rows quantization_config {"turbo": {"bits": "bits4", "always_ram": true}}
20:10:31 6a-turbo-bits4: GET now shows pooled_rows quantization_config = {"turbo": {"always_ram": true, "bits": "bits4"}}
```

```
20:10:46 6a-turbo-bits4: 15 s status yellow, optimizer ok, segments 2, indexed vectors 150261
21:12:31 6a-turbo-bits4: 3721 s status green, optimizer ok, segments 2, indexed vectors 150261
21:12:31 6a-turbo-bits4: done, start 15 s, end 3721 s, rebuild True, P PASS: indexed segment pooled_rows = [{"turbo": {"always_ram": true, "bits": "bits4"}}]
## state: after-6a
Mem:  282 total, 107 used, 115 free, 61 cache;  Swap: 47 total, 19 used
production qdrant VmSwap: 19135984 kB
21:12:32 6b-back-int8: PATCH pooled_rows quantization_config "Disabled"
21:12:32 6b-back-int8: GET now shows pooled_rows quantization_config = null
21:12:47 6b-back-int8: 15 s status yellow, optimizer ok, segments 2, indexed vectors 150261
```

**Step 6a result.**
- The TurboQuant form works on a multivector: Qdrant accepted it, and
  the telemetry shows `{"turbo": {"always_ram": true, "bits": "bits4"}}`
  on the indexed segment (check P). F2 is confirmed live.
- The appendable segment also got the TurboQuant config for
  `pooled_rows` (TurboQuant supports appendable segments; int8 does not).
- **Rebuild time: 3,721 s (62 min)**, against 2,791 s (46.5 min) for the
  part 1 build of the same points. The other vectors did not change, so
  the optimizer rebuilt the whole segment, not only `pooled_rows`. Why
  it is 33 % slower was not examined; candidates: the TurboQuant
  encoding, and the HNSW build of `pooled_rows` with the TurboQuant
  scorer (F5).
- **Swap with `vm.swappiness = 1`:** production Qdrant again had 19 GB
  in swap after the rebuild. Swappiness 1 reduced the swap (44 GB in the
  part 1 copy) but did not stop it. The cause was not measured before
  the power cut cleared it.

**Power cut.** A breaker tripped at about 21:40 (the last journal line
of the old boot is 21:39:39), during step 6b. The host came back at
21:47 with a new kernel: `6.12.118+deb13-amd64` (installed by an
automatic update on 2026-12-02 06:44; the old boot ran 6.12.115).

**Recovery.**
- `tank` imported healthy, with all 3 L2ARC devices online.
  `vm.swappiness = 1` survived the reboot.
- Production Qdrant was ready and green at 21:54:40. The exact counts
  were the same as before: `dtic_archive` 2,012,201 and
  `dtic_archive_pages` 934,834.
- **Swap limit (user decision, 2026-12-02):** "keep swap at 0, RAM
  isn't a problem". `memory.swap.max = 0` was written to the cgroup of
  `pdf-rag-qdrant` at 21:52, and `t2_part2_resume.sh` does the same for
  `qdrant-tq`. The kernel can then not swap these containers; it must
  drop page cache instead. The value lives in the cgroup only: a
  container restart resets it to `max`.
- `qdrant-tq` was ready 15 s after `docker start`. Its collection
  config already had the 6b change (`pooled_rows` = null): the PATCH was
  saved before the cut.
- **Status `grey`.** After a restart, Qdrant does not start a pending
  optimization until the next update operation. Collection status
  `grey` means exactly this. An empty `PATCH {"optimizers_config": {}}`
  at 21:55:34 started it (status `yellow` 1 s later). Nothing else ran
  on `qdrant-tq`, so the PATCH cancelled no work. Lesson for T3–T5:
  after a restart, check for `grey` before a timing.

Resume: `t2_patch.py resume` (no PATCH; wait and check P) in
`t2_part2_resume.sh`, unit `tq-t2c`, log `results-2026-12-02/t2c.log`.
The 6b time is a clean rebuild sample from 21:55:34: `end_s` − 29 s.
The state lines now also log free memory per NUMA node and `pswpout`.

**Step 6b result.** `end_s` 2,986 s from the resume start (21:55:05),
so **2,957 s (49 min)** from the trigger. Check P passed: the indexed
segment has `{"scalar": {"type": "int8", "quantile": 0.99, "always_ram":
true}}` for `pooled_rows`, the collection-level config. This is 6 %
slower than the part 1 build (2,791 s) and 21 % faster than 6a.

**Step 7a: stopped by the free-space check.**

```
22:44:51 7a-qenc-8bit: PATCH original quantization_config {"binary": {"always_ram": true, "query_encoding": "scalar8bits"}}
22:44:53 7a-qenc-8bit: GET now shows original quantization_config = {"binary": {"always_ram": true, "query_encoding": "scalar8bits"}}
22:45:08 7a-qenc-8bit: 16 s status red, optimizer error, segments 2, indexed vectors 150261
optimizer_status: {"error": "Service runtime error: Not enough space available for optimization, needed: 164.86 GiB, available: 85.33 GiB"}
```

- **Cause.** At the end of 6b (22:44:51), `tank/qdrant-tq` showed 165 G
  used: the new 6b segment plus the old one. Qdrant had deleted the old
  segment, but ZFS frees the blocks of a deleted file some seconds
  later. The 7a PATCH came 2 s after 6b, inside that time.
- **The check.** Before a rebuild, Qdrant requires free space of about
  2 × the size of the segments to optimize (164.86 GiB for one segment
  of about 82 GiB). With the 250G quota and 82.5G of data, the free
  space is 168 GiB even after ZFS frees all blocks: a margin of 3 GiB.
- **The watch did not stop.** `t2_patch.py` waits for `green` up to
  6 h. The optimizer stays in `error` and does not try again by itself,
  so 7a waited 5 h 13 min. Lesson for T3–T5: stop the watch at
  `optimizer error`.

**Fix (2026-12-03 03:57).**
- `zfs set quota=400G tank/qdrant-tq` (test dataset only; the pool has
  15.1 T free). Free space is now 318 G with the data in place.
- An empty `PATCH {"optimizers_config": {}}` at 03:57:42 made Qdrant
  try the optimization again (as for `grey`, section above).
- `t2_part2_resume2.sh` waits after each step until the dataset is
  below 100G used (ZFS has freed the old segment).

**Step 7a result.** The status was `green` at the next poll, 03:57:56,
so 7a took **14 s or less** after the trigger. Check P passed: the
indexed segment shows `{"binary": {"always_ram": true,
"query_encoding": "scalar8bits"}}` for `original`. F14 is confirmed
live: the per-vector PATCH accepts `query_encoding` on a multivector.
`tank/qdrant-tq` stayed at 82.5G: **no new segment was written.** This
conflicts with F13 (a `query_encoding` change rebuilds every segment).
The cause is not known; see section 7. (The `end_s` of 18,785 s in
`t2_patch.jsonl` includes the 5 h stop and is not a rebuild time.)

**Step 7a: second reading of the source (2026-12-03, during T3).** The
conflict with F13 has a probable explanation. **The rebuild probably
ran during the 5 h "error" period, and the error status hid it.**

1. F13 is correct. `ConfigMismatchOptimizer` calls
   `QuantizationConfig::mismatch_requires_rebuild`, and that function is
   `self != other` (`segment/src/types.rs:1146-1148`). A change of
   `query_encoding` alone starts a rebuild.
2. The builder has no shortcut. `SegmentBuilder::update_quantization`
   calls `QuantizedVectors::create` for each vector
   (`segment_builder.rs:885-942`). It does not reuse the old codes. A
   rebuild in 14 s is not possible.
3. **The optimizer tries again by itself.** The worker loop wakes every
   5 s. When it removes a finished task (also a failed one), it starts
   the optimizers again (`optimization_worker.rs:73-104`). The flag
   `is_optimization_failed` stops only the rest of one launch round
   (`:307-321`), not the next round. So some seconds after 22:45:08,
   after ZFS freed the old 6b segment, a second try passed the
   free-space check and the rebuild ran.
4. **The error status does not clear when a later try succeeds.**
   `report_optimizer_error` writes `optimizer_errors`
   (`optimization_worker.rs:452`). Only a config update sets it back to
   `None` (`local_shard/updaters.rs:138`). The empty PATCH at 03:57:42
   is such an update, so the status became `green` at the next poll.
5. This also explains why `used` was 82.5G at 03:57: the rebuild had
   ended long before, and ZFS had freed the old segment.

Not proven: the container log of that night is gone (the container was
made again in the move to `wdtest`), and the poll shows no change during
a rebuild (the segment count stays at 2, also in T3). T4 measures the
time of a `query_encoding` rebuild directly (O5, O6).

Correction to the "lesson" above: the optimizer does try again. But the
status stays `error`, so a watch that waits for `green` does not end.
The stop at `optimizer error` in `t2_patch.py` is still correct.

**A mistake during the fix.** At 03:58:36 I started unit `tq-t2d` with
`resume 7a`, from a wrong reading of the log: in fact `tq-t2c` had
recorded 7a and had sent the 7b PATCH at 03:57:56. `tq-t2c` and then
`tq-t2d` were stopped (03:58:36 and 03:59:34). `tq-t2d` wrote no
result. A stop of a unit stops only the Python watch; the rebuild in
`qdrant-tq` continues. Unit `tq-t2e` then ran the corrected
`t2_part2_resume2.sh`: resume 7b, then the baseline check. Log:
`results-2026-12-02/t2d.log` (both units append to it).

**Step 7b result.** `end_s` 2,926 s from the resume start (03:59:36),
which is 100 s after the PATCH: **3,026 s (50 min)**. This was a full
rebuild: the dataset grew to more than 105G during the build and
returned to 82.5G after. Check P passed: `original` =
`{"binary": {"always_ram": true}}`.

**Baseline check: PASS** (04:48:21). The config of `tq50k` equals the
config after part 1. Part 2 is complete.

| Step | Change | Rebuild | Time from trigger | Check P |
|---|---|---|---|---|
| part 1 | build after the copy | full | 2,791 s | — |
| 6a | `pooled_rows` → TurboQuant 4 bits | full | 3,721 s | pass |
| 6b | `pooled_rows` → `Disabled` (int8) | full | 2,957 s | pass |
| 7a | `original` + `query_encoding: scalar8bits` | probably full, hidden by the error status (see the second reading) | not measured | pass |
| 7b | `original` → baseline text | full | 3,026 s | pass |

**Swap in part 2 (after the limits).** Production Qdrant stayed at
`VmSwap: 0 kB` through 6b, 7a and 7b. `pswpout` rose from 2 to 709,037
pages (about 2.7 GB) during 6b, then stopped. At 03:57 the swap was in
`colpali-server` (the CPU ColPali sidecar, 2.5 GB), `java` (110 MB) and
`llama-server` (16 MB). These containers have no `memory.swap.max`
limit. Free memory per NUMA node fell to 1–2 GB during the rebuilds:
the page cache filled the rest.

## 6. Corrections to the plan

| Plan text | Correction |
|---|---|
| Step 4: baseline "int8 pooled `pinned`, binary `original` `pinned`" | the baseline uses the production text `always_ram: true` (section 3.2) |
| "Wait for status `green` and one segment" | one indexed data segment plus one empty appendable segment |
| Step 7: `{"binary": {"memory": "pinned", "query_encoding": "scalar8bits"}}` | `{"binary": {"always_ram": true, "query_encoding": "scalar8bits"}}`: only `query_encoding` changes |
| Step 6: "back to int8" | `"Disabled"`, which returns to the collection-level int8 config (not a per-vector int8 config) |

## 7. Open items

- Part 2: done 2026-12-03 (section 5a).
- **7a against F13: closed 2026-12-04 by T4 O5**
  ([t4-original-matrix.md](t4-original-matrix.md) §5.4). A
  `query_encoding` change alone starts a full rebuild (status `yellow`
  after 15 s, `green` after 4,891 s). The queries then use 8 bits: the
  hot kernel is `impl_xor_popcnt_scalar8_sse_u8` (85.7 %), and the
  ties in the top 10 fall from 0.90 to 0.48. F13 holds; the 7a rebuild
  was hidden by the error status, as section 5a (second reading) says.
- **Why 6a is 33 % slower** than the part 1 build: not examined.
- Swap: done 2026-12-02, approved by the user (section 5.4). Open:
  `colpali-server` swaps 2.5 GB; no limit on it without the user's OK.
- `tank/qdrant-tq` quota is now 400G (was 250G).
- Write amplification on `tank` (section 5.3): cause not examined.
- 181 all-zero `original` rows in 50 pages: cause not examined.
