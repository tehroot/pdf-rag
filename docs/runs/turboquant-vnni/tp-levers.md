# TP levers: what each one changes in a cold query (2026-12-07)

This document explains each lever of [TP §7.5](tp-nvme-profile.md#75-levers-from-the-numbers-not-tested):
the mechanism, the part of the TP numbers it acts on, the expected
effect, the cost and risk, and how to test it. No lever is tested yet.

**Legend for numbers.** **[measured]** = TP or TF on the C240.
**[source]** = read in the Qdrant 1.19.2 tree (`~/tq-build/stock`) or
the OpenZFS 2.3.9 tree (`/usr/src/zfs-2.3.9`) on the C240.
**[estimate]** = a calculation or a judgement, not a measurement.

## 1. The starting point

TP measured one cold query on the split layout: the prefetch on
`qdrant-pf` (pooled vectors, ZFS on the ADATA NVMe) and the rerank on
`qdrant-tq`. `tq50k` holds about one production segment of pages.

| Part of a cold query (mean 351.7 ms) | ms [measured] | Cold only? |
|---|---|---|
| int8 scoring in the HNSW walk (CPU) | 72 | no: also warm |
| kernel fault path in the Qdrant thread (CPU) | about 64 | yes |
| NVMe drive busy | 66 | yes |
| binary MaxSim in the rerank (CPU) | 48 | no: also warm |
| ZFS completion path (`z_rd_int`) | 28 | yes |
| Python test client | 23.5 | not in production |
| f32 rescore, HTTP, other | about 50 | mostly no |

**The ceiling for the storage levers.** The warm query (no disk reads)
takes 184 ms [measured]. A lever that only changes the storage path
(levers 1–6) can at most bring a cold query down to the warm time:
about 168 ms of gain per segment query. Levers 7–8 change the CPU work,
so they reduce cold and warm.

### 1.1 The read path of one cold row today

A candidate's `pooled_rows` vector is 32 × 320 × 4 B = 40 KiB, stored in
one piece in an mmap file (10 pages of 4 KiB). The f32 rescore reads it
through the mapping. [source: multivector storage is always chunked
mmap, no io_uring; qdrant-internals.md §6]

```mermaid
sequenceDiagram
    autonumber
    participant Q as Qdrant search thread
    participant K as Linux fault path
    participant Z as ZFS (DMU, ARC)
    participant N as NVMe
    participant T as ZFS z_rd_int thread
    Q->>K: touch page 1 of the row (page fault)
    K->>Z: zpl_read_folio → zfs_getpage → dmu_read
    Z->>Z: ARC miss: allocate a 128 KiB ARC buffer<br/>(the kernel zeroes it: init_on_alloc)
    Z->>N: read the 128 KiB record
    Note over Q: thread sleeps (state D)
    N-->>T: completion after about 240 µs
    T->>T: fletcher_4 checksum, copy into the ARC buffer<br/>(about 102 µs until the wake-up)
    T-->>Q: wake-up (2 µs)
    Z->>K: copy 4 KiB ARC → page cache page
    K-->>Q: map the page, continue
    loop pages 2 to 10 of the row
        Q->>K: page fault (no read-ahead)
        K->>Z: dmu_read: ARC hit, copy 4 KiB
        K-->>Q: map the page
    end
```

Per 128 KiB record [measured]: drive 240 µs, ZFS completion 102 µs,
kernel CPU in the thread about 225 µs, total about 570 µs. Per query:
283 records, about 10 page faults per record (2,823 major faults per
query), queue depth 1 for 99.1 % of the drive busy time.

### 1.2 Cost model per record (to read the TP2 results)

From the TP numbers, the software cost per record divides into three
kinds [estimate, derived from TP]:

| Kind | Scales with | Value from TP |
|---|---|---|
| bytes: checksum, copy into the ARC buffer, zeroing of the ARC buffer | bytes read | about 0.85 µs per KiB (about 110 µs per 128 KiB record) |
| fixed per record: zio pipeline, locks, wake-up | number of records | about 35 µs |
| per page fault: exception, page-cache lookup, `dmu_read` copy of 4 KiB, memcg charge | pages touched (10 per row, not the record size) | about 18 µs per fault |

The drive time per read is about 240 µs for 128 KiB on the ADATA at
queue depth 1 [measured]. TP has no point for other sizes.

## 2. Storage levers (cold only)

### Lever 1: mmap advice and the read-ahead window

**What it is.** Qdrant calls `madvise` on each mmap with a global
advice. The default is `Random` (`MADV_RANDOM`)
[source: `lib/common/common/src/mmap/advice.rs:17`]. The config key is
`storage.mmap_advice` with the values `random`, `normal`, `sequential`
[source: `src/main.rs:417`, `serde(rename_all = "snake_case")`]; as an
environment variable, `QDRANT__STORAGE__MMAP_ADVICE=normal`.

**Correction (TP2, 2026-12-07): the global advice does not apply to the
f32 rescore reads.** Qdrant opens each chunk file of the f32 vectors with
two mappings [source: `lib/common/common/src/universal_io/mmap/mod.rs:141-151`]:

| Mapping | Advice | Used by |
|---|---|---|
| read-write, `rw-s` | the global advice (`random` by default; `VmFlags rr`) | reads with the `Random` access pattern, and writes |
| read-only, `r--s` | always `Advice::Sequential` (`VmFlags sr`) | reads with the `Sequential` access pattern (`as_bytes::<P>`, `P::IS_SEQUENTIAL`, `mod.rs:582-588`) |

The rescore reads a whole row in order, so it uses the read-only,
sequential mapping. In the TP2 run, the resident pages of the chunk
files are all in the `sr` mapping, and `QDRANT__STORAGE__MMAP_ADVICE=normal`
changes only the `rw` mapping (`rr 124` → `rr 0`; `sr 124` in both)
[measured: `/proc/PID/smaps`]. Production Qdrant shows the same two
mappings per chunk file. Thus **the window (`read_ahead_kb`) is the
lever, not the advice.**

**How it works now.** On a page fault in a file mapping, Linux looks
for the page in the page cache. If it is not there, the kernel can read
ahead: read the faulting page and the next pages in one call. On the
sequential mapping, the kernel reads forward from the faulting page, up
to the window. Today this does not occur because ZFS sets the
read-ahead window of each mount to 0
[source: `zfs_vfsops.c:1334`, `sb->s_bdi->ra_pages = 0`]. The C240
shows `read_ahead_kb=0` for every `zfs-N` device [measured]. ZFS does
its own prefetch for `read()` calls, but this prefetch does not apply
to mmap faults.

Thus each 4 KiB page of a row is a separate fault: 10 faults per row
[measured: 2,823 major faults per query].

**What the lever changes.**

- **On ZFS:** a window > 0 (`/sys/class/bdi/zfs-N/read_ahead_kb`, a
  runtime setting that ZFS does not expect) lets one fault fill several
  pages in one call. But `zpl_readahead` fills the pages one at a time
  with the same `dmu_read` copy [source: `zpl_file.c:419-431`]. So it
  saves only the exception and lookup part of each fault, not the copy.
  A window that crosses into the next record also reads that record
  from the drive, synchronously, in the fault.
- **On XFS or ext4 (lever 3):** the window of the block device applies
  (128 KiB by default), and the mapping is already sequential. One
  fault starts one drive read of the window directly into page-cache
  pages. The kernel's fault-around (64 KiB, `fault_around_bytes`) then
  maps the pages that are already in the cache, so the other 9 pages of
  the row need no separate fault. No Qdrant setting is necessary.

**The limits of read-ahead.** The data of a row stays in the page cache
in all cases; the lever changes only how much one fault brings in.

| Limit | Value on the C240 | Set by |
|---|---|---|
| read-ahead window: the maximum that one fault reads | `read_ahead_kb` of the device under the file system: 128 KiB by default on the NVMe; 0 on each ZFS mount | `/sys/block/<dev>/queue/read_ahead_kb` (or `/sys/class/bdi/<bdi>/read_ahead_kb`); runtime. A file copies the value when it is opened, so Qdrant must restart after a change |
| fault-around: how many pages that are already in the cache one fault maps, so that they need no fault of their own | 64 KiB [measured: `fault_around_bytes`] | debugfs; not changed |
| size of one drive request | `max_sectors_kb` = 128 KiB on the ADATA [measured]; a larger window becomes several requests | the driver |
| page cache | no fixed limit: the free RAM; the kernel evicts the least-used pages under memory pressure | RAM |

The rows fit the pages exactly: a chunk file is 33,553,920 bytes =
819 rows × 40,960 bytes, so a row is 10 aligned 4 KiB pages
[measured: file size].

**The advice decides where the window goes** [source: `mm/filemap.c`,
`do_sync_mmap_readahead`; from memory, not checked in the 6.12 source]:

- `normal`: read-around. The window is centered on the faulting page,
  half before and half after. The first fault of a row is on its first
  page, so the half before is waste. A 128 KiB window covers the row
  (64 KiB after the fault) and reads about 88 KiB that the query does
  not use: about the waste of the ZFS 128K record today. A 64 KiB
  window covers only 32 KiB after the fault: 8 of the 10 pages, so the
  row needs a second read.
- `sequential` (the rescore mapping, always): the window starts at the
  faulting page and goes forward. The rows are page-aligned, so a
  window of 40 KiB is exactly one row; 128 KiB (the default) reads
  88 KiB of waste per cold row [estimate; TP2 measures it]. The kernel
  can also start an asynchronous read of the next window, which is
  waste for random rows.
- `random`: no read-ahead. Each page is one read.

The `normal` and `random` cases apply only to the `rw` mapping, which
the rescore does not read.

**Two caveats, not checked in the 6.12 source:**

1. With `normal`, the kernel counts the faults that miss the cache
   (`mmap_miss`). If the misses are much more than the hits (more than
   100 net), it stops the read-around for that file. This does not
   apply to the sequential mapping of the rescore.
2. Reclaim ignores the accesses through a mapping with `random` or
   `sequential` advice (`vma_has_recency`). The pages of such a mapping
   can leave the page cache sooner under memory pressure than pages
   mapped with `normal`. The rescore pages are in a sequential mapping
   today, in production as well. It matters where the hot rows must
   stay in RAM; TP2 does not test memory pressure.

**Expected effect [estimate].** On ZFS: a part of the "page fault,
other" CPU (24 ms per query), with a risk of more drive reads. On ext4
or XFS: see lever 3; the window decides the bytes per cold row.

**Cost and risk.** `read_ahead_kb` is a runtime setting of the block
device (or of the ZFS bdi); Qdrant must restart after a change. On a
plain file system, it applies to all files on that device. Reversible.

**Test (TP2).** On ZFS: `read_ahead_kb` 128 on the nvtest bdis. On ext4:
windows 0, 40, 64 and 128 KiB, plus `QDRANT__STORAGE__MMAP_ADVICE=normal`
at 128 KiB as a control. Compare major faults per query, drive reads
and bytes per query, and the time per query.

### Lever 2: ZFS `recordsize`

**What it is.** ZFS stores the data of a file in records of up to
`recordsize` (now 128K). The record is the unit of a drive read, of the
checksum and of the compression. To read any byte of a record that is
not in the ARC, ZFS reads, checks and caches the whole record.

**How it works now.** A row is 40 KiB; a record is 128 KiB. A row at a
random position covers on average 1 + (40 − 4) / 128 ≈ 1.28 records
[estimate], so an uncached row costs about 164 KiB of reads. The rest
of each record is only useful if another candidate's row is in it,
which is rare in a random candidate set. TF measured 2.3 × the bytes
that the rescore needs.

**What the lever changes.** A smaller record reads fewer unused bytes,
but a row covers more records, and each record is one more synchronous
wait.

| `recordsize` | records per uncached row [estimate] | KiB read per row [estimate] | waits per row |
|---|---|---|---|
| 128K (now) | 1.28 | 164 | 1.28 |
| 64K | 1.56 | 100 | 1.56 |
| 32K | 2.13 | 68 | 2.13 |
| 16K | 3.25 | 52 | 3.25 |

With the cost model of §1.2, the byte part falls (for example 164 →
68 KiB per row = about 80 µs less checksum, copy and zeroing), but the
fixed part and the drive latency floor occur more times per row. The
page-fault part does not change (10 pages per row at all sizes). The
drive time for 32 KiB or 64 KiB on this NVMe is not known. Thus the net
effect is open; it can be a small gain or a small loss on one segment.

**Interaction with 18 segments.** In production, 18 segment tasks run in
parallel, so the drive sees up to 18 reads at a time. Then the latency
floor per read counts less, and fewer bytes count more. A smaller
record is more likely to help in production than in a 1-segment test.

**Cost and risk.** `recordsize` applies only to new writes: a new
dataset and a full copy of the collection. More records = more ZFS
metadata (block pointers, ARC headers): at 32K, 78 GB is about 2.4 M
records per copy of the data [estimate]; small against the RAM.

**Test.** A second dataset on `nvtest` with `recordsize=32K` (and one
with 64K), a second `qdrant-pf` instance or a copy of `tq50k_pooled` on
it, one cold pass each. Best together with 18 segments (lever 6).

### Lever 3: XFS or ext4 on an mdadm mirror, in place of ZFS

**What it is.** The pooled instance uses a plain Linux file system on
the two NVMe drives, mirrored with Linux software RAID (mdadm RAID 1).
ZFS stays for `tank` and the main instance.

**How it works now (ZFS).** ZFS keeps file data in its own cache, the
ARC, not in the Linux page cache. An mmap needs the data in page-cache
pages. So each cold read on ZFS: allocates and zeroes an ARC buffer,
reads the record, checks the checksum, copies the data into the ARC
buffer (`arc_buf_fill`), and then copies each 4 KiB page from the ARC
into the page cache (`dmu_read`). The data is then in RAM two times. TP
measured this path at about 330 µs per record: 102 µs completion
path + about 225 µs CPU in the thread.

**What the lever changes.** On XFS or ext4, the page cache is the only
cache. A fault starts a block read straight into the page-cache pages
(DMA from the drive); there is no checksum, no ARC buffer, no copy. The
completion path is the block layer: the interrupt marks the pages
up to date and wakes the thread.

```mermaid
flowchart LR
    subgraph ZFS["ZFS today, per cold 128 KiB record"]
        direction TB
        Z1["fault"] --> Z2["allocate + zero<br/>ARC buffer"]
        Z2 --> Z3["NVMe read<br/>240 µs"]
        Z3 --> Z4["checksum + copy<br/>into ARC (z_rd_int)"]
        Z4 --> Z5["copy 4 KiB<br/>ARC → page cache"]
        Z5 --> Z6["9 more faults,<br/>each a 4 KiB copy"]
    end
    subgraph XFS["XFS or ext4, read-ahead window > 0, per cold row"]
        direction TB
        X1["fault"] --> X2["read-ahead: one NVMe read<br/>into page-cache pages"]
        X2 --> X3["completion:<br/>mark pages up to date"]
        X3 --> X4["fault-around maps<br/>the other pages"]
    end
```

**Expected effect [estimate].** The ZFS completion path (102 µs per
record) and most of the CPU in the thread (about 225 µs per record)
become a block-layer completion and 1–2 cheaper faults: perhaps
20–50 µs per row. On one segment query, that is up to about 80 ms of the
TP cold query, and it is the largest storage lever. The drive part (66
ms) stays. RAM: the pooled data is in RAM once, not two times, so the
78 GB of production fit better in the same memory.

**Requires a read-ahead window > 0 (lever 1).** The rescore mapping is
always sequential (lever 1, correction), so the block device window
applies without a Qdrant setting. With a window of 0, each 4 KiB page
of a row is one separate drive read, 10 serial reads per row; on a
NAND drive at about 80–100 µs per small read [estimate], that is slower
than today. With a window of 40–128 KiB, a row is one read.

**What you lose.**

| ZFS feature | Effect of its loss for the pooled copy |
|---|---|
| end-to-end checksums and self-repair from the mirror | a silent bit error in a pooled vector is not found. Enterprise drives have their own end-to-end protection; with option (a) of the architecture, the collection can be rebuilt from `tank`. |
| snapshots, `zfs send` | backup through Qdrant snapshots instead |
| compression | lz4 does almost nothing on f32 data [measured: lz4 1.8 % of the ZFS thread CPU] |
| one tool for all storage | a second kind of storage to operate: mdadm, XFS, `/etc/fstab`, monitoring of the md array |
| ARC memory limits | the page cache has no separate cap; the kernel evicts it under memory pressure, like other file data |

**Cost and risk.** The NVMe pool for the pooled instance is new in any
case (architecture §7), so the choice of file system costs nothing
extra in hardware. A wrong choice can be changed later with a copy.

**Test.** On the borrowed ADATA: destroy `nvtest`, make an XFS file
system on the partition (no mirror for the test), copy `tq50k_pooled`
again (about 10 min + 6 min index build, TF), run cold passes with
`random` and with `normal`, and with `read_ahead_kb` 64 and 128.

### Lever 4: `init_on_alloc=0`

**What it is.** The Debian kernel is built with
`CONFIG_INIT_ON_ALLOC_DEFAULT_ON=y`; `dmesg` shows `heap alloc:on`
[measured]. The kernel fills each new page and slab object with zeros
before it gives it out. This is a security hardening: a kernel bug that
reads memory before it writes it cannot leak old data.

**How it works now.** ZFS allocates a new ARC buffer for each record
that it reads, and the kernel zeroes it. The drive then writes over the
zeros at once. TP: `clear_page_erms` from `abd_alloc_chunks` ← `arc_read`
is about 12 ms of CPU per query [measured], about 43 µs per record. New
page-cache pages are also zeroed (a smaller part in TP).

**What the lever changes.** `init_on_alloc=0` on the kernel command line
stops the zeroing for the whole host.

**Expected effect [estimate].** About 12 ms per segment query on ZFS.
On XFS (lever 3) there is no ARC buffer, so only the page-cache pages
are zeroed, and the gain is smaller.

**Cost and risk.** A host-wide security setting; it needs a GRUB change
and a reboot of the C240 (all services). The host runs services on the
network. The gain is small against the other levers. **Recommendation:
last, and only if the other levers are not sufficient.**

**Test.** Only with a planned reboot; one cold pass before and after.

### Lever 5: a faster drive (Optane, Z-NAND)

**What it is.** A drive with a lower read latency. Optane P4800X: about
10 µs for 4 KiB; a 128 KiB read is about 60–70 µs with the transfer
[estimate]. Z-NAND (Samsung SZ985) is similar.

**How it works now.** The ADATA (consumer, DRAM-less) takes about
240 µs per 128 KiB read at queue depth 1 [measured]. This is 41 % of the
cost of a cold record and 18.7 % of a cold query.

**What the lever changes.** Only the drive part: 240 → about 65 µs per
read.

**Expected effect [estimate].** About 175 µs × 283 reads ≈ 50 ms per
segment query (about 15 % of the TP cold query). It matters more with
smaller records (lever 2: more reads, each with a latency floor) and
less with 18 parallel segments (a NAND drive serves many reads at the
same time). Enterprise TLC NAND with DRAM is probably between the ADATA
and Optane; TP has no point for it. Optane also keeps its latency while
it writes (ingest, merges); NAND does not.

**Cost and risk.** About $400 for 2 × P4800X 375 GB (used, 2026-12-07
asking price); used-drive risk, check SMART on arrival.

**Test.** Only after the purchase: the same cold pass on the new drive.

### Lever 6: segments of the pooled collection

**What it is.** The number of segments in `dtic_archive_pages_pooled`.
Each segment has its own HNSW graph. A query searches each segment in
its own task, in parallel [source: one `spawn_blocking` task per
segment, qdrant-internals.md §8.3].

**How it works now.** In each segment, the prefetch rescores its own
200 candidates per vector. So the f32 reads per query grow with the
number of segments: 18 segments read about 18 × the rows of one
segment. Inside a segment the reads are serial (queue depth 1); across
segments they run at the same time.

**What the lever changes.**

- **Fewer segments:** fewer rows to rescore in total, less I/O and CPU
  per query; but fewer reads in parallel, and larger segments take
  longer to build and merge.
- **More segments:** more reads in parallel (better for the drive and
  for the CPUs), but more total work per query.

**Expected effect [estimate].** Not known from TP, because `tq50k` has 1
segment. This is the largest open question for production: if the 18
tasks overlap well, a production cold query is about the time of one
segment query, not 18 ×.

**Test.** TF2: build `tq50k_pooled` with several segments (or a
synthetic 18-segment collection of production size on the NVMe), cold
passes, and the same profile as TP to see the queue depth.

## 3. CPU levers (cold and warm)

### Lever 7: an AVX-512 VNNI kernel for the int8 HNSW walk

**What it is.** The prefetch walks the HNSW graph with the int8 copy of
the pooled vectors. Each step scores a point with MaxSim: for each
query token, the maximum dot product over the point's 32 rows. Each dot
product is 320 int8 values. Qdrant computes it in
`impl_score_dot_avx` [source: `lib/quantization/cpp/avx2.c:25`]:

```c
__m256i s = _mm256_maddubs_epi16(v, q);              // 32 u8 × s8 → 16 i16 sums of 2
__m256i s_low  = _mm256_cvtepi16_epi32(...low...);   // widen to i32
__m256i s_high = _mm256_cvtepi16_epi32(...high...);
mul1 = _mm256_add_epi32(mul1, s_low);                // accumulate
mul1 = _mm256_add_epi32(mul1, s_high);
```

That is about 6 instructions for 32 multiply-adds on 256-bit registers.

**How it works now.** 72 ms per query, cold and warm [measured]: the
largest single part of the query, and 73.5 % of the warm prefetch CPU.

**What the lever changes.** AVX-512 VNNI has `vpdpbusd`: 64 u8 × s8
multiply-adds with the i32 accumulation in one instruction on a 512-bit
register. It uses the same operand types as `maddubs` (unsigned × signed
byte), so the kernel maps directly. The C240 measured 12.3 T MAC/s VNNI
peak [measured, c240 bench 2026-10-11].

**Expected effect [estimate].** The inner loop needs about 4 × fewer
instructions per multiply-add. The whole int8 part has other costs too
(memory loads of the vectors, the max over rows, the graph walk), and
AVX-512 lowers the clock (TC: license 2, 1.76 GHz). A realistic range:
72 ms → 35–50 ms per segment query, cold and warm.

**One check before a patch.** `maddubs` saturates each i16 sum of two
products at 32,767; `vpdpbusd` does not saturate (it adds into i32). If
the current encoding can reach the saturation, the two kernels give
different scores. The int8 query encoding must be read in
`encoded_vectors_u8.rs` before the patch.

**Cost and risk.** A patch to Qdrant (as TA/TB did for the binary
kernel) and a patched build to maintain at each upgrade.

**Test.** As TA/TB: a patched build, a kernel benchmark, then the K1/K2
query benchmarks and the quality check (the scores must be the same).

### Lever 8: the optg kernel for the binary rerank (TD)

**Correction 2026-12-08.** This lever is wrong as written. The gated
kernel (`optg`) runs only for TurboQuant storage
(`batches_score_points`); with binary `original` it uses the stock loop
and gives the same CPU (+1 %, TB). TD measured `optg` on bits2, not on
binary. Thus `optg` does not make the binary rerank faster. It makes the
bits2 rerank about 24 % cheaper in CPU (TB: 110.6 → 85.8 ms per K3
query). The user decided bits2 + `optg` for the rerank on 2026-12-08
(top-1 0.76 against 0.60 for binary, T4).

**What it is.** The rerank scores the ≤ 200 candidates with MaxSim on
the binary `original` vectors (popcount of XOR). TA/TB wrote a faster
kernel (option A, gated); TD measured it as "optg": +28–32 % K3
throughput at 1–32 clients [measured].

**How it works now.** The stock kernel: 48 ms of the 67 ms rerank
[measured, TP].

**Expected effect [estimate].** About 48 → 36 ms: about 11–15 ms per
query, cold and warm. The rerank runs on the main instance, so this
also applies to production without the NVMe change.

**Cost and risk.** The patched build (as lever 7). TB showed the gated
version keeps the binary scores unchanged.

## 4. Not a lever: the test client

`tp_bench.py` spends 23.5 ms per query in Python: it encodes the query
vectors as JSON two times (prefetch and rerank) and makes the union of
the ids [measured]. The Java service has its own encoding cost, which
is not measured here. TF and TP times include this 23.5 ms.

## 5. Summary and test order

**TP2 results (2026-12-07, [tp2-storage-levers.md](tp2-storage-levers.md)):**

| Lever | Measured on one segment, cold |
|---|---|
| 3 + 1: ext4 + read-ahead 64 KiB | **346 → 237 ms (−31 %)**, p90 453 → 278 ms; warm the same |
| 3 with read-ahead 0 | 375 ms (worse than ZFS) |
| 1 alone on ZFS (window 128 KiB) | 400 ms (+56 ms, a loss) |
| 2: `recordsize` 64K / 32K | 338 / 338 ms (−10 ms, −3 %) |
| `mmap_advice: normal` | no effect: the rescore mapping is always sequential |

After TP2, the cold query (ext4) is int8 walk 81, binary rerank 48,
client 24, drive 26, kernel 20, other 36 ms. The order below is the
plan before TP2; the next steps are now TF2 (segments), then the CPU
levers 7 and 8. Lever 4 (`init_on_alloc`) is no longer worth a test
(zeroing 0.9 ms on ext4); lever 5 (Optane) saves about 17–19 ms per
segment query at queue depth 1 [estimate].


| # | Lever | Acts on (TP, ms per segment query) | Expected gain [estimate] | Cost | Test order |
|---|---|---|---|---|---|
| 3 + 1 | ext4 or XFS + read-ahead window | ZFS completion 28 + kernel path 64 | up to about 80 ms | file system choice for the new pool | **1** (TP2) |
| 6 | segments | the 18 × factor of production | open; largest unknown | rebuild | **2** (TF2) |
| 2 | `recordsize` | bytes per read | open, ± | new dataset | 3 (only if ZFS stays) |
| 7 | int8 VNNI kernel | int8 walk 72 | 20–35 ms, also warm | Qdrant patch | 4 |
| 5 | Optane | drive 66 | about 50 ms | about $400 | after TP2/TF2 |
| 8 | optg rerank | binary MaxSim 48 | 11–15 ms, also warm | patched build (exists) | any time |
| 4 | `init_on_alloc=0` | zeroing 12 | about 12 ms on ZFS, less on XFS | host security, reboot | last |
| 1 alone on ZFS | ZFS bdi read-ahead window | part of 24 | small | config | with 2 |

The gains do not simply add: each lever removes a part, and the parts
that are left decide the next lever. TP2 (XFS on the borrowed ADATA)
and TF2 (segments) answer the two largest open points before a purchase.
