# Architecture: pooled vectors on NVMe, split visual query (v1)

Status: draft architecture for review, 2026-12-07. Nothing is built.
The design comes from test TF
([`../runs/turboquant-vnni/tf-pooled-nvme.md`](../runs/turboquant-vnni/tf-pooled-nvme.md),
2026-12-06). The hardware for production is not in the C240 yet (riser 2
and NVMe drives, §7).

**Decision 2026-12-07 (user): the pooled instance uses XFS on an mdadm
RAID 1 mirror of the two NVMe drives, not ZFS** (§7.1). Evidence: TP2
([`../runs/turboquant-vnni/tp2-storage-levers.md`](../runs/turboquant-vnni/tp2-storage-levers.md)).

**Decision recorded 2026-12-08 (user): the `original` rerank uses
TurboQuant bits2 with the gated MaxSim patch (`optg`), not binary.** The
user accepts the lower AVX-512 clock (license 2, TC). Evidence: T4
(top-1 against f32 0.76, binary 0.60), TB/TD (`optg` K3 +31–44 %). The
diagram and §3.1 below still show the binary rerank. Open for this plan:
bits2 in RAM (+47 GB) or on disk with NVMe cache (T4b), and how the
patched build is built and kept up to date.

**Legend for numbers.** **[measured]** = measured on our hosts.
**[estimate]** = a calculation or a judgement, not a measurement.

## 1. Problem

A cold production search on `dtic_archive` takes about 17 s. The visual
search is 13.2 s of that time [measured]. It reads about 780 MB: 544 MB
from the `tank` HDD mirrors and 236 MB from the L2ARC [measured].

Most of these reads are the f32 rescore of the prefetch. The prefetch
walks the int8 copy of `pooled_rows` and `pooled_cols` in RAM. Then it
rescores 2 × the `limit` candidates (oversampling 2.0) with the f32
pooled vectors, which are on `tank`. One f32 pooled vector is about
41 KB per page. Each prefetch rescores in each of the 18 segments.

The rescore is necessary. Without the oversampling and the f32 rescore,
top-1 falls to 0.94 against the service answer [measured, R530]. Thus
the fix is a faster medium for the f32 pooled vectors, not fewer reads.

## 2. Why a second Qdrant instance

Qdrant 1.19.2 has one storage path per instance. A named vector can be
in RAM or on disk (`on_disk`), but all vectors of all collections are
on the same storage path. There is no setting that puts one named
vector on a different device.

The f32 pooled vectors are 78 GB. The f32 `original` vectors are about
2 TB [estimate] and stay on `tank`. Thus the pooled vectors go to a
separate collection in a second Qdrant instance, whose storage path is
on NVMe. The two collections use the same point ids.

## 3. Architecture

```mermaid
flowchart LR
    subgraph APP["pdf-rag-http (Quarkus)"]
        FE["FusionEngine"]
        CP["ColPaliPipeline"]
        CK["ChunkPipeline<br/>text side, unchanged"]
        FE --> CK
        FE --> CP
    end

    SC["ColPali sidecar pool<br/>colpali-lb"]
    CP -- "1. embed_query" --> SC

    subgraph PF["qdrant-pooled (new, 2nd instance)"]
        PFC["dtic_archive_pages_pooled<br/>pooled_rows, pooled_cols<br/>HNSW m 16<br/>int8 always_ram 19 GB<br/>payload: doc_id, filename, page_number"]
    end

    subgraph MQ["qdrant (production, unchanged instance)"]
        MQC["dtic_archive_pages<br/>original: binary always_ram 62 GB<br/>page payload"]
        TXT["dtic_archive<br/>text chunks"]
    end

    subgraph NV["NVMe pool, riser 2 (new)"]
        NVD[("f32 pooled_rows + pooled_cols<br/>78 GB, XFS on mdadm RAID 1<br/>read_ahead_kb 64")]
    end

    subgraph TK["tank (HDD mirrors + L2ARC)"]
        TKD[("f32 original, about 2 TB<br/>not read by queries")]
        TKP[("f32 pooled, 78 GB<br/>only in option a")]
    end

    CP -- "2. prefetch batch<br/>rows + cols, rs2" --> PFC
    PFC -- "f32 rescore reads" --> NVD
    PFC -- "candidate ids" --> CP
    CP -- "3. rerank original<br/>has_id(candidates)" --> MQC
    MQC -.-> TKD
    MQC -.-> TKP
    CK --> TXT
```

Solid arrows are on the query path. Dotted arrows are storage that a
query does not read: the rerank uses `rescore: false`, so it reads
only the binary `original` in RAM.

### 3.1 Data placement

| Data | Instance and collection | Medium | Size | Read by a query |
|---|---|---|---|---|
| int8 `pooled_rows` + `pooled_cols` | `qdrant-pooled` / `dtic_archive_pages_pooled` | RAM (`always_ram`) | about 19 GB | yes: the HNSW walk of the prefetch |
| HNSW graphs of the pooled vectors | `qdrant-pooled` | RAM (mmap of the NVMe files) | a few GB [estimate] | yes: the HNSW walk |
| f32 `pooled_rows` + `pooled_cols` | `qdrant-pooled` | **NVMe** | 78 GB | yes: the rescore (about 41 KB per candidate) |
| filter payload `doc_id`, `filename`, `page_number` | `qdrant-pooled` | NVMe, indexed | small [estimate] | only with a filter (§4.2) |
| binary `original` | `qdrant` / `dtic_archive_pages` | RAM (`always_ram`) | about 62 GB | yes: the rerank |
| f32 `original` | `qdrant` / `dtic_archive_pages` | `tank` | about 2 TB [estimate] | no |
| page payload | `qdrant` / `dtic_archive_pages` | `tank` | — | yes: the result of the rerank |
| text chunks | `qdrant` / `dtic_archive` | `tank` | — | yes: the text side, unchanged |

NVMe space: 78 GB f32 + 19 GB int8 files + HNSW ≈ 100 GB [estimate].

## 4. Query path

```mermaid
sequenceDiagram
    autonumber
    participant FE as FusionEngine
    participant CP as ColPaliPipeline
    participant SC as colpali-lb (sidecar)
    participant PF as qdrant-pooled (NVMe)
    participant MQ as qdrant (tank)

    FE->>CP: searchPages(kb, query, topK, filter)
    CP->>SC: POST /embed_query
    SC-->>CP: query multivector (n × 320)
    CP->>PF: POST /collections/dtic_archive_pages_pooled/points/query/batch<br/>pooled_rows + pooled_cols, limit topK × 10,<br/>hnsw_ef 128, rescore true, oversampling 2.0
    Note over PF: int8 HNSW walk in RAM,<br/>then f32 rescore from NVMe
    PF-->>CP: 2 lists of point ids
    CP->>CP: union of the ids (about 144 for 2 × 100)
    CP->>MQ: POST /collections/dtic_archive_pages/points/query<br/>using original, filter has_id(union),<br/>limit topK, rescore false
    Note over MQ: binary MaxSim in RAM,<br/>no disk reads
    MQ-->>CP: topK pages with payload
    CP-->>FE: page hits, then fusion with the text side
```

### 4.1 The two requests

| Step | Instance | Request |
|---|---|---|
| prefetch | `qdrant-pooled` | `POST /collections/dtic_archive_pages_pooled/points/query/batch`, two searches: `using` `pooled_rows` and `pooled_cols`, `limit` = topK × `prefetch-multiplier`, `params` `{"hnsw_ef": 128, "quantization": {"rescore": true, "oversampling": 2.0}}` |
| rerank | `qdrant` | `POST /collections/dtic_archive_pages/points/query`, `using` `original`, `filter` `{"must": [{"has_id": [<union>]}]}`, `limit` topK, `params` `{"quantization": {"rescore": false}}`, `with_payload` as today |

The prefetch parameters are the production values (`hnsw_ef` 128,
oversampling 2.0, f32 rescore). Do not remove the oversampling.

This is the same call shape as `POST /v1/prefetch` of the
[prefetch service contract](../accelerators/prefetch-service-contract.md):
ids are Qdrant point ids, and the caller reranks by `has_id`. The
pooled instance is one more prefetch engine for that contract.

### 4.2 Search filters

`searchPages` takes an optional filter (`req.filter()`). Today Qdrant
applies the top-level filter to each prefetch and to the rerank. In the
split query, the prefetch runs on `qdrant-pooled`. If that collection
has no payload, the filter applies only to the rerank. Then the
prefetch fills its `limit` with pages that the filter removes, and the
search can return fewer than topK pages.

Thus `dtic_archive_pages_pooled` holds the three indexed payload fields
of the pages collection (`doc_id` keyword, `filename` keyword,
`page_number` integer). The prefetch sends the filter. The rerank sends
the filter and `has_id`. A filter on any other field needs the
fallback (§6).

## 5. Ingest and delete

| Operation | Today | With the split |
|---|---|---|
| upsert a page | one multivector upsert to `dtic_archive_pages`: `original`, `pooled_rows`, `pooled_cols`, payload | upsert `original` + payload to `dtic_archive_pages`; upsert `pooled_rows`, `pooled_cols` + the 3 filter fields to `dtic_archive_pages_pooled`, the same point id (`UuidV5.forPage`). In option (a) the main upsert also keeps the pooled vectors. |
| batch size | `ingest.qdrant.multivector-upsert-batch-size` (8) | the same limit for both calls; a pooled point is about 82 KB f32, far below the 32 MB request cap |
| `deleteDoc` | delete by `doc_id` in `dtic_archive_pages` | delete by `doc_id` in both collections, under the same per-doc lock |
| visual capability flag | `<kb>_pages` exists | unchanged; `<kb>_pages_pooled` is created together with `<kb>_pages` |

Order of the two upserts: the pooled collection last. A page is then
not a prefetch candidate before its `original` is in the main
collection. A failure between the two upserts leaves a page that the
prefetch cannot find; the queue retry writes both again (upsert is
idempotent).

## 6. Failure and fallback

| Event | Behavior |
|---|---|
| `qdrant-pooled` down or timeout | option (a): single query on `dtic_archive_pages`, as today (slow but correct), with a warning in the response. Option (b): visual side fails; the search degrades to `text_only_fallback`, as for a sidecar failure. |
| the two collections differ in point count | a check at startup and after each bulk load: exact count of both; a difference is a warning |
| Qdrant upgrade | both instances move to the same version together (`QDRANT_VERSION` in the compose file) |
| NVMe device fails | the mdadm mirror keeps the data; replace the drive (`mdadm --replace`). If both fail: option (a), rebuild the pooled collection from `tank`; option (b), restore from a Qdrant snapshot, without it the pooled vectors are lost. |
| silent data corruption on one NVMe | XFS and mdadm do not detect it in file data (ZFS did). A flipped bit changes a rescore score; the result is a slightly wrong ranking, no error. Monthly mdadm `check` with an alarm on `mismatch_cnt`; on a mismatch, rebuild the pooled collection (option a). |

## 7. Hardware

| Item | Requirement | Reason |
|---|---|---|
| Riser 2 | `UCSC-PCI-2A-240M5` (or `HX-PCI-2A-240M5`, the same riser). Only an M5 riser 2 fits the riser 2 position; a riser 1 does not. | the PROM21 card in slot 3 holds 4 NVMe drives and has no free M.2 position; riser 2 is absent |
| BIOS | link speed of slots 4–6 from Disabled to Auto (CIMC) | the slots are Disabled while riser 2 is absent |
| NVMe drives | 2 drives for a mirror; enterprise class with power-loss protection; not QLC; 400 GB or more is sufficient | a mirror is necessary for option (b) and is recommended for (a) |
| Form factor | HHHL add-in NVMe cards, or passive single M.2 to PCIe x4 adapters with enterprise M.2 22110 drives | the front LFF bays and the 2 rear bays are SAS/SATA only |
| Write load | about 1–2 TB per year [estimate]: the first load (about 100 GB), merges and new ingest | far below the endurance of any enterprise drive |

### 7.1 File system (decided 2026-12-07)

| Item | Value | Reason |
|---|---|---|
| Layout | mdadm RAID 1 of the 2 NVMe drives, write-intent bitmap | redundancy without ZFS |
| File system | XFS (`mkfs.xfs` defaults: crc, reflink) | TP2: XFS and ext4 the same; XFS for reflink copies, online grow, no `fsck` at mount |
| Mount | `noatime` | |
| Read-ahead | `read_ahead_kb` 64 on the md device (128 is also good; never 0), set at boot (udev rule) | TP2: 0 = 374 ms, 64 KiB = 237 ms per segment query cold |
| Qdrant `storage.mmap_advice` | default (`random`); not a lever | the rescore reads through a mapping with a fixed `MADV_SEQUENTIAL` |
| Monitoring | `mdmonitor` e-mail, monthly `check`, alarm on `mismatch_cnt` | XFS has no checksums on file data |
| TRIM | `fstrim.timer` | |

TP2, one segment (`tq50k`), cold mean per query [measured]: ZFS today
346 ms; XFS + 64 KiB 237 ms (−31 %), p90 453 → 274 ms; warm the same
(about 182 ms). Per cold read: about 570 µs on ZFS, about 101 µs on XFS
(drive 94 µs). What ZFS gives and XFS does not: TP2 §6.1. The source
of truth stays on `tank` (ZFS).

Riser 2 slots get their lanes from CPU 2. Confirm the slot widths
against the Cisco C240 M5 spec sheet before the purchase.

## 8. Evidence (TF, `tq50k`, 50,087 pages, 50 queries)

**Cold, 1 client, caches empty** [measured]:

| | Today (S): f32 pooled on HDD | Split (Xp): f32 pooled on NVMe | Change |
|---|---|---|---|
| p50 | 2.74 s | **0.34 s** | 8.0 × |
| p90 | 4.4 s | 0.46 s | 9.6 × |
| max | 6.1 s | 0.61 s | 10 × |
| read per query | 37.5 MB | 36.8 MB | the same |
| disk wait per MB | about 67 ms | about 4.5 ms | 15 × |

**Warm, no disk reads** [measured]: 1 client p50 0.245 s → 0.178 s
(prefetch 0.110 s + rerank 0.068 s), 4.0 → 5.5 q/s; 8 clients 24.6 →
27.3 q/s. The cause of the warm gain is not checked.

**Quality against the exact reference R** [measured]: top-1 0.58 and
top-10 overlap 0.710 for today and for the split. The differences
against today's answers come from the new HNSW build (94.4 % of the
candidates are the same) and from score ties, not from the medium.

**Read amplification** [measured]: the rescore needs about 16 MB per
query; ZFS reads 37 MB (2.3 ×), because `recordsize` 128K reads a
128 KB record for a 41 KB vector.

**TP2 (2026-12-07), one segment, cold** [measured]: XFS + read-ahead
64 KiB 237 ms against ZFS 346 ms per query; 16.3 MB read per query;
ZFS `recordsize` 64K/32K gave only −10 ms.

**TF2 (2026-12-07), 18 data segments, XFS + read-ahead 64 KiB**
[measured] ([TF2](../runs/turboquant-vnni/tf2-segments.md)):

| Cold, 1 client | 1 segment | 18 segments |
|---|---|---|
| Split (Xp), queries 1–10 of a pass | 0.27 s | **0.19 s** |
| Split (Xp), pass mean | 0.238 s | 0.139 s |
| Today (S, HDD), queries 1–10 | 4.3 s | 9.9 s |
| Split, read per query (NVMe) | 16.7 MB, 263 reads | 68.8 MB, 1,292 reads |

- Qdrant searches the segments in parallel, and the NVMe serves the
  reads in parallel; the HDDs cannot. 18 segments read 4.1 × the rows
  of 1 segment, not 18 × (probabilistic sampling per segment).
- Warm, 1 client: split 0.112 s, today 0.126 s with 18 segments; 8
  clients 32–40 against 26–29 q/s.
- Quality against R: 18 segments top-1 0.60, top-10 overlap 0.728
  (1 segment: 0.58, 0.710).
- The test collection is small (4.1 GB f32 pooled), so the cache fills
  during a pass; queries 1–10 are the better model for production.

## 9. Production estimate

| Assumption | Visual search, cold [estimate] |
|---|---|
| today | 13.2 s [measured] |
| the HDD/NVMe ratio of TF (15 ×) holds | about 1.2 s |
| the reads stay serial at 4.5 ms per MB | about 3.9 s |
| as above, with a `recordsize` that removes the 2.3 × amplification | about 1.5–2 s |
| XFS + read-ahead 64 KiB, 18 segments (TF2 queries 1–10: 0.19 s; production segments are about 19 × larger, so the int8 walks are longer) | **about 0.25–0.4 s** (assumes free cores) |

TF2 answered the segment question: the segments are searched in
parallel, the read volume grows only 4.1 × for 18 segments, and the
NVMe serves the reads in parallel. The remaining unknown is the CPU of
the int8 walk on production-size segments under load (many clients).

## 10. Open decisions

| Decision | Options | Effect |
|---|---|---|
| Source of truth | (a) the pooled vectors stay in `dtic_archive_pages` too; (b) only in `dtic_archive_pages_pooled` | (a): rebuild from `tank`, fallback to today's query, single NVMe possible; the int8 copy is in RAM twice (+19 GB) unless the main collection drops its pooled int8 and HNSW, and then the fallback is slow. (b): no extra RAM, but the NVMe holds the only copy: mirror or snapshot necessary, and no fallback. |
| ~~`recordsize`~~ | decided 2026-12-07: XFS on mdadm, not ZFS (§7.1) | TP2 |
| Segment count of the pooled collection | 18 as the main collection, or fewer | TF2: 18 segments read 4.1 × more but are faster cold and warm (parallel search); keep 18 unless a load test shows CPU limits |
| Names and ports | service `qdrant-pooled`, ports to choose | compose and config keys |

## 11. Steps to production

1. ~~**TF2**~~ done 2026-12-07: 18 segments, split cold 0.19 s
   (queries 1–10), production estimate 0.25–0.4 s (§8, §9).
2. **Restore:** `tf_restore.sh` gives the ADATA back to `tank` as L2ARC.
3. **Hardware:** riser 2, BIOS slots 4–6 Auto, 2 NVMe drives, mdadm
   RAID 1 + XFS (§7.1). `xfsprogs` is installed on the C240 (2026-12-07).
4. **`tank` repair:** mirror-0 gets its new disk. The first load reads
   78 GB from `tank` and waits for this step.
5. **Code plan:** a separate plan for `ColPaliPipeline` (two calls,
   filters, fallback), `QdrantClient` (batch query), ingest and delete in
   two collections, config keys, compose service. The user reviews it
   before any code.
6. **Load and check:** copy the pooled vectors, build HNSW, exact count
   check, quality check against R, cold and warm measurements on the
   production collection.
