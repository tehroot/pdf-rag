# Qdrant internals: storage, quantization and the query path (v1.19.2)

This document explains how Qdrant v1.19.2 stores, quantizes and searches
vectors. Each section uses `dtic_archive_pages` on `vector-store` as the
example. The facts come from the source at tag `v1.19.2` (commit
`016542aa5deb`), read on 2026-10-19. A reference `path:line` is relative
to `lib/` unless it starts with `src/`.

Related documents:

- [qdrant-segments-and-hnsw.md](qdrant-segments-and-hnsw.md): the
  operational history of this collection (1,150 → 18 segments, int8,
  ZFS). It describes the 1.13.4 file layout; section 4 here has the
  1.19.2 layout.
- [query-path.md](query-path.md): the service request, the cost per
  stage, and the measured speedups.
- [../plans/turboquant-vnni-test-v1.md](../plans/turboquant-vnni-test-v1.md):
  the TurboQuant and VNNI test plan.
- [../runs/turboquant-vnni/README.md](../runs/turboquant-vnni/README.md):
  the measured results of that plan (T0–T4b) and the MaxSim source
  check. Section 7.6 here links the measurements to the source.

## Contents

1. [The object hierarchy](#1-the-object-hierarchy)
2. [The write path](#2-the-write-path)
3. [Segment lifecycle and optimizers](#3-segment-lifecycle-and-optimizers)
4. [Inside a segment](#4-inside-a-segment)
5. [Memory placement](#5-memory-placement)
6. [io_uring](#6-io_uring)
7. [Quantization](#7-quantization)
8. [The query path](#8-the-query-path)
9. [What this means for `dtic_archive_pages`](#9-what-this-means-for-dtic_archive_pages)
10. [Glossary](#10-glossary)
11. [Reading list](#11-reading-list)

---

## 1. The object hierarchy

```mermaid
flowchart TD
    TOC["TableOfContent<br/>all collections of the node"] --> C["Collection<br/>collection/src/collection/mod.rs:69"]
    C --> SH["ShardHolder<br/>shard id → replica set"]
    SH --> RS["ShardReplicaSet<br/>one local slot + remote replicas"]
    RS --> S{"enum Shard"}
    S --> L["LocalShard"]
    S --> P["Proxy / ForwardProxy / QueueProxy<br/>used during shard transfers"]
    S --> D["Dummy<br/>returns errors"]
    RS -.-> R["RemoteShard<br/>gRPC to another peer"]
    L --> WAL["RecoverableWal"]
    L --> UH["UpdateHandler<br/>update worker, flush worker, optimizers"]
    L --> HOLD["SegmentHolder"]
    HOLD --> AS["appendable segments"]
    HOLD --> NS["non-appendable segments"]
```

| Level | Type | Source |
|---|---|---|
| Collection | `Collection { shards_holder, ... }` | `collection/src/collection/mod.rs:69` |
| Shards | `ShardHolder { shards: BTreeMap<ShardId, Arc<ShardReplicaSet>>, ... }` | `collection/src/shards/shard_holder/mod.rs:79` |
| Replica set | `ShardReplicaSet { local, remotes, replica_state, ... }` | `collection/src/shards/replica_set/mod.rs:99` |
| Local slot | `enum Shard { Local, Proxy, ForwardProxy, QueueProxy, Dummy }` | `collection/src/shards/shard.rs:51` |
| Local shard | `LocalShard { segments, wal, update_handler, update_sender, optimizers, ... }` | `collection/src/shards/local_shard/mod.rs:111` |

The proxy variants exist for shard transfers and resharding:

- `ProxyShard` records the ids of the points that change during a transfer
  (up to 10,000, `proxy_shard.rs:51,58`).
- `ForwardProxyShard` sends each update to the local shard and to the
  remote shard (`forward_proxy_shard.rs:108`).
- `QueueProxyShard` replays updates from the WAL to the remote shard
  (`queue_proxy_shard.rs:57-81`).

**What a single node with one shard has.** The default shard number is 1
(`collection/src/config.rs:355`). The replica set gets
`Shard::Local` and no remotes (`replica_set/mod.rs:166-181`). The local
shard makes `wal/`, `segments/` and some appendable segments
(`local_shard/mod.rs:634,673-690`). `vector-store` has this layout: one
shard, 18 large non-appendable segments, and the appendable segments.

## 2. The write path

```mermaid
sequenceDiagram
    participant Cl as Client
    participant API as REST or gRPC handler
    participant TOC as TableOfContent
    participant Col as Collection
    participant LS as LocalShard
    participant W as WAL
    participant UW as Update worker
    participant SH as SegmentHolder
    participant Seg as Appendable segment
    Cl->>API: PUT /collections/c/points
    API->>API: validate, strict mode, dim check
    API->>TOC: update
    TOC->>Col: update_from_client
    Col->>LS: split by shard, update_local
    LS->>W: lock_and_write, op_num = WAL index
    LS->>UW: UpdateSignal::Operation
    Note over LS,Cl: wait=false: ack here (WaitUntil::Wal)
    UW->>W: fsync, only if a caller waits
    UW->>SH: CollectionUpdater::update
    SH->>Seg: upsert into the smallest appendable segment
    UW-->>Cl: wait=true: ack when visible (WaitUntil::Visible)
```

The steps, with the source:

1. **Handler.** REST `upsert_points` (`src/actix/api/update_api.rs:32`) and
   gRPC `PointsService::upsert` (`src/tonic/api/points_api.rs:64`) both call
   `do_upsert_points` (`src/common/update.rs:313`). This function
   validates the request and checks the vector dimensions before the WAL
   write (`:369-379`).
2. **Wait level.** `wait` maps to `WaitUntil`
   (`collection/src/shards/shard_trait.rs:23-65`):

   | `WaitUntil` | When the ack comes | API |
   |---|---|---|
   | `Wal` | after the WAL append | `wait=false` |
   | `Segment` | after the segment applies the operation | gRPC only |
   | `Visible` | when a search can see the change | `wait=true` |

3. **WAL append.** `append_and_dispatch` (`local_shard/shard_ops.rs:105`)
   writes the operation to the WAL. The **operation number is the WAL
   index** (`shard/src/wal.rs:102`). The shard then sends the operation
   to the update worker through a channel of 200 slots
   (`shared_storage_config.rs:16`).
4. **The WAL write does not fsync** (`shard/src/wal.rs:100`). The update
   worker fsyncs the WAL before it applies an operation that a caller
   waits for (`update_workers/update_worker.rs:358`). Thus `wait=true`
   is durable, and `wait=false` is durable only after the next flush.
5. **Apply.** `CollectionUpdater::update`
   (`collection_manager/collection_updater.rs:42`) applies the operation.
   A new point goes to the appendable segment with the smallest vector
   size (`shard/src/segment_holder/mod.rs:714`).

**The WAL.** The crate is in the tree at `lib/wal`. `SerdeWal` encodes
each record as CBOR (`shard/src/wal.rs:20,41`). Each WAL file holds
records of `u64 length + data + padding + CRC32C`
(`wal/src/segment.rs:57-90`). An open file is `open-N`, and a full file
becomes `closed-<start index>`. The defaults are `wal_capacity_mb` 32
and `wal_retain_closed` 1 (`collection/src/config.rs:40-77`).

**Flush.** The flush worker runs every `flush_interval_sec` (default 5,
`config/config.yaml:209`). It flushes the WAL, then flushes the segments
up to the applied operation, then acks the WAL. The ack deletes the
closed WAL files that are no longer necessary
(`update_workers/flush_workers.rs:62-131`). A segment flushes its parts
in this order: id-tracker mappings, vector storages, quantized vectors,
payload index, and id-tracker versions last. The source says: "Once
versions are saved - points are considered persisted"
(`segment/src/segment/entry.rs:529-544`).

**Point versions.** Each point has a version in the id tracker, and each
segment has the last operation number that it applied.
`handle_point_version` skips an operation that is older than the point
(`segment/src/segment/segment_ops.rs:626-656`). After a restart, WAL
replay can therefore apply an operation again with no effect.

**An update to a point in a non-appendable segment** (copy on write,
`segment_holder/mod.rs:1074`):

1. Qdrant selects an appendable segment.
2. It writes the new version of the point there.
3. It marks the old copy deleted in the old segment.
4. It records a flush dependency: the new segment flushes before the old
   one, so a crash cannot lose both copies.

## 3. Segment lifecycle and optimizers

```mermaid
stateDiagram-v2
    [*] --> Appendable: shard opens or a CoW segment is needed
    Appendable --> Appendable: upserts
    Appendable --> Building: indexing optimizer (size >= indexing_threshold)
    Immutable --> Building: merge (too many segments)
    Immutable --> Building: vacuum (deleted > 20 %)
    Immutable --> Building: config mismatch (HNSW, quantization or storage changed)
    Building --> Immutable: swap in the new segment
    Immutable --> Immutable: point updates mark copies deleted
```

### 3.1 The optimizers

The optimizers are in `shard/src/optimizers/`. `build_optimizers`
creates them in this order (`collection/src/optimizers_builder.rs:276`):

| Optimizer | Trigger | Source |
|---|---|---|
| Merge | More segments than `default_segment_number`. It groups the smallest segments while the sum stays below `max_segment_size`. | `merge_optimizer.rs:110` |
| Indexing | A vector storage is at or above `indexing_threshold` and has no index, or the segment has deferred points. | `indexing_optimizer.rs:53,150` |
| Vacuum | The deleted fraction is above `deleted_threshold` (0.2) and the segment has at least `vacuum_min_vector_number` (1,000) vectors. | `vacuum_optimizer.rs:60-110` |
| ConfigMismatch | The HNSW, quantization or storage config of a segment differs from the collection config. It does the largest segments first. | `config_mismatch_optimizer.rs:68,206` |

Units and defaults (`shard/src/optimizers/config.rs:15-19,191-232`):

- `indexing_threshold` and `max_segment_size` are in KB.
- The default indexing threshold is 10,000 KB.
- The default `max_segment_size` is the number of indexing threads ×
  256,000 KB.
- The default `default_segment_number` is the CPU count ÷ 2, clamped to
  2–8. `vector-store` has it set to 18.

A `PATCH` to the quantization config of a vector makes every existing
segment a config mismatch. This is why a quantization change on
production rebuilds all 18 segments.

### 3.2 How an optimization runs

`execute_optimization` (`shard/src/optimize.rs:652`):

1. If no appendable segment is outside the input set, Qdrant creates one
   more, for copy-on-write upserts.
2. It wraps each input segment in a `ProxySegment`. A proxy segment is
   not appendable and refuses upserts
   (`proxy_segment/segment_entry.rs:751,891`). Upserts go to the
   appendable segments. Deletes and index changes to the input segments
   are stored in the proxy (`proxy_segment/mod.rs:29-45`). Searches
   continue on the proxies.
3. It builds the new segment in `<shard>/temp_segments/`
   (`build_new_segment`, `optimize.rs:195`).
4. It applies the stored proxy changes to the new segment, swaps the
   proxies for the new segment, and deduplicates
   (`finish_optimization`, `optimize.rs:415-550`).

**The build order inside `SegmentBuilder::build`**
(`segment/src/segment_constructor/segment_builder.rs:564-830`):

1. Copy the points from the input segments. If a point is in more than
   one segment, keep the newest version.
2. Convert the id tracker to its immutable or disk form (`:613-651`).
3. **Build the quantized vectors** (`update_quantization`, `:655`).
4. Flush the vector storages.
5. Build the payload field indexes (`:698-718`).
6. **Build the HNSW graph** of each dense vector (`:737-798`).
7. Build the sparse indexes, save the state, and rename the directory
   from `temp_segments/` into `segments/<uuid>`.

Step 3 comes before step 6. Thus the HNSW build scores with the
quantized vectors (section 7.6).

A merge holds its whole output in `temp_segments/` until the swap. Thus
`max_optimization_threads × max_segment_size` must stay below the free
space. A `PATCH` to `optimizers_config` cancels the optimizations in
progress. The [segments document](qdrant-segments-and-hnsw.md) section 8
gives the operating rules that follow from this.

**`appendable_quantization`** (a feature flag, default on since 1.16,
`common/common/src/flags.rs:22-25`): appendable segments also get a
quantized copy, but only for binary and TurboQuant
(`segment/src/types.rs:1135-1155`). In 1.16.3 this flag made the empty
appendable segment of `dtic_archive_pages` a config mismatch (upgrade
log, step 3).

## 4. Inside a segment

### 4.1 The parts of a segment

```mermaid
flowchart LR
    SEG["Segment<br/>segment/src/segment/mod.rs:65-106"] --> IDT["id tracker<br/>external id ↔ internal offset<br/>versions, deleted bitmap"]
    SEG --> VD["vector_data: per vector name"]
    VD --> VS["vector storage<br/>the full vectors"]
    VD --> QV["quantized vectors<br/>optional compact copy"]
    VD --> VI["vector index<br/>HNSW graph or plain"]
    SEG --> PS["payload storage<br/>Blobstore (Gridstore)"]
    SEG --> PI["payload index<br/>one field index per indexed key"]
```

Each segment has its own internal offsets 0…N−1. The vector storage, the
quantized copy and the HNSW graph all use these offsets. The id tracker
maps the external point id (a UUID here) to the offset. A segment never
refers to another segment.

### 4.2 Files of one segment in 1.19.2

This layout is for one immutable segment of `dtic_archive_pages`. Some
file names are from the source, not from a listing on the host.

```
/tank/qdrant/collections/dtic_archive_pages/0/      shard 0
  wal/  open-N, closed-<index>, first-index
  segments/<uuid>/
    segment.json, version.info                      config and state
    id_tracker.mappings / .versions / .deleted      immutable tracker (Pinned)
      or id_tracker.i2e / .e2i / .is_uuid / ...     disk tracker (Cold, Cached)
    vector_storage-original/
      vectors/chunk_N.mmap, config.json, status.dat f32 rows, 32 MiB chunks
      offsets/ ...                                  per point: offset, count, capacity
      deleted/ ...
      quantized.config.json, quantized.data,        binary codes and their metadata
      quantized.meta.json, quantized.offsets.data
    vector_storage-pooled_rows/   (same; int8 codes)
    vector_storage-pooled_cols/   (same)
    vector_index-original/        hnsw_config.json  (m = 0: no graph)
    vector_index-pooled_rows/     graph.bin, links_compressed.bin, hnsw_config.json
    vector_index-pooled_cols/     (same)
    payload_storage/              config.json, tracker.dat, page_N.dat, bitmask.dat, gaps.dat
    payload_index/                config.json + one directory per field index
  temp_segments/                  optimizer output in progress
```

Sources: `segment_constructor_base/paths.rs:9-26`,
`vector_storage/chunked_vectors/config.rs:11-16`,
`quantized_vectors/config.rs:10-15`, `hnsw_index/graph_layers.rs:55-68`,
`blobstore/src/config.rs:12-18`.

### 4.3 The id tracker

| Variant | Used for | Files | In RAM |
|---|---|---|---|
| `MutableIdTracker` | appendable segments | `mutable_id_tracker.mappings`, `.versions` (append-only change logs) | the full maps |
| `ImmutableIdTracker` | immutable, `Pinned` (the default) | `id_tracker.mappings`, `.versions`, `.deleted` | the full maps, compressed |
| `DiskIdTracker` | immutable, `Cold` or `Cached` | `id_tracker.i2e`, `.e2i`, `.is_uuid`, `.compact_versions` | only the deleted flags and the versions |

Sources: `segment/src/id_tracker/id_tracker_base/tracker_enum.rs:18-23`,
`format_detection.rs:15-43`, `segment_builder.rs:613-638`.

### 4.4 Vector storage

`VectorStorageEnum` (`segment/src/vector_storage/vector_storage_base.rs:622-673`)
has these groups:

| Group | Variants | Element types |
|---|---|---|
| Dense, single-file mmap (immutable) | `DenseMemmap*` | f32, f16 (`Half`), u8 (`Byte`) |
| Dense, chunked appendable mmap | `DenseAppendableMemmap*` | f32, f16, u8 |
| Dense, io_uring (Linux) | `DenseUring*` | f32, f16, u8 |
| Dense, inline in the HNSW file | `DenseGraphInline*` | f32, f16, u8 |
| `Turbo4` storage | `DenseTurboMemmap`, `DenseTurboGraphInline`, `DenseTurboUring`, `DenseTurboAppendableMemmap`, `MultiDenseTurbo` | 4-bit TurboQuant codes only |
| **Multi-dense** | `MultiDenseAppendableMemmap*`, `MultiDenseVolatile` | f32, f16, u8 |
| Sparse | `SparseMmap` (on Blobstore), `SparseVolatile` | — |

**A multivector always uses the chunked appendable mmap storage, also in
an immutable segment.** The source says "there are no mmap multi vector
storages, appendable only"
(`segment_constructor_base/vector_storage.rs:27-37`). Thus the
single-file mmap, io_uring and graph-inline storages never apply to
`original`, `pooled_rows` or `pooled_cols`.

A multivector point has one offsets entry `{offset, count, capacity}` and
`count` rows in the flat row storage
(`appendable_mmap_multi_dense_vector_storage.rs:38-48,73-96`). The only
comparator is `MaxSim` (`segment/src/types.rs:2095-2098`).

For single dense vectors, the variant depends on the segment
(`shard/src/optimizers/segment_optimizer.rs:244-285`,
`segment_builder.rs:778-796`):

| Segment | Storage type | Variant |
|---|---|---|
| appendable, `Cold` | `ChunkedMmap` | `DenseAppendableMemmap*` |
| appendable, `Cached` | `InRamChunkedMmap` | `DenseAppendableMemmap*`, populated |
| immutable, `Cold` (`on_disk: true`) | `Mmap` | `DenseMemmap*`, or `DenseUring*` with io_uring |
| immutable, `Cached` (`on_disk: false`) | `InRamMmap` | `DenseMemmap*` (one `matrix.dat`), populated |
| immutable, `inline_storage: true` + quantization | `GraphInline` | `DenseGraphInline*` |

**Graph-inline storage** puts the vectors inside the HNSW links file
(`links_comp_vec.bin`). Each point has its full vector once on level 0,
and each link has a quantized copy of the neighbour
(`hnsw_index/graph_links/vectors.rs:1-52`). One read of a node then gives
its links and the vectors of its neighbours. This trades disk space for
fewer random reads. It is not available for multivectors.

### 4.5 Payload storage and Blobstore (Gridstore)

All payload storages wrap a `Blobstore<Payload>` with JSON values
(`segment/src/payload_storage/payload_storage_impl.rs:19-37`). Blobstore
is in `lib/blobstore`. Its mutable mode is Gridstore
(`blobstore/readme.md:23-48`):

- 32 MB preallocated mmap pages (`page_N.dat`).
- 128-byte blocks. A value uses a contiguous run of blocks.
- A bitmask with one bit for each block (`bitmask.dat`), and a summary of
  the free gaps for each region of 8,192 blocks (`gaps.dat`).
- A tracker from point offset to page, block and length (`tracker.dat`).
  The tracker changes in RAM and is persisted at flush.
- An update never overwrites a value in place. LZ4 compresses the values.

Blobstore also holds the mmap sparse vectors and the mutable payload
field indexes. It replaced RocksDB. RocksDB support is fully removed from
1.18.0 (`segment/src/types.rs:4772-4774`).

### 4.6 The payload index and the query planner

The field index types are `Int`, `IntMap`, `Datetime`, `Keyword`,
`Float`, `Geo`, `FullText`, `Bool`, `Uuid`, `UuidMap` and `Null`
(`index/field_index/field_index_base/field_index.rs:28-40`).
`dtic_archive_pages` has payload indexes on `doc_id` and `filename`.

For a filtered search, the segment estimates the filter cardinality
from its field indexes. Then it selects the strategy (section 8.4). A
field with no index gives an unknown estimate: minimum 0, expected half
the points, maximum all points (`read_view/filtering.rs:150-152`).

### 4.7 The HNSW index

| Item | Value | Source |
|---|---|---|
| Defaults | `m` 16, `ef_construct` 100, `full_scan_threshold` 10,000 KB | `config/config.yaml:229-259` |
| Level 0 | `m0 = 2 × m` links for each node | `hnsw_index/config.rs:45-53` |
| `full_scan_threshold` | KB → vectors: `threshold × 1024 ÷ average vector bytes` | `hnsw/hnsw.rs:191-215` |
| Files | `graph.bin` (m, m0, ef_construct, entry points) + one links file | `graph_layers.rs:55-68` |
| Links formats | `links.bin` (plain), `links_compressed.bin` (bit-packed), `links_comp_vec.bin` (with inline vectors) | `hnsw/build.rs:322-336` |
| `m` 0 | no main graph; every search is a plain scan | `hnsw/build.rs:82-85`, `read_view/dispatch.rs:43` |

For a pooled multivector (32 × 320 × 4 B = 40,960 B per point) the
threshold is about 250 points. A segment of 52,000 points therefore uses
its graph.

`m` 0 on `original` is a deliberate choice for a rerank-only vector: no
graph, no build cost. `payload_m` must also be unset, or Qdrant builds
payload subgraphs and the graph is not "disabled" (`dispatch.rs:43`).

## 5. Memory placement

1.19 replaces `on_disk`, `always_ram` and `on_disk_payload` with one
setting, `memory` (`segment/src/types.rs:1878-1891`):

| `memory` | Meaning | How Qdrant does it |
|---|---|---|
| `cold` | not loaded at start | plain mmap; the first read faults the page in |
| `cached` | loaded at start into the page cache; the kernel can evict it | mmap + `MADV_POPULATE_READ` (Linux 5.14+), else a read of the whole file (`common/common/src/mmap/advice.rs:117-145`) |
| `pinned` | in RAM, never evicted | **a heap copy** (anonymous memory). There is no `mlock`. |

How the old flags map (`types.rs:975-979,1896-1905`):

| Old setting | New value |
|---|---|
| `on_disk: true` | `cold` |
| `on_disk: false` | `cached` |
| `always_ram: true` (quantization) | `pinned` |
| quantization with no setting | follows the vector storage: in-RAM storage → `pinned`, on-disk storage → `cold` (`quantized_vectors.rs:127-137`) |

What each part accepts:

| Part | `pinned` | Default |
|---|---|---|
| Dense vector storage | **refused** (`types.rs:767-779`) | `cached` |
| Payload storage | **refused** (`types.rs:1694-1702`) | `cold` |
| Quantized vectors | heap copy, `QuantizedRamStorage` (`quantized_vectors/load.rs:91-135`) | follows the storage |
| HNSW links | heap copy (`hnsw_index/hnsw.rs:228-244`) | `cached` (`types.rs:892-895`) |
| Payload field indexes | heap `Immutable*` index | `pinned` |
| Id tracker | `ImmutableIdTracker` | `pinned` |

**On ZFS**, a mapped file is in the page cache and also in the ARC. A
`cached` part therefore uses RAM twice until the ARC evicts its copy. The
[segments document](qdrant-segments-and-hnsw.md) section 4 has the
details.

**`dtic_archive_pages` today** (the 1.13.4 flags, which 1.19.2 maps):

| Data | Setting | Placement |
|---|---|---|
| f32 `original`, `pooled_rows`, `pooled_cols` | `on_disk: true` | `cold`: page faults on read |
| int8 codes of the pooled vectors | `always_ram: true` | `pinned`: heap, about 19 GB |
| binary codes of `original` | `always_ram: true` | `pinned`: heap, 56–62 GB |
| HNSW links of the pooled vectors | default | `cached` |

## 6. io_uring

The setting is `storage.performance.io_uring`: unset, `disabled` or
`auto` (`config/config.yaml:157-165`). With `auto`, only parts with
`cold` placement use io_uring (`segment/src/common/io_uring.rs:90-103`).
With no setting, the vector storages follow the old `async_scorer` flag.
On a kernel without io_uring, or on another OS, Qdrant uses mmap.

| Part | io_uring variant | Condition |
|---|---|---|
| Immutable single dense vectors | `DenseUring*` | `cold` + io_uring on |
| `Turbo4` storage | `DenseTurboUring` | the same |
| Payload storage | `PayloadStorageEnum::IoUring` | flag `async_payload_storage` (default on) |
| HNSW graph, batched walk | `GraphLayersBatched` | flag `async_hnsw_graph` (**default off**, `common/common/src/flags.rs:111`) |
| **Multivector storage** | **none** | always mmap |

**For `dtic_archive_pages`:** every f32 read of a multivector is an mmap
read through `MmapReadPipeline`. It holds one read at a time and borrows
the bytes synchronously (`common/common/src/universal_io/mmap/pipeline.rs:22-54`).
Thus a cold page costs one synchronous page fault. This is why the f32
rescore depends on the L2ARC.

## 7. Quantization

**How to read the formulas.** This section writes the formulas in LaTeX.
GitHub and the VS Code Markdown preview render them. A **Terms** list
comes before each formula and gives the meaning of each new symbol. The
table in 7.1 has the symbols that all the subsections use. A tag such as
(S2) at the right of a formula is its name; the text and the diagrams
refer to the formulas by these tags.

### 7.1 The general model

A quantization config makes a **second, compact copy** of a vector next
to the full f32 vector. The full vector stays the reference.

```mermaid
flowchart LR
    Q["query f32"] --> EQ["encode the query<br/>for the quantized kernel"]
    EQ --> WALK["HNSW walk or plain scan<br/>scores with the quantized copy"]
    WALK -->|"n candidates (G1)"| RS{"rescore?"}
    RS -->|yes| F32["read the f32 vectors<br/>exact score"]
    RS -->|no| OUT["top limit, quantized scores"]
    F32 --> CUT["sort, keep limit"] --> OUT
```

**Symbols for all of section 7:**

| Symbol | Meaning |
|---|---|
| $D$ | the dimension of one vector: 320 for the Tomoro model |
| $i$ | the number of one coordinate, from 1 to $D$ |
| $v$ | a stored vector in f32. For a multivector, $v$ is one row (one token). |
| $q$ | a query vector in f32 (one query token) |
| $v_i$, $q_i$ | coordinate $i$ of $v$ or of $q$ |
| $\langle a, b \rangle$ | the dot product, $\sum_i a_i b_i$ |
| $\lVert a \rVert$ | the L2 length, $\sqrt{\langle a, a \rangle}$ |
| code | the small integer that the compact copy keeps in place of a value |
| $\approx$ | the quantized result is an estimate of the f32 result |

For the Cosine distance, Qdrant normalizes each vector to length 1 when
it stores the vector. Thus the Cosine score is the dot product
$\langle q, v \rangle$, and the formulas below use the dot product.

**Oversampling** (`index/vector_index_search_common.rs:27-45`).

Terms:
- $k$ — the `limit` of the search in one segment.
- $\rho$ — the `oversampling` value of the request.
- $n$ — the number of candidates that the quantized search returns.
- $\lfloor x \rfloor$ — round $x$ down to an integer.

$$
n =
\begin{cases}
\lfloor \rho \, k \rfloor & \text{if } \rho > 1 \\
k & \text{if } \rho \le 1
\end{cases}
\tag{G1}
$$

- **Rescore:** Qdrant scores the $n$ candidates again with the f32
  vectors, sorts them and keeps $k$ (`vector_index_search_common.rs:48-91`).
  It does this **in each segment**, before the merge.
- **Default rescore**, if the request does not send `rescore`
  (`quantized_vectors/accessors.rs:16-52`):

  | Type | Default |
  |---|---|
  | Scalar, product | `false` |
  | Binary | `true` |
  | TurboQuant 1, 1.5, 2 bits | `true` |
  | TurboQuant 4 bits | `false` |

  The service always sends `rescore` (C1), so the defaults do not affect
  it.

### 7.2 Scalar int8

Source: `quantization/src/encoded_vectors_u8.rs`.

**Fit** (`:500-515`). Qdrant finds one step size and one offset for all
the coordinates of all the vectors.

Terms:
- $v_{\min}$, $v_{\max}$ — the smallest and the largest value of any
  coordinate in the data. With a quantile, Qdrant takes a sample of
  5,000 vectors and cuts the extreme values first (`quantile.rs:8,34-79`).
- $\alpha$ — the step size: the change in value from one code to the
  next code.
- $o$ — the offset: the value that code 0 stands for.

$$
\alpha = \frac{v_{\max} - v_{\min}}{127}, \qquad o = v_{\min}
\tag{S1}
$$

**Encode** (`:95-98`) and **decode**.

Terms:
- $c_i$ — the code of coordinate $i$, an integer from 0 to 127.
- $\operatorname{clamp}(x, 0, 127)$ — $x$, limited to the range 0 to 127.

$$
c_i = \operatorname{round}\!\Big(\operatorname{clamp}\!\Big(\frac{v_i - o}{\alpha},\, 0,\, 127\Big)\Big)
\tag{S2}
$$

$$
v_i \approx \alpha \, c_i + o
\tag{S3}
$$

The codes use only 0 to 127, not 0 to 255. A probable reason: the
`maddubs` instruction adds two u8 × i8 products into one i16, and
$2 \times 127 \times 127 = 32{,}258$ is less than the i16 maximum of 32,767.

**Score** (`:101-103`, `:205-282`). Put (S3) for the query and for the
stored vector into the dot product, and multiply out.

Terms:
- $c^q_i$, $c^v_i$ — the codes of the query and of the stored vector.
  The query uses the same grid (S2).
- $D$ — here, the source's `actual_dim`.

$$
\langle q, v \rangle
\approx \sum_i (\alpha c^q_i + o)(\alpha c^v_i + o)
= \underbrace{\alpha^2}_{\text{multiplier}} \sum_i c^q_i \, c^v_i
\;+\; \underbrace{\alpha\, o \sum_i c^q_i}_{\text{once per query}}
\;+\; \underbrace{\alpha\, o \sum_i c^v_i \;+\; D\, o^2}_{\text{stored with } v}
\tag{S4}
$$

- The SIMD kernel computes only $\sum_i c^q_i c^v_i$, in integers.
- The last term does not change after the encode. Qdrant stores it as
  the one f32 correction term of each vector.
- **Stored per vector:** that f32 + the codes, with the dimension
  rounded up to 16 bytes (`:22-24,622-629`). At 320 dims: 324 bytes.
- **Kernels:** AVX2 `_mm256_maddubs_epi16` (`cpp/avx2.c:25-63`) if the
  CPU has AVX2 + FMA; otherwise SSE4.1, then scalar (`:794-809`). The C
  files are compiled with `-march=haswell` (`quantization/build.rs:19-35`),
  so **they cannot contain AVX-512 instructions**.

One detail to note: the quantile cut uses the vector count, not the value
count (`quantile.rs:62-65`). Thus it removes about $D$ times fewer values
than the nominal quantile suggests. The source does not say whether this
is intentional.

### 7.3 Binary

Source: `quantization/src/encoded_vectors_binary.rs`.

**Encode, 1 bit** (`:559-570`).

Terms:
- $b_i$ — the stored bit of coordinate $i$.

$$
b_i =
\begin{cases}
1 & \text{if } v_i > 0 \\
0 & \text{if } v_i \le 0
\end{cases}
\tag{B1}
$$

**Encode, 2 bits** (`:625-672`).

Terms:
- $\mu_i$, $\sigma_i$ — the mean and the standard deviation of
  coordinate $i$ in the data.
- $z_i$ — the z-score: the distance of $v_i$ from the mean, in units of
  $\sigma_i$.

$$
z_i = \frac{v_i - \mu_i}{\sigma_i},
\qquad
(b_i, b'_i) =
\begin{cases}
(0, 0) & \text{if } z_i \le -\tfrac{2}{3} \\
(1, 0) & \text{if } -\tfrac{2}{3} < z_i < \tfrac{2}{3} \\
(1, 1) & \text{if } z_i \ge \tfrac{2}{3}
\end{cases}
\tag{B2}
$$

**Encode, 1.5 bits** (`:592-624`). The first bit $b_i$ is the same as in
(B2). Two adjacent coordinates share one second bit: Qdrant stores
$b'_{2m} \lor b'_{2m+1}$ ($\lor$ is OR). Thus a vector uses $D + D/2$ bits.

**Score with a 1-bit query** (`:823-867`). The query is encoded with
(B1) too.

Terms:
- $a$, $b$ — the bit strings of the query and of the stored vector.
- $\oplus$ — XOR, bit by bit: 1 where the two bits are different.
- $\operatorname{popcount}$ — the number of 1 bits.
- $h$ — the number of positions where the bits are different (the
  Hamming distance).
- $s$ — the binary score.

$$
h = \operatorname{popcount}(a \oplus b),
\qquad
s = \underbrace{(D - h)}_{\text{equal bits}} - \underbrace{h}_{\text{different bits}} = D - 2h
\tag{B3}
$$

Each equal bit adds 1 and each different bit subtracts 1. If you read
bit 1 as $+1$ and bit 0 as $-1$, then $s$ is the dot product of the two
sign vectors: $s = \langle \operatorname{sign}(q), \operatorname{sign}(v) \rangle$.
This is the score that the `original` rerank uses now (section 9).

**Score with a 4-bit or 8-bit query** (`scalar4bits`, `scalar8bits`,
`:213-262`). The query keeps more precision. Qdrant quantizes each query
value to $B$ bits and stores bit $p$ of all the coordinates as one
bit string $a^{(p)}$ (a "bit plane").

Terms:
- $B$ — the bits of the query: 4 or 8.
- $a^{(p)}$ — bit plane $p$ of the query, for $p = 0 \dots B-1$.

$$
h = \frac{1}{2^B - 1} \sum_{p=0}^{B-1} 2^p \operatorname{popcount}\!\big(a^{(p)} \oplus b\big)
\tag{B4}
$$

Then $s = D - 2h$, as in (B3).

- **Packing:** `u128` words for single vectors, `u8` words for
  multivectors (`vector_storage/quantized/quantized_vectors/storage.rs:55-92`).
- **Kernels on x86:**

  | Storage | Query | Feature check | Kernel |
  |---|---|---|---|
  | single (`u128`) | 1 bit | `avx512vl` + `avx512vpopcntdq` + AVX2 (`:292-297`) | `_mm256_popcnt_epi64` |
  | single (`u128`) | 1 bit | else SSE4.2 | scalar `popcnt` loop |
  | single (`u128`) | 4 or 8 bits | AVX2 + SSE4.2 (`:362`) | AVX2 C kernel |
  | **multi (`u8`)** | 1 bit | **SSE4.2 only** (`:163`) | `popcnt` |
  | **multi (`u8`)** | 4 or 8 bits | **SSE4.2 only** (`:238`) | SSE kernel |

The binary multivector path, which `original` uses, has **no AVX2 or
AVX-512 kernel on any CPU**.

### 7.4 Product quantization

Source: `quantization/src/encoded_vectors_pq.rs`. The vector is cut into
chunks of 1–16 dimensions. Each chunk gets one byte, an index into 256
k-means centroids trained on a sample of 10,000 vectors (`:28-31`).

Terms:
- $m$ — the number of chunks.
- $q^{(k)}$ — the part of the query in chunk $k$.
- $\mu_{k,j}$ — centroid $j$ of chunk $k$, for $j = 0 \dots 255$.
- $c_k$ — the stored byte of chunk $k$: the number of its nearest centroid.
- $T_k$ — the lookup table of chunk $k$: 256 values for each query.

$$
T_k[j] = \big\langle q^{(k)}, \mu_{k,j} \big\rangle
\tag{P1}
$$

$$
\langle q, v \rangle \approx \sum_{k=1}^{m} T_k[c_k]
\tag{P2}
$$

Qdrant makes the tables once for each query (`:518-538`). The score of
each vector is then $m$ table reads and $m$ additions. For the other
distances, $T_k$ holds the distance of the chunk in place of the dot
product. The scoring gathers four table entries at a time with SSE4.1
only (`:408-441`). Qdrant's own article now recommends TurboQuant instead.

### 7.5 TurboQuant

Source: `quantization/src/turboquant/`, `quantization/src/encoded_vectors_tq.rs`.
TurboQuant needs no training on the data. A fixed rotation makes the
coordinates of any vector close to a normal distribution, and a fixed
codebook quantizes them.

**Symbols for 7.5:**

| Symbol | Meaning | Name in the source |
|---|---|---|
| $D_p$ | the padded dimension | `padded_dim` |
| $\bar v$, $\bar q$ | $v$ or $q$ with zeros added to length $D_p$ | |
| $R$ | the rotation, a $D_p \times D_p$ matrix | `HadamardRotation` |
| $x$ | the stored vector after rotation and length rescale | `X`, "rescaled" |
| $M_i$ | the TQ+ center of coordinate $i$ | `M = −shift` |
| $D'_i$ | the TQ+ width of coordinate $i$ | `D' = 1 ÷ scale` |
| $x^+$ | $x$ after the TQ+ correction | `X+` |
| $\mu_j$ | centroid $j$ of the codebook | `CENTROIDS_*BIT` |
| $c_i$ | the centroid that the encode selects for coordinate $i$ | the code |

$D'$ is one symbol: it is a width, not a derivative, and not related to
$D$. The name comes from the source.

**Encode a stored vector:**

```mermaid
flowchart LR
    V["f32 vector<br/>normalized for Cosine"] --> PAD["pad the dimension<br/>320 → 320 (4, 2, 1 bit)<br/>320 → 480 (1.5 bit)"]
    PAD --> ROT["rotate (T1)<br/>chunked Walsh-Hadamard<br/>+ 3 fixed permutation rounds"]
    ROT --> LEN["length rescale (T3)"]
    LEN --> EC["TQ+ correction (T5)"]
    EC --> CB["Lloyd-Max codebook (T6)<br/>nearest centroid"]
    CB --> PACK["pack the codes<br/>+ 8 B of extras (T7)"]
```

**1. Pad** (`turboquant/encoding.rs:195-202`). $D_p = D$ at 4, 2 and 1
bits. $D_p = 1.5\,D$ at 1.5 bits: 1.5 bits is 1 bit on the longer vector.
The extra precision comes from the energy that the rotation spreads into
the padding.

**2. Rotate** (`turboquant/rotation.rs:4-10,97-129,222-281`).

Terms:
- $H$ — the chunked Walsh-Hadamard transform. Qdrant cuts the $D_p$
  coordinates into power-of-two chunks and applies one normalized
  Walsh-Hadamard matrix to each chunk.
- $\Pi_1, \Pi_2, \Pi_3$ — three fixed permutations (Fisher-Yates, fixed
  seeds). A permutation only moves coordinates to new positions.
- $R^\top$ — the transpose of $R$; $I$ — the identity matrix.

$$
R = H \, \Pi_3 \, H \, \Pi_2 \, H \, \Pi_1 \, H
\tag{T1}
$$

Read (T1) from the right: first $H$, then $\Pi_1$, and so on. There are
no random sign flips, and the seeds are part of the format. Each factor
is orthogonal, so $R$ is orthogonal too:

$$
R^\top R = I
\quad\Longrightarrow\quad
\langle R\bar q,\, R\bar v \rangle = \langle q, v \rangle
\tag{T2}
$$

(T2) is the reason that the rotation does not change any score. It
changes only the distribution of the coordinates: after $R$, each
coordinate is a mix of many input coordinates, and thus close to a
normal distribution.

**3. Length rescale** (`quantization.rs:197-210`).

$$
x = \frac{\sqrt{D_p}}{\lVert v \rVert} \, R \bar v
\tag{T3}
$$

After (T3), $\lVert x \rVert = \sqrt{D_p}$, so the mean of $x_i^2$ is 1.
The coordinates are then close to $N(0, 1)$, the standard normal
distribution, which is the distribution that the codebook is designed for.
For Cosine, $\lVert v \rVert = 1$.

**4. TQ+ correction** (`quantization.rs:245-259`, fit in
`encoded_vectors_tq.rs:148-236`). Real data is not isotropic (the same in
all directions), so some coordinates stay off the codebook grid after
(T3). TQ+ fits a center and a width for each coordinate from a sample of
2,048–8,192 vectors.

Terms:
- $\Phi$ — the cumulative distribution function of $N(0, 1)$.
- $\mu_{\text{out}}$ — the largest centroid magnitude: 0.798 (1 bit),
  1.510 (2 bits), 2.733 (4 bits).
- $p$ — the probability $\Phi(\mu_{\text{out}})$. For ideal $N(0,1)$
  data, a fraction $p$ of the values is below $\mu_{\text{out}}$.
- $L_i$, $U_i$ — the $(1-p)$ quantile and the $p$ quantile of
  coordinate $i$ in the sample (lower and upper).

$$
M_i = \frac{L_i + U_i}{2},
\qquad
D'_i = \frac{U_i - L_i}{2\,\mu_{\text{out}}}
\tag{T4}
$$

$$
x^+_i = \frac{x_i - M_i}{D'_i}
\tag{T5}
$$

- (T5) moves $L_i$ to $-\mu_{\text{out}}$ and $U_i$ to $+\mu_{\text{out}}$.
  Thus the outer quantiles of each coordinate land on the outer centroids.
- For ideal $N(0, 1)$ data, $L_i = -\mu_{\text{out}}$ and
  $U_i = +\mu_{\text{out}}$, so $M_i = 0$, $D'_i = 1$ and $x^+ = x$.
- If $U_i - L_i \le 10^{-3}$, Qdrant keeps $D'_i = 1$ for that coordinate.
  This prevents a large scale factor on a coordinate that is almost constant.
- Qdrant stores $-M_i$ (`shift`) and $1/D'_i$ (`scale`) in
  `quantized.meta.json`.

**5. Codebook** (`turboquant/lloyd_max.rs:4-37`).

Terms:
- $\mu_j$ — the centroids in the table below.
- $j^{\ast}$ — the number of the centroid nearest to $x^+_i$.

$$
c_i = \mu_{j^{\ast}},
\qquad
j^{\ast} = \arg\min_j \,\lvert x^+_i - \mu_j \rvert
\tag{T6}
$$

The centroids are the Lloyd-Max centroids for $N(0, 1)$: for a value $z$
from $N(0, 1)$, they give the smallest mean of $(z - c)^2$. The code finds
$j^{\ast}$ with the boundaries $(\mu_j + \mu_{j+1})/2$ between adjacent
centroids. The 1-bit value is $\sqrt{2/\pi} = 0.798$.

| Bits | Centroids $\mu_j$ |
|---|---|
| 1 (and 1.5) | ±0.798 |
| 2 | ±0.453, ±1.510 |
| 4 | ±0.128, ±0.388, ±0.657, ±0.942, ±1.256, ±1.618, ±2.069, ±2.733 |

**6. Extras** (`encoding.rs:33-55,221-247`). Two f32 values go with the
codes of each vector.

Terms:
- $\hat x$ — the decoded vector: (T5) in reverse, with $c$ in place of
  $x^+$. Thus $\hat x_i = D'_i\, c_i + M_i$.
- $s_v$ — the scaling factor of the vector.
- $xm$ — the TQ+ correction of the vector, computed from $x$ before (T5).

$$
s_v = \frac{\lVert v \rVert}{\lVert \hat x \rVert},
\qquad
xm = \langle x, M \rangle
\tag{T7}
$$

- For Cosine, $\lVert v \rVert = 1$, so $s_v = 1 / \lVert \hat x \rVert$.
- $\lVert x \rVert$ is exactly $\sqrt{D_p}$ (T3). $\lVert \hat x \rVert$ is
  different only because of the quantization error. The division by
  $\lVert \hat x \rVert$ in place of $\sqrt{D_p}$ removes that error from
  the length.
- Cosine stores 8 bytes of extras: $s_v$ and $xm$.

**Size per stored row at 320 dims:** 4 bits 168 B, 2 bits 88 B, 1.5 bits
68 B, 1 bit 48 B. Int8 scalar is 324 B and binary is 40 B. The
[test plan](../plans/turboquant-vnni-test-v1.md) has the sizes for the
whole collection.

**Encode a query** (`precompute_query`, `quantization.rs:501-569`).

Terms:
- $Q$ — the rotated query, $Q = R\bar q$. There is no length rescale.
- $Q^+$ — the query with the TQ+ widths put in.
- $qm$ — the TQ+ correction of the query.

$$
Q^+_i = D'_i \, Q_i,
\qquad
qm = \langle Q, M \rangle
\tag{T8}
$$

Then Qdrant converts $Q^+$ to integers for the SIMD kernel
(`simd/query/mod.rs:1-40,237-284`).

Terms:
- $\kappa_q$ — the query scale: the largest permitted integer, divided
  by $\max_i \lvert Q^+_i \rvert$.
- $\tilde q_i$ — the integer query value, $\operatorname{round}(\kappa_q Q^+_i)$.
- $K$ — the radix of the query bytes: 128 on x86 for 2 and 4 bits.
- $\beta_{i,t}$ — byte $t$ of $\tilde q_i$, a signed i8.

$$
\tilde q_i = \operatorname{round}(\kappa_q \, Q^+_i) = \sum_{t} K^t \, \beta_{i,t}
\tag{T9}
$$

- At 2 and 4 bits, each query value has 2 bytes. With $K = 128$, that
  is about 14 bits of query precision.
- At 1 and 1.5 bits with TQ+, the query also has 2 bytes (the "wide"
  query). The source gives the reason: the $D'$ factors make some
  coordinates small, and 8 bits lose too much of them.
- Qdrant stores the bytes as **planes**: one plane for each pair of
  (query byte $t$, code position in a packed data byte). A 4-bit data
  byte holds 2 codes, a 2-bit byte holds 4, and a 1-bit byte holds 8.
  Thus a 4-bit query has $2 \times 2 = 4$ planes. With this layout, a
  wide load of data bytes lines up with the query without an unpack.

**Score a stored vector with a query** (the asymmetric path).

First, the formula. From (T5), $x_i = D'_i \, x^+_i + M_i$. Put this into
the dot product:

$$
\langle Q, x \rangle
= \sum_i Q_i \,(D'_i \, x^+_i + M_i)
= \underbrace{\langle Q^+, x^+ \rangle}_{\text{SIMD kernel}} \;+\; \underbrace{qm}_{\text{one f32}}
\tag{T10}
$$

The encode keeps $c$ in place of $x^+$. Then, with (T2), (T3) and (T7):

$$
\langle q, v \rangle
= \langle Q, x \rangle \, \frac{\lVert v \rVert}{\sqrt{D_p}}
\;\approx\; \big(\langle Q^+, c \rangle + qm\big)\, s_v
\tag{T11}
$$

Second, the kernel that computes $\langle Q^+, c \rangle$ in integers.

Terms:
- $\kappa_c$ — the codebook scale: integer codebook value = $\kappa_c\,\mu_j$.
- $\omega$ — the codebook offset. VPDPBUSD needs one unsigned operand, so
  the integer codebook is shifted by $\omega$ to make it u8.
- $u_i$ — the u8 codebook value of coordinate $i$: $\kappa_c\, c_i + \omega$.
- raw — the integer sum that the kernel returns.

$$
\text{raw} = \sum_i \tilde q_i \, u_i,
\qquad
\langle Q^+, c \rangle \approx \frac{\text{raw} - \omega \sum_i \tilde q_i}{\kappa_q \, \kappa_c}
\tag{T12}
$$

The steps in the code:

1. `_mm512_shuffle_epi8` looks up $u_i$ for each 4-bit code
   (`simd/query/x64.rs:328-342`). This lookup depends only on the stored
   codes and the fixed codebook, not on the query; the MaxSim loop
   repeats it for each query row (7.6, "The cost of one pair").
2. `_mm512_dpbusd_epi32` (VPDPBUSD) multiplies 4 pairs of u8 × i8 and
   adds the 4 products into each of the 16 i32 lanes.
3. `postprocess` does the right side of (T12): it subtracts the bias
   $\omega \sum_i \tilde q_i$ and divides by $\kappa_q \kappa_c$
   (`simd/query/mod.rs:347-350`).
4. `score_from_raw_dot` does (T11): it adds $qm$ and multiplies by $s_v$
   (`quantization.rs:654-681`).

**Why the build needs a weighted kernel.** The neighbour selection of
the HNSW build (7.6) scores one stored vector against another stored
vector, $a$ against $b$. Both are codes; neither is an f32 query. Put
$x_i = D'_i x^+_i + M_i$ for both vectors into the dot product:

$$
\begin{aligned}
\langle x_a, x_b \rangle
&= \sum_i (D'_i x^+_{a,i} + M_i)(D'_i x^+_{b,i} + M_i) \\
&= \sum_i D'^2_i \, x^+_{a,i} \, x^+_{b,i}
   \;+\; \sum_i M_i D'_i x^+_{a,i}
   \;+\; \sum_i M_i D'_i x^+_{b,i}
   \;+\; \langle M, M \rangle
\end{aligned}
$$

From (T5), $D'_i x^+_{a,i} = x_{a,i} - M_i$. Thus
$\sum_i M_i D'_i x^+_{a,i} = xm_a - \langle M, M \rangle$, and the same for $b$.
With $c$ in place of $x^+$:

$$
\langle x_a, x_b \rangle
\approx \underbrace{\sum_i D'^2_i \, c_{a,i} \, c_{b,i}}_{\text{weighted kernel}}
\;+\; xm_a + xm_b - \langle M, M \rangle
\tag{T13}
$$

- $xm_a$ and $xm_b$ are in the extras (T7). $\langle M, M \rangle$ is one
  constant for the collection.
- The first term has a different weight $D'^2_i$ for each coordinate. A
  plain $\sum_i c_{a,i} c_{b,i}$ cannot give it.
- The query path (T10) has no such problem: (T8) puts $D'_i$ into the f32
  query once, before the conversion to integers. In (T13) both sides are
  codes, and a code cannot hold the factor.
- The final score is the result of (T13) $\times\, s_a \times s_b$
  (`score_symmetric`, `quantization.rs:400-445`).

Qdrant keeps the weights as i16 integers (`quantization.rs:23-42`) and
calls `score_*bit_internal_weighted` (`quantization.rs:463-496`).

Terms:
- $w_i$ — the i16 weight of coordinate $i$.
- $\kappa_w$ — the weight scale. It puts the largest weight at
  $2^{15} - 2 = 32{,}766$, so the i16 multiply-add instructions can use it.

$$
w_i \approx \kappa_w \, D'^2_i,
\qquad
\kappa_w = \frac{2^{15} - 2}{\max_i D'^2_i},
\qquad
\sum_i D'^2_i \, c_{a,i} \, c_{b,i} \approx
\frac{\sum_i (\kappa_c c_{a,i})(\kappa_c c_{b,i})\, w_i}{\kappa_w \, \kappa_c^2}
\tag{T14}
$$

**At 1 and 1.5 bits there are no weights** (`quantization.rs:449-462`).
Each code has an error, and in (T13) the weight $D'^2_i$ multiplies that
error. The variance of the error thus grows as $D'^4_i$; the source calls
this "`D'⁴` variance amplification". With only two centroids, the error
is too large for this. These bit sizes score in the $x^+$ space with a
plain XOR + popcount:

$$
\sum_i c_{a,i} \, c_{b,i} = \mu_1^2 \,(D_p - 2h),
\qquad \mu_1 = 0.798
\tag{T15}
$$

Here $h$ is the number of coordinates with different signs, as in (B3).
(T15) is not the true dot product, because it has no $D'^2_i$ and no
$xm$. The source states that it gives a stable HNSW ranking.

**The `turbo` quantization config and the `Turbo4` datatype are
different things:**

| | `quantization_config: turbo` | `datatype: turbo4` |
|---|---|---|
| What it is | a second, compact copy next to the f32 vectors | the primary storage; no f32 copy |
| Mode | TQ+ (with correction), bits 1–4 | Normal (no correction: $M = 0$, $D' = 1$), 4 bits |
| Rotation | padded | unpadded |
| Rescore | from the f32 copy | not possible; `get_vector` returns dequantized values |
| Source | `quantized_vectors.rs:288`, `turbo/create.rs:38,130` | `vector_storage/turbo/shared.rs:23-32`, `turbo/mod.rs:1-13` |

With $M = 0$ and $D' = 1$, (T13) becomes a plain $\sum_i c_{a,i} c_{b,i}$.
That is why the `Turbo4` symmetric path can use the unweighted VNNI kernel.

### 7.6 The quantized storage layer

Source: `segment/src/vector_storage/quantized/`.

- `QuantizedVectorStorage` has 24 variants: {scalar, PQ, binary,
  TurboQuant} × {RAM, mmap, chunked mmap} × {single, multi}
  (`quantized_vectors/storage.rs:83-108`).
- The placement selects the variant: `pinned` → RAM (heap); `cached` or
  `cold` → mmap (`quantized_vectors/config.rs:122-127`). An appendable
  segment uses chunked mmap, for binary and TurboQuant only
  (`config.rs:135-186`).
- A quantized multivector is one flat store of rows plus an offsets
  table `{start, count}` for each point
  (`quantized_multivector_storage/mod.rs:38-41`).

**MaxSim on quantized rows** (`score_point_max_similarity`,
`quantized_multivector_storage/mod.rs:328-352`).

Terms:
- $q_1 \dots q_n$ — the $n$ rows (tokens) of the query.
- $p_1 \dots p_m$ — the $m$ stored rows of one point (one page).
- $s(q_t, p_r)$ — the quantized score of one pair of rows: (S4), (B3),
  (P2) or (T11).

$$
\operatorname{MaxSim}(q, p) = \sum_{t=1}^{n} \; \max_{r = 1 \dots m} \; s(q_t, p_r)
\tag{M1}
$$

For each query row, Qdrant keeps the best stored row, and then adds the
$n$ maxima. The maximum goes over the rows of the page, one query row
at a time. The sum goes over the query rows.

Example: a query with 2 rows, a page with 3 rows. Each cell is
$s(q_t, p_r)$.

| | $p_1$ | $p_2$ | $p_3$ | max over $r$ |
|---|---|---|---|---|
| $q_1$ | 0.2 | **0.9** | 0.1 | 0.9 |
| $q_2$ | **0.7** | 0.3 | 0.4 | 0.7 |

$\operatorname{MaxSim}(q, p) = 0.9 + 0.7 = 1.6$. Each query row finds
its best match somewhere on the page ($q_1$ in $p_2$, $q_2$ in $p_1$).
A page scores high when every part of the query has a good match on it.
The order of the rows has no effect.

There is no batch across rows: each pair $(t, r)$ is one
kernel call, so one point costs $n \times m$ calls. For `original`, a page has up to
1,280 rows (about 1,256 on average: 1,173,656,993 rows ÷ 934,834 pages;
`tq50k`: 62,925,223 ÷ 50,087). A query has 14–20 rows. The service
rerank scores about 144–200 candidate pages, so one query costs about
2.5–3.6 M pair calls.

The loop order (`:337-351`):

```rust
self.quantized_storage.for_each_batch(&offsets, |_, vector| {   // each page row p_r
    for (query_idx, query) in query.iter().enumerate() {         // each query row q_t
        let sim = self.quantized_storage.score(query, &vector, hw_counter);
        if max_sim[query_idx] < sim { max_sim[query_idx] = sim; }
    }
});
```

- The page row is the outer loop. Its codes come from memory (or the
  mmap) once and stay in L1 for the $n$ query rows.
- The query rows are encoded once per query (`precompute_query`, 7.5).
  Nothing on the query side is computed again per pair.

**The cost of one pair, TurboQuant 2 bits, $D = 320$**
(`QuerySimd<4, 2>`, AVX-512 VNNI). The call chain of one `score()`:

| Step | Source | Work |
|---|---|---|
| 1 | `encoded_vectors_tq.rs:445,594` `score` → `score_bytes` | `hw_counter` increment |
| 2 | `quantization.rs:574` `score_precomputed` | `split_vector` (codes and extras) |
| 3 | `quantization.rs` `raw_dotprod` | `match` on the bit width |
| 4 | `simd/query/mod.rs:298,353` `dotprod` → `dotprod_raw_best` | `match` on the SIMD backend |
| 5 | `simd/query/x64.rs:601` `dotprod_raw_avx512_vnni` → `accumulate_avx512` → `Acc512::accumulate` | the kernel, per 64-byte block (below) |
| 6 | `x64.rs:774` `reduce_avx512` | horizontal sum of the accumulators to one i64 |
| 7 | `mod.rs:348` `postprocess` | the right side of (T12), i64 → f32 |
| 8 | `quantization.rs` `score_from_raw_dot` | `match` on the distance; (T11): one add and one multiply |

The kernel body for one 64-byte block of codes (`x64.rs`, `Acc512::accumulate`):

```rust
let mut shifted = codes;                                   // 64 B of the page row
for k in 0..PLANES {                                       // 4 code positions at 2 bits
    let values = _mm512_shuffle_epi8(codebook, _mm512_and_si512(shifted, mask));  // u_i
    for (acc, planes) in self.bytes.iter_mut().zip(&query.bytes) {               // 2 query bytes
        acc[k & 1] = _mm512_dpbusd_epi32(acc[k & 1], values, planes[k]);
    }
    shifted = next_plane_512::<PLANES>(shifted);           // shift to the next code
}
```

Before the loop, `QueryBlock512::load` loads all $4 \times 2 = 8$ query
planes of the block (8 × 64 B).

Counts per pair at $D = 320$: a 2-bit row has 80 B of codes, so one full
block of 64 B and a tail of 16 B. The tail runs as a full block with a
masked load (`_mm512_maskz_loadu_epi8`); 48 of its 64 lanes meet the
zero padding of the planes.

| Item | Per pair |
|---|---|
| Blocks | 2 (1 full, 1 tail with 25 % useful lanes) |
| `VPDPBUSD` | 16, of which about 10 do useful work |
| Query-plane loads (64 B, from L1) | 16 (1 KB) |
| Code loads | 2 |
| Code → value steps (`and`, `vpshufb`, shift) | 8 + 8 + 8 |
| Horizontal reductions (step 6) | 1 |
| `match` dispatches (steps 3, 4, 8) | 3 |

Three parts of this work do not depend on the query row, but the loop
does them again for each of the $n$ query rows:

1. **The code → value step of the page row** ($u_i$ from the codes and
   the fixed codebook, 7.5 step 5). Its inputs are the page row's codes
   and a constant table, so the result is the same for every query row.
   The run docs call it "the unpack". It is not the dimension-order
   unpack that the planes avoid (7.5).
2. **The query-plane loads.** The planes are not recomputed, but they
   are loaded from L1 again for each pair, not kept in registers.
3. **The call chain** (steps 1–4, 6–8): about the same cost for every
   pair, whatever the bit width.

**What the profiles show** (C240, Xeon Gold 6252, 8 clients; run docs
[t4-original-matrix.md](../runs/turboquant-vnni/t4-original-matrix.md)
§5.6–5.9):

| Share of CPU | Function |
|---|---|
| 48–55 % | `dotprod_raw_avx512_vnni` (steps 5–6) |
| 28–33 % | `score_precomputed` (steps 1–3, 7–8 and inlined parts) |
| 9–10 % | `score_point_max_similarity` (the loop) |
| 6–7 % | `dotprod_raw_best` (step 4) |

That is about 102–114 ms of CPU per query at 1, 1.5, 2 and 4 bits: the
bit width does not set the cost; the number of pairs does. About 1 G
multiply-adds per query at 90 q/s is less than 1 % of the measured VNNI
peak of the host (12.3 T multiply-adds per second, T1).

**The batch kernel that MaxSim does not use.** `score_precomputed_batch`
(`quantization.rs:594`) → `QuerySimd::dotprod_batch` (`mod.rs:311`) →
`dotprod_batch_avx512_vnni` (`x64.rs:638`) scores **one query row
against a run of stored rows** in one call: groups of 4 rows
(`GROUP_512`) share each query-block load, and the extras are applied
in a second pass over sub-runs of 64 rows (`SCORE_SUB_RUN`). The source
says: "Scoring a contiguous run in one call lets the kernels amortize
their per-call setup and share the query loads across vectors." The
single-vector path `score_points` (`encoded_vectors_tq.rs:464`) uses
it. The rows of one multivector point are stored contiguously, but
`score_point_max_similarity` calls `score()` per pair.

**Binary multivector (production `original`).** The same loop. Each
pair calls `xor_popcnt` (`encoded_vectors_binary.rs:159`): a runtime
check `is_x86_feature_detected!("sse4.2")`, then the C function
`impl_xor_popcnt_sse_uint128` through FFI, which cannot inline. In the
T4 profile the loop and the wrapper take 66.5 %, the popcount 30.7 %
(about 60 ms of CPU per query). The C240 CPU has no
`avx512_vpopcntdq` and no `avx512_bitalg` (`/proc/cpuinfo`).

**Ways to a faster MaxSim** (none is built or measured):

| Change | Where | What it removes |
|---|---|---|
| A. One `score_points` call per query row, over the page's run of rows (→ `score_precomputed_batch`); full mechanism in [maxsim-option-a.md](../runs/turboquant-vnni/maxsim-option-a.md) | `score_point_max_similarity` | the per-pair call chain; query loads shared over 4 rows. The code → value step stays per pair. TurboQuant only: binary and int8 have no batch `score_points` in 1.19.2. |
| B. A MaxSim kernel over a tile of query rows × page rows | new kernel in `simd/query/x64.rs` | also the repeated code → value step and most query loads; the max and (T11) in vector form |
| C. A wider binary kernel | `encoded_vectors_binary.rs` | the FFI call and the 128-bit width; without `VPOPCNTDQ` a `vpshufb` nibble-table popcount is necessary |

Each change needs a test that its scores equal the per-pair scores (the
source has `dotprod_batch_matches_dotprod` as a model). The full source
check is in
[maxsim-source-check.md](../runs/turboquant-vnni/maxsim-source-check.md).

**The HNSW build with quantized vectors** (`point_scorer.rs:183-215`):
the builder first asks the quantized storage for an "internal" scorer,
which scores a stored point against stored points. Scalar and binary can
encode a stored vector as a query. TurboQuant cannot:
`encode_internal_vector` returns `None` (`encoded_vectors_tq.rs:546-552`).
The builder then uses the asymmetric scorer (T11), with the f32 vector of
the point as the query. The neighbour-selection heuristic still calls
`score_internal`, which is the symmetric path (T13) or (T15)
(`graph_layers_builder.rs:552`, `links_container.rs:335`).

### 7.7 Which SIMD kernel runs on which CPU

This is the summary of sections 7.2–7.6. "AVX-512" in the last columns
means that the CPU passes the feature check.

| Path | Kernel and check | Xeon Gold 6252 (Cascade Lake) | Knights Mill (Xeon Phi 72x5) | Ice Lake Xeon and later, Zen 4, Zen 5 |
|---|---|---|---|---|
| f32 dot (rescore, unquantized search) | AVX + FMA, 256-bit (`spaces/simple.rs:129-155`) | AVX2 | AVX2 (I think) | AVX2 |
| Scalar int8 | AVX2 C, `-march=haswell` | AVX2 | AVX2 | AVX2 |
| Binary, single vector, 1 bit | `avx512vl` + `avx512vpopcntdq` | SSE4.2 | SSE4.2 (no VL) | **AVX-512** |
| Binary, multivector | SSE4.2 only | SSE4.2 | SSE4.2 | SSE4.2 |
| Product | SSE4.1 only | SSE4.1 | SSE4.1 | SSE4.1 |
| TurboQuant query, all bits | `avx512f` + `avx512bw` + `avx512vnni` (`simd/mod.rs:51-58`) | **AVX-512 VNNI** | AVX2 (no BW, no VNNI) | **AVX-512 VNNI** |
| TurboQuant build, neighbour search | the query kernel (7.6) | **AVX-512 VNNI** | AVX2 | **AVX-512 VNNI** |
| TurboQuant build, neighbour selection, 2 and 4 bits | weighted, AVX2 or SSE only (`query4bit/mod.rs:238-244`) | AVX2 | AVX2 | AVX2 |
| TurboQuant build, neighbour selection, 1 and 1.5 bits | `avx512f` + `avx512vpopcntdq` (`query1bit/mod.rs:90-96`) | AVX2 | **AVX-512** | **AVX-512** |
| `Turbo4` storage, symmetric 4 bits | unweighted, VNNI (`query4bit/mod.rs:165-171`) | **AVX-512 VNNI** | AVX2 | **AVX-512 VNNI** |
| Hadamard rotation | AVX2 only (`simd/hadamard.rs:831-833`) | AVX2 | AVX2 | AVX2 |

Notes:

- A search for `avx512` in the source finds it only in
  `lib/quantization` and in the telemetry that reports CPU flags. The
  official Docker build sets `target-cpu` only if `TARGET_CPU` is given
  (`Dockerfile:89-90,113`). I did not check whether the release images
  set it.
- The doc table in `turboquant/simd/mod.rs:14-18` says that the
  symmetric 2-bit and 4-bit path uses VNNI. That is true only for the
  unweighted kernels, which TQ+ does not use.
- The Knights Mill column is from the feature checks above. The
  statement that Knights Mill runs the AVX2 code is from memory.

### 7.8 Worked example: 1 bit, end to end

This example takes one short slice of a real stored vector and sends it
through two 1-bit methods:

- **Part A, binary** (7.3): the method that `original` uses now.
- **Part B, TurboQuant 1 bit** (7.5).

This subsection uses plain text math, so that it reads correctly in a
terminal. The formula tags, for example (B3), refer to the formulas above.

**The input.** Two rows from a 200-page export of `dtic_archive_pages`
(2026-10-19): row 1000 is the stored vector v, and row 200000 stands in
for one query token q. The slice is positions 1 to 8, rounded to 3
decimals. The rounded values are the input, so you can repeat all of the
arithmetic by hand.

| i | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| vᵢ | 0.006 | −0.030 | −0.042 | −0.051 | 0.010 | −0.019 | 0.011 | −0.012 |
| qᵢ | −0.025 | 0.044 | −0.076 | −0.054 | −0.145 | 0.029 | −0.076 | 0.040 |
| qᵢ·vᵢ | −0.00015 | −0.00132 | 0.00319 | 0.00275 | −0.00145 | −0.00055 | −0.00084 | −0.00048 |

The true f32 score is the sum of the last row:

```
⟨q, v⟩ = 0.00116
```

**Simplifications** (compared with Qdrant):

1. D = 8, not 320.
2. Part B uses one 8 × 8 Hadamard rotation. Qdrant also does 3 rounds of
   permutation + rotation (T1). 8 is one power-of-two chunk, so the
   example does not need them to mix all the values.
3. Part B has no TQ+ correction: M = 0 and D′ = 1 (T4, T5).
4. Part B keeps the query in f32. Qdrant converts it to integers of
   about 14 to 16 bits (T9).

#### Part A: binary

**A1. Encode both vectors (B1).** 1 if the value is > 0, otherwise 0.

```
v → b = 1 0 0 0 1 0 1 0
q → a = 0 1 0 0 0 1 0 1
```

**A2. XOR and popcount.**

```
a ⊕ b = 1 1 0 0 1 1 1 1      h = popcount = 6
```

**A3. The score (B3).**

```
s = D − 2h = 8 − 12 = −4
```

Qdrant ranks the candidates with s. It is not on the same scale as
⟨q, v⟩, so A4 and A5 convert it.

**A4. Decode and measure the error.** Qdrant binary does not decode,
but a measurement of the error needs numbers. A bit decodes to c·s, where
s = +1 for bit 1 and s = −1 for bit 0. The best c is the one with the
smallest mean squared error:

```
error(c) = mean( (v − c·s)² )
         = mean(v²) − 2c·mean(v·s) + c²·mean(s²)
         = mean(v²) − 2c·mean(|v|) + c²      because v·s = |v| and s² = 1
```

This is a parabola in c, with its lowest point at c = mean(|v|). For
normal data with variance 1, mean(|v|) = √(2/π) = 0.798, and the error is
1 − 0.798² = 0.363. That is the source of the theory value and of the
TurboQuant level ±0.798.

**Calculate c for this slice.** c_v is the c of vector v. Take the
absolute value of each vᵢ (remove the minus signs), add the 8 values, and
divide by 8:

| i | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| vᵢ | 0.006 | −0.030 | −0.042 | −0.051 | 0.010 | −0.019 | 0.011 | −0.012 |
| \|vᵢ\| | 0.006 | 0.030 | 0.042 | 0.051 | 0.010 | 0.019 | 0.011 | 0.012 |

```
c_v = (0.006 + 0.030 + 0.042 + 0.051 + 0.010 + 0.019 + 0.011 + 0.012) ÷ 8
    = 0.181 ÷ 8 = 0.0226
```

| i | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| decoded v̂ᵢ | 0.0226 | −0.0226 | −0.0226 | −0.0226 | 0.0226 | −0.0226 | 0.0226 | −0.0226 |
| error vᵢ − v̂ᵢ | −0.0166 | −0.0074 | −0.0194 | −0.0284 | −0.0126 | 0.0036 | −0.0116 | 0.0106 |

```
error fraction = mean(error²) ÷ mean(v²) = 0.32
```

The theory value for normal data is 0.363. This slice is close to it.

**A5. Estimate the dot product.** Both vectors decode to ±c, so
each equal bit adds c_q·c_v and each different bit subtracts it:

```
c_q = mean(|q|) = 0.489 ÷ 8 = 0.0611

⟨q, v⟩ ≈ c_q · c_v · (D − 2h) = 0.0611 × 0.0226 × (−4) = −0.00553
```

**A6. The accuracy loss.** Compare the estimate with the true f32 score.

| Measure | Value |
|---|---|
| True f32 score ⟨q, v⟩ | 0.00116 |
| 1-bit estimate | −0.00553 |
| Error (estimate − true) | −0.00669 |
| Error ÷ true score | −5.77 (the error is 577% of the true score) |
| Sign of the estimate | wrong (negative, but the true score is positive) |

The error ÷ true score is large because the true score is close to 0. A
second measure divides both scores by ‖q‖·‖v‖ = 0.2012 × 0.0776 = 0.01562.
This puts them on the Cosine scale, from −1 to +1:

| Measure | Cosine scale |
|---|---|
| True | 0.074 |
| 1-bit estimate | −0.354 |
| Error | −0.428 |

**Where the loss comes from.** Compare the 8 products one by one. In the
estimate, each product is ±(c_q · c_v) = ±0.00138:

| i | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | Sum |
|---|---|---|---|---|---|---|---|---|---|
| true qᵢ·vᵢ | −0.00015 | −0.00132 | 0.00319 | 0.00275 | −0.00145 | −0.00055 | −0.00084 | −0.00048 | 0.00116 |
| 1-bit estimate | −0.00138 | −0.00138 | 0.00138 | 0.00138 | −0.00138 | −0.00138 | −0.00138 | −0.00138 | −0.00553 |
| error | −0.00123 | −0.00006 | −0.00181 | −0.00137 | 0.00007 | −0.00083 | −0.00055 | −0.00090 | −0.00669 |

- **The sign of each product is correct in all 8 positions.** The sign
  of qᵢ·vᵢ depends only on the signs of qᵢ and vᵢ, and the bits keep
  exactly those signs.
- **The loss is all in the sizes.** The estimate gives every product
  the same size, 0.00138. The true sizes are from 0.00015 to 0.00319.
- In this slice, the two large positive products (positions 3 and 4)
  get too small a size, and the six negative products get too large a
  size on average. The sum thus changes from +0.00116 to −0.00553.

#### Part B: TurboQuant 1 bit

**B1. Pad.** 8 is a power of two, so D_p = 8 and there is no padding.

**B2. Rotate (T1).** H is the 8 × 8 Hadamard matrix. Each entry is
+1 or −1, divided by √8 = 2.828:

```
H = (1/√8) ×

    + + + + + + + +
    + − + − + − + −
    + + − − + + − −
    + − − + + − − +
    + + + + − − − −
    + − + − − + − +
    + + − − − − + +
    + − − + − + + −
```

Each output value is a sum of all 8 input values, with + or − signs.
The first one, by hand:

```
(Hv)₁ = (0.006 − 0.030 − 0.042 − 0.051 + 0.010 − 0.019 + 0.011 − 0.012) ÷ 2.828
      = −0.127 ÷ 2.828 = −0.0449
```

All 8 values:

```
Hv = (−0.0449, 0.0343, 0.0216, 0.0117, −0.0378, −0.0025, 0.0272, 0.0074)
```

The length does not change: ‖v‖ = ‖Hv‖ = 0.0776.

**B3. Length rescale (T3).** Multiply by √8 ÷ ‖v‖ = 2.828 ÷ 0.0776 = 36.4:

```
x = (−1.636, 1.249, 0.786, 0.425, −1.378, −0.090, 0.992, 0.271)
```

Now the sum of xᵢ² is exactly 8, so the mean of xᵢ² is 1. The values are
on the N(0, 1) scale of the codebook. Before the rotation, all the
values of v were small (about ±0.02), and the fixed level 0.798 did not
fit them.

**B4. TQ+ correction.** Not used in this example (M = 0, D′ = 1).

**B5. Codebook (T6).** At 1 bit, the centroids are ±0.798. Each xᵢ
goes to the nearer one, which is the one with the same sign:

```
code = 0 1 1 1 0 0 1 1
c    = (−0.798, 0.798, 0.798, 0.798, −0.798, −0.798, 0.798, 0.798)
```

These 8 bits are what Qdrant stores.

**B6. Extras (T7).** The decoded vector is c itself (M = 0, D′ = 1):

```
‖x̂‖ = 0.798 × √8 = 2.257
s_v = ‖v‖ ÷ ‖x̂‖ = 0.0776 ÷ 2.257 = 0.0344
```

**B7. Encode the query (T8).** Rotate q with the same H. There is no
rescale and **no 1-bit step**: the query keeps its precision.

```
Q = Hq = (−0.0930, −0.1347, 0.0244, −0.0371, 0.0145, 0.0704, 0.0810, 0.0039)
```

Check of (T2): ⟨Q, Hv⟩ = 0.00116, the same as ⟨q, v⟩. The rotation did
not change the score.

**B8. Score (T11).** Multiply each Qᵢ by its centroid and add:

```
⟨Q, c⟩ = 0.798 × ( +0.0930 − 0.1347 + 0.0244 − 0.0371
                   − 0.0145 − 0.0704 + 0.0810 + 0.0039 )
       = 0.798 × (−0.0544) = −0.0434

⟨q, v⟩ ≈ ⟨Q, c⟩ · s_v = −0.0434 × 0.0344 = −0.00149
```

#### The result

| Method | Estimate of ⟨q, v⟩ | Error |
|---|---|---|
| f32 (the reference) | 0.00116 | — |
| A: binary, both sides 1 bit | −0.00553 | −0.00669 |
| B: TurboQuant 1 bit, query in f32 | −0.00149 | −0.00265 |

What the example shows:

1. **1 bit keeps only the signs.** In A4, the error of the single values
   is 0.32 of their variance, close to the theory value of 0.363.
2. **With 8 values, both estimates have the wrong sign.** The true score
   is small (0.00116), and the errors of only 8 values do not cancel. With
   more values, the errors cancel more. The test with all 320 values is the
   next measurement; this example does not give that number.
3. **B has the smaller error here.** There are two differences between
   the methods. B quantizes only the stored side, while A quantizes both
   sides. B also rotates the vector before it quantizes it. One example
   cannot show which difference causes the smaller error, or whether B is
   better on average.
4. **The rotation changes the shape of the values, not the score.** B2
   and B3 move the values to the N(0, 1) scale, and the check in B7 shows
   that the true score stays the same.

## 8. The query path

### 8.1 The service query

`ColPaliPipeline.searchPages` sends this (from [query-path.md](query-path.md)
§4.3):

```json
{
  "prefetch": [
    {"query": [[...]], "using": "pooled_rows", "limit": 100,
     "params": {"hnsw_ef": 128, "quantization": {"rescore": true, "oversampling": 2.0}}},
    {"query": [[...]], "using": "pooled_cols", "limit": 100,
     "params": {"hnsw_ef": 128, "quantization": {"rescore": true, "oversampling": 2.0}}}
  ],
  "query": [[...]], "using": "original", "limit": 10,
  "params": {"quantization": {"rescore": false}},
  "filter": {...}, "with_payload": true
}
```

### 8.2 End to end

```mermaid
sequenceDiagram
    participant H as query_points (REST)
    participant C as Collection
    participant LS as LocalShard
    participant SS as SegmentsSearcher
    participant G as Segment x18 (parallel)
    H->>C: convert request, query_batch
    C->>LS: query_batch (one shard)
    LS->>LS: PlannedQuery: 2 core searches + shard-level rescore
    LS->>SS: do_search (both prefetches as one batch)
    SS->>G: one spawn_blocking task per segment
    G->>G: pooled_rows: HNSW walk ef=200 on int8, f32 rescore 200 → 100
    G->>G: pooled_cols: the same
    G-->>SS: per-segment top 100 of each
    SS->>SS: merge with version dedup, re-search check
    SS-->>LS: top 100 + top 100
    LS->>SS: rerank: search on original, filter has_id(≤200 ids)
    SS->>G: one task per segment
    G->>G: m=0 → plain scan of the ids, binary MaxSim, no rescore
    G-->>SS: per-segment top 10
    SS-->>LS: merged top 10
    LS->>LS: read the payload of the 10 points
    LS-->>H: QueryResponse
```

| # | Step | Function | Source |
|---|---|---|---|
| 1 | HTTP handler | `query_points` | `src/actix/api/query_api.rs:31` |
| 2 | REST → internal request | `convert_query_request_from_rest` | `src/common/inference/query_requests_rest.rs:96` |
| 3 | Collection, shard request | `Collection::query_batch`, `try_into_shard_request` | `collection/src/collection/query.rs:458`, `operations/universal_query/collection_query.rs:677` |
| 4 | Plan | `PlannedQuery`: leaf prefetches → core searches; root → `RescoreStages` | `shard/src/query/planned_query.rs:243-320,397-420` |
| 5 | Prefetches | `do_planned_query` → `do_search` | `local_shard/query.rs:60-104`, `local_shard/search.rs:30-193` |
| 6 | Segment fan-out | `SegmentsSearcher::search` | `collection_manager/segments_searcher.rs:212-377` |
| 7 | Per-segment limit | `execute_batch_search` | `segments_searcher.rs:653-704` |
| 8 | Strategy | `HNSWIndexReadView::search` | `segment/src/index/hnsw_index/hnsw/read_view/dispatch.rs:28-202` |
| 9 | Graph walk | `search_with_graph` → `GraphLayers::search` | `hnsw/read_view/search.rs:38-168`, `graph_layers.rs:537-566` |
| 10 | Rescore 200 → 100 | `postprocess_search_result` | `index/vector_index_search_common.rs:48-91` |
| 11 | Segment merge | `process_search_result_step1` | `segments_searcher.rs:88-170` |
| 12 | Rerank | `rescore` → `has_id` filter → `do_search` | `local_shard/query.rs:287-422,503-516` |
| 13 | Rerank in a segment | plain search over the ids | `hnsw/read_view/search.rs:307-338`, `point_scorer.rs:485-534` |
| 14 | Payload | `fill_with_payload_or_vectors` → `retrieve_blocking` | `local_shard/query.rs:109-201`, `shard/src/retrieve/retrieve_blocking.rs:20-51` |

### 8.3 Planning and fan-out

- **The top-level filter goes into each prefetch**
  (`planned_query.rs:258-259,346-347`). The rerank gets only a `has_id`
  filter over the prefetch results, because those results already
  passed the filter (`local_shard/query.rs:503-516`).
- **The rerank runs in the shard**, before the shards merge
  (`planned_query.rs:293-301`). With one shard this makes no difference.
- **One task for each segment.** `SegmentsSearcher::search` starts one
  `spawn_blocking` task per segment (`segments_searcher.rs:249-285`). The
  task runs the searches that share params together; the two prefetches
  use different vectors, so they run one after the other in the task
  (`shard/src/search.rs:338-357`). There is no rayon in the query path.
- **Two thread pools.** `AdaptiveSearchHandle` sends tasks to the
  `search-io` runtime (4 × CPUs threads) or the `search-cpu` runtime
  (CPUs threads). It changes to `search-cpu` when the process CPU is
  above 90 %, and back below 50 % (`common/adaptive_handle.rs:33-178`).
- **Per-segment limit:** `min(max(poisson estimate, ef), limit)`
  (`segments_searcher.rs:595-598`). For the prefetches this is
  `min(max(·, 128), 100) = 100`. Each segment returns its own top 100.
- **Re-search:** if a segment returned exactly its limit, fewer than the
  full limit, and its lowest score is not below the merged cut, Qdrant
  searches it again without the sampling (`segments_searcher.rs:150-164`).
  With limit 100 in each segment, this does not happen here.

### 8.4 The strategy in a segment

```mermaid
flowchart TD
    A["search on one vector"] --> F{"filter?"}
    F -->|no| N1{"exact, or m=0 and no payload_m,<br/>or points < full_scan_threshold?"}
    N1 -->|yes| PLAIN["plain search<br/>score every point"]
    N1 -->|no| GRAPH["HNSW graph search"]
    F -->|yes| E["estimate the filter cardinality<br/>from the payload index"]
    E --> X{"exact, or graph disabled?"}
    X -->|yes| PLAINF["plain search over the filtered points"]
    X -->|no| T1{"maximum < threshold?"}
    T1 -->|yes| PLAINF
    T1 -->|no| T2{"minimum > threshold?"}
    T2 -->|yes| GRAPHF["filtered HNSW search<br/>(ACORN if asked)"]
    T2 -->|no| SAMPLE["sample up to 1,000 points,<br/>then select"]
    SAMPLE --> PLAINF
    SAMPLE --> GRAPHF
```

Source: `hnsw/read_view/dispatch.rs:43-254`, `index/sample_estimation.rs:5-52`.

- `pooled_rows` and `pooled_cols` with no filter: the graph search.
- `original` in the rerank: the graph is disabled (`m` 0), so it is the
  plain search over the `has_id` points. It reads them in batches of 64
  (`point_scorer.rs:485-534`, `vector_storage/common.rs:22`).

### 8.5 The HNSW walk

```mermaid
flowchart TD
    EP["entry point<br/>top layer"] --> DESC["greedy descent<br/>beam width 1, layers L..1"]
    DESC --> L0["layer 0: search_on_level<br/>ef = max(hnsw_ef, oversampled top)"]
    L0 --> POP["pop the best candidate"]
    POP --> STOP{"score < worst of the ef best?"}
    STOP -->|yes| DONE["return the ef best"]
    STOP -->|no| LINKS["read its links<br/>keep the unvisited ones"]
    LINKS --> SCORE["score them as one batch<br/>(MaxSim on int8 codes)"]
    SCORE --> PUSH["push into candidates and the ef best"]
    PUSH --> POP
```

- **The effective `ef` is 200, not 128.** Layer 0 uses
  `ef = max(ef, top)` (`graph_layers.rs:556`), and `top` is the
  oversampled top, 2.0 × 100 = 200 (`hnsw/read_view/search.rs:58,139-141`).
  Thus an `hnsw_ef` below 200 does not change the walk at this limit. It
  still caps the per-segment top when `limit` is above it (section 8.3).
- **The batch** in the regular walk is "all unvisited neighbours of one
  node" (`graph_layers.rs:116-153`). Visited flags are u8 generation
  counters from a pool (`index/visited_pool.rs:19-128`).
- **The batched walk of 1.19** (`graph_layers_batched.rs:355-414`) takes up
  to 4 candidates at a time and reads their links in one I/O call. It
  runs only with `async_hnsw_graph` (default off), io_uring `auto`, and a
  `cold` graph (`graph.rs:75-117`). With the defaults, the walk is the
  regular one.
- **The software prefetch of 1.19** in `QuantizedRamStorage::for_each_batch`
  (`quantized_ram_storage.rs:129-172`) does not run for multivector
  MaxSim. The rows of one point are contiguous, and contiguous offsets
  skip the prefetch (`query_scorer/mod.rs:122-142`). This is from the
  code; it is not measured.
- **Inline vectors are not possible for multivectors**: the multivector
  scorers do not support byte scoring
  (`quantized_multi_query_scorer.rs:132`, `multi_metric_query_scorer.rs:123`).

### 8.6 Scoring and rescore

- **Quantized or raw scorer:** the walk uses the quantized copy if it
  exists and the request does not set `ignore` or `exact`
  (`index/vector_index_search_common.rs:15-25`).
- **The prefetch rescore:** each segment scores its 200 int8 candidates
  again with f32 MaxSim and keeps 100. The f32 kernel is
  `dot_similarity_avx`, 4 × 8-lane FMA (`spaces/simple_avx.rs:193-233`).
  The f32 rows come from the mmap storage (section 6). The computed cold
  read is 200 × 40 KiB per segment, about 140 MiB per prefetch over 18
  segments. The C240 measured about 340 MB per prefetch cold on
  2026-10-15. The cause of the difference is not known; read
  amplification in ZFS (128 KiB records) or in the kernel read-ahead is
  possible.
- **The rerank does not read the f32 `original`.** With `rescore: false`
  and no oversampling, the final score is MaxSim on the binary codes. The
  2026-10-15 measurement agrees: top-1 matches the f32 rank for only
  0.54 of the queries.

### 8.7 After the scores

- The core searches and the rerank carry no payload
  (`planned_query.rs:359-360`). Qdrant reads the payload once, for the
  final 10 points (`local_shard/query.rs:109-201`).
- There is **no query or result cache** in the path. The only reuse is
  the visited-list pool, the page cache, and the grouping of searches
  with the same params.

## 9. What this means for `dtic_archive_pages`

| # | Fact | Effect | Action to consider |
|---|---|---|---|
| 1 | The prefetch walk uses `ef = max(hnsw_ef, 2.0 × limit)`, which is 200 at `top_k` 5 | an `hnsw_ef` below 200 does not change the walk; it only caps the per-segment top when `limit` is above it. The 2026-09-23 `ef` 256 gain came from 256 > 200 | none; `query-path.md` §4.4 already has this |
| 2 | The rerank scores with the binary codes only | top-1 agrees with f32 on 0.54 of queries | the TurboQuant `original` test (T4) |
| 3 | The binary multivector kernel is SSE4.2 on every CPU | the rerank cannot get faster from a newer CPU's SIMD | TurboQuant on `original` uses VNNI |
| 4 | Multivector f32 reads are synchronous mmap faults | the cold prefetch rescore depends on the L2ARC | an L2ARC warm-up |
| 5 | The 1.19 batched walk and the software prefetch do not run | the upgrade gain came from elsewhere | none |
| 6 | No AVX-512 code runs for the current config on the 6252 | as stated before | only TurboQuant changes this |
| 7 | A quantization `PATCH` is a config mismatch for every segment | a rebuild of all 18 segments | test on a copy first (the plan) |
| 8 | The HNSW build quantizes first, then builds the graph | with TurboQuant, the build is partly VNNI | T1 and Q5 in the plan |

## 10. Glossary

| Term | Meaning |
|---|---|
| Segment | A self-contained unit of storage and search: id tracker, vectors, quantized copies, indexes, payload. |
| Appendable segment | A segment that accepts upserts. Its storage is chunked and growable. |
| Proxy segment | A wrapper that keeps an input segment readable while the optimizer rebuilds it. |
| Internal offset | The point number inside one segment, 0…N−1. |
| Op number | The WAL index of an operation. Points and segments store the last op number that changed them. |
| Oversampling | The factor on `limit` for the candidates that the quantized search returns. |
| Rescore | A second scoring of the candidates with the full vectors. |
| Asymmetric scoring | A query (f32, or encoded at high precision) against stored codes. |
| Symmetric scoring | Stored codes against stored codes, as in the HNSW build. |
| TQ+ | TurboQuant with a per-coordinate shift and scale. Qdrant uses it for every TurboQuant quantization config. |
| MaxSim | For each query row, the maximum similarity over the stored rows; the sum of these maxima. |
| `pinned`, `cached`, `cold` | The 1.19 memory placements: heap copy; page cache loaded at start; page cache on demand. |

## 11. Reading list

Each link was opened on 2026-10-19. ★ marks the items to read first.

**Architecture and storage**

- ★ [Storage](https://qdrant.tech/documentation/manage-data/storage/): appendable and non-appendable segments, storage tiers, the WAL.
- ★ [Immutable data structures in Qdrant](https://qdrant.tech/articles/immutable-data-structures/) (2024-08): why immutable segments, perfect hashing, the cost of 4 KB page reads.
- [Qdrant internals, article index](https://qdrant.tech/articles/qdrant-internals/).
- [Capacity planning](https://qdrant.tech/documentation/capacity-planning/): size formulas for each part and each tier.
- [Snapshots](https://qdrant.tech/documentation/snapshots/): a snapshot restores only to the same minor version or the next one.
- [Inside qdrant/qdrant](https://pyshine.com/qdrant/) (third party, 2026-10): a code walkthrough of `lib/segment`, the optimizers, proxy segments and the WAL.

**Optimizer**

- ★ [Optimizer](https://qdrant.tech/documentation/operations/optimizer/): vacuum, merge and indexing; the proxy segment.
- [Configure the optimizer for predictable latency](https://qdrant.tech/articles/tuning-qdrant-optimizer/): thresholds and `prevent_unoptimized`.
- [Qdrant 1.17](https://qdrant.tech/blog/qdrant-1.17.x/): update queue, `prevent_unoptimized`.

**HNSW and filters**

- [Indexing](https://qdrant.tech/documentation/manage-data/indexing/): HNSW, payload indexes, ACORN.
- ★ [Filtered vector search: what ACORN fixes](https://qdrant.tech/articles/filtered-vector-search-acorn/) (2026-08): the query planner and `full_scan_threshold`.
- [Filterable HNSW](https://qdrant.tech/articles/filterable-hnsw/) (2019): the original design of the extra payload links.

**Quantization**

- ★ [TurboQuant in Qdrant](https://qdrant.tech/articles/turboquant-quantization/) (2026-05): rotation, Lloyd-Max codebook, the SIMD kernels, recall against SQ, BQ and PQ.
- [Quantization guide](https://qdrant.tech/documentation/manage-data/quantization/): all types, oversampling and rescore.
- [Scalar quantization](https://qdrant.tech/articles/scalar-quantization/) (2023, updated with 1.19.2 runs).
- [Product quantization](https://qdrant.tech/articles/product-quantization/) (2023).
- [Binary quantization](https://qdrant.tech/articles/binary-quantization/) (2023; still uses `always_ram`).

**Multivectors**

- ★ [PDF retrieval at scale with ColPali/ColQwen](https://qdrant.tech/documentation/tutorials-search-engineering/pdf-retrieval-at-scale/): the `original` (`m` 0) + pooled rows and columns design that this service uses.
- [Vectors: multivectors](https://qdrant.tech/documentation/manage-data/vectors/): `multivector_config`, `max_sim`, and the `turbo4` datatype.

**Blobstore (Gridstore)**

- ★ [Introducing Gridstore](https://qdrant.tech/articles/gridstore-key-value-storage/) (2025-02): the design and why RocksDB went. Partly out of date.
- [`lib/blobstore/readme.md`](https://github.com/qdrant/qdrant/blob/master/lib/blobstore/readme.md): the current format.

**Memory and I/O**

- ★ [Memory tiers](https://qdrant.tech/documentation/ops-configuration/memory-tiers/): `pinned`, `cached`, `cold` for each part, and the conversion from the old flags.
- [Qdrant 1.19](https://qdrant.tech/blog/qdrant-1.19.x/): the `memory` setting and `turbo4`.
- [When your collection outgrows RAM](https://qdrant.tech/articles/when-your-collection-outgrows-ram/): eviction and the rescore cost.
- [io_uring](https://qdrant.tech/articles/io_uring/) (2023, edited for 1.19).

**Query API**

- [Hybrid queries](https://qdrant.tech/documentation/search/hybrid-queries/): nested prefetch and multistage rescore.
- [Low-latency search](https://qdrant.tech/documentation/search/low-latency-search/): `indexed_only`, `prevent_unoptimized`.

I found no Qdrant talk on storage, segment or Gridstore internals.
DeepWiki for qdrant/qdrant returned HTTP 429, so I could not check it.
