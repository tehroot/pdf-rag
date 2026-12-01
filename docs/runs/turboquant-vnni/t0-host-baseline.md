# T0: host baseline (2026-11-01)

Plan section: "T0: host baseline (read-only)" in
[`../../plans/turboquant-vnni-test-v1.md`](../../plans/turboquant-vnni-test-v1.md).
Host: C240 `vector-store`, `10.40.0.167`, reached through the jump host
`root@10.30.0.1`. All commands ran as `<user>`, with no sudo.

State: done. The root items ran on 2026-11-02 (the user ran
[`scripts/t0_sudo.sh`](scripts/t0_sudo.sh)); see section 5.7.

## 1. Purpose

T0 records the state of the host before any test, so that later
numbers have a reference. It answers four questions:

1. Did the hardware change since the 2026-10-11 benchmark? (Memory
   bandwidth and compute rate.)
2. What exactly is in the production collection? (Segment count, token
   count, quantization config.) T2 copies this config, and every size
   estimate in the plan depends on the token count.
3. Can the host run the Python tools of T2a and T3m at full speed?
4. Can the host reach the package hosts that T0 and T1 need?

## 2. Effect on the host

| Kind | What |
|---|---|
| **Created** | `/srv/pdf-corpus/ingest/tq/.venv` (126 MB): a Python venv with NumPy 2.5.4, qdrant-client 1.20.0, grpcio 1.85.1, protobuf 7.36.2, from PyPI. `~/tq-t0/` (24 KB): logs and the timing script. |
| **Changed** | 2026-11-02, by the user's sudo run: the Debian packages `linux-cpupower` 6.12.113-1 (gives `turbostat`) and `linux-perf` 6.12.113-1 (gives `perf`) are installed. Nothing else: the system Python, the system BLAS, Qdrant, the datasets and the firewall are as before. |
| **Only read** | `/tank/qdrant/collections/dtic_archive_pages/0/segments/*/segment.json` and `*/vector_storage-*/quantized.meta.json` (small JSON files), the sizes of the storage files, `GET /collections/...` on the production Qdrant, `/proc`, `/sys`. |
| **Short load** | The memory benchmarks allocated 8–9.6 GB for a few seconds each. The kernel took that RAM from the page cache, so some cached f32 pages of `dtic_archive_pages` left RAM (`Cached` went from 152.3 GiB to 148.5 GiB, about 4.1 GB). The next query that needs those pages reads them from disk once. The CPU benchmarks used all 48 cores for about 2 s each. No user query ran at that time (load average 0.08). |
| **Firewall** | Not changed. Claude exported the running config and prepared an apply file. The user applies it. See "Open items". |

Nothing in T0 wrote to a Qdrant collection or to a ZFS dataset.

## 3. Concepts

### 3.1 How Qdrant stores `dtic_archive_pages` on disk

A collection is split into **segments**. Each segment is a directory
with its own copy of every storage structure. A search runs on all
segments in parallel and merges the results.

```
/tank/qdrant/collections/dtic_archive_pages/0/segments/<uuid>/
├── segment.json                    config of this segment (index type, quantization)
├── vector_storage-original/
│   ├── vectors/chunk_*.mmap        f32 tokens, 320 × 4 B each (the "full copy", on disk)
│   ├── offsets/chunk_0.mmap        for each page: where its tokens start, how many
│   ├── quantized.data              the 1-bit codes, loaded into RAM (always_ram)
│   ├── quantized.offsets.data      8 B per page: the page's place in quantized.data
│   └── quantized.meta.json         dim, token count, distance
├── vector_storage-pooled_rows/     the same files; quantized.data holds int8 codes
├── vector_storage-pooled_cols/
├── vector_index-original/          no graph: m = 0, so `original` is used only to rerank
├── vector_index-pooled_rows/       the HNSW graph for the prefetch
└── vector_index-pooled_cols/
```

A page is one **point**. A point has three named vectors. Each named
vector is a **multivector**: a list of 320-dim tokens. `original` has
about 1,255 tokens for each page. `pooled_rows` and `pooled_cols` have
exactly 32 tokens each.

The file `quantized.meta.json` has a field `count`. For a multivector,
this is the number of **tokens** in the segment, not the number of
pages. T0 used this field to get the exact token count with no scan of
the vectors.

`"distance_type": "Dot"` in that file is correct for a `Cosine`
collection. Qdrant normalizes every vector to length 1 when it stores it,
and the dot product of two unit vectors is their cosine.

### 3.2 Why a 1-bit code of 320 dims takes 48 bytes

320 bits are 40 bytes. But the binary quantizer stores the bits in
`u128` words of 16 bytes when the dim is above 128
(`encoded_vectors_binary.rs:267`, `get_storage_size`) [source]. 320
bits need ⌈320 ÷ 128⌉ = 3 words = 48 bytes. The last 64 bits of each
token are always zero. The measured files agree: 48.00 bytes per token
in all 17 segments [measured].

This matters for the RAM column of every size table: the binary
`original` uses 20 % more RAM than the 40 B figure in the plan.

TurboQuant does not use these words. It packs its bits into bytes and
pads the dim only to a multiple of 8, 4 or 2 (`turboquant/encoding.rs:195`)
[source]. 320 is already a multiple of 8, so TurboQuant has no padding
at 1, 2 and 4 bits.

### 3.3 The empty 18th segment

`GET /collections` reports 18 segments. Only 17 hold data. The 18th
(`d6c3f995…`, made 2026-10-15) is an **appendable plain segment** with
`version` 0 and no points. Qdrant keeps one appendable segment so that
new points have a place to go; the 17 others are optimized (HNSW,
quantized) and do not take new points.

This changes one statement in the plan: with `rescore: true`, each
segment rescores its own binary top. 17 data segments give up to 170
rescored pages, not 180.

### 3.4 Memory interleave, and why the bandwidth fell

A Xeon Gold 6252 has 6 memory channels. The memory controller spreads
consecutive cache lines over all 6 channels (**interleave**), so one
large read uses all 6 at the same time. Interleave needs the same
capacity on each channel.

The DIMM layout read from EDAC (`/sys/devices/system/edac/mc`) [measured]:

| Socket | Channel 0 of MC 0 | Other 5 channels |
|---|---|---|
| CPU 0 | 64 GB | 16 GB each |
| CPU 1 | 64 GB | 16 GB each |

So each socket has two regions:

- 6 × 16 GB = **96 GB interleaved over 6 channels** (full bandwidth)
- the other 48 GB of the 64 GB DIMM, on **1 channel** (about 1/6 of the
  bandwidth)

The kernel does not choose a region for a page. A program that gets
pages from the 1-channel region reads slower. This is why the same test
gave 115 GB/s in one run and 147 GB/s in the next. The 2026-10-11 test
had 12 × 16 GB, all interleaved, and gave 181 GB/s.

The speed is not a cause. `dmidecode` (section 5.7) shows that the
64 GB DIMMs are rated 2400 MT/s and run at 2133 MT/s, the same as the
16 GB DIMMs.

### 3.5 Why the BLAS library matters for T2a

T2a computes a matrix product of the page tokens with the query tokens
(`sgemm`, single-precision general matrix multiply). NumPy does not do
this itself; it calls a BLAS library. The Debian system NumPy uses the
**reference BLAS**: plain loops, one core, no AVX-512. The NumPy wheel
from PyPI includes **OpenBLAS**, which selects a kernel for the CPU at
run time. On this CPU it selects `SkylakeX` (the AVX-512 kernel for
Skylake-SP and Cascade Lake).

The venv uses the wheel. The system Python is not changed.

## 4. Steps

### Step 1: the host answers

Done before this document (see the plan, "Host state read on
2026-11-01").

### Step 2: memory and compute benchmarks

Programs: `~/bench-2026-10-11/` on the host (`read_bw.c`, STREAM,
`peak.c`, `vnni_t.c`, built 2026-10-11 with gcc 14 `-O3
-march=cascadelake`). The same binaries ran again. Command form:

```sh
export OMP_PLACES=cores OMP_PROC_BIND=spread
OMP_NUM_THREADS=48 ./read_bw                                   # both sockets
OMP_NUM_THREADS=24 OMP_PROC_BIND=close numactl -N0 -m0 ./read_bw   # one socket, local memory
OMP_NUM_THREADS=24 OMP_PROC_BIND=close numactl -N0 -m1 ./read_bw   # CPUs of socket 0, memory of socket 1
OMP_NUM_THREADS=48 ./stream
OMP_NUM_THREADS=48 ./peak fma256|fma512|vnni512
OMP_NUM_THREADS=1 taskset -c 2 ./peak ...; ./vnni_t
```

`read_bw` sums an 8 GiB array, 12 times, and reports the best pass.
`numactl -N0 -m1` puts the threads on socket 0 and the memory on socket
1, so every read crosses the link between the sockets (the "remote"
case). The full log is `~/tq-t0/bench-2026-11-01.log` on the host.

### Step 3: clock per instruction type

The `peak` program reports an **implied clock** (instructions per second
÷ 2 ports). That is valid only if the instruction can issue twice per
cycle. A sample of `scaling_cur_freq` from `/sys` gave values that do not
agree with it (1,875 MHz against 2,330 MHz for AVX2), so those samples
are not used. The sudo script ran the three kernels under `turbostat`,
which reads the real clock from the CPU's counters (`Bzy_MHz` = the mean
clock while a core is busy). Results in section 5.7.

### Step 4: config and token count of the production collection

```sh
curl -s localhost:6333/collections/dtic_archive_pages
curl -s localhost:6333/collections/dtic_archive
# token count: sum of "count" in quantized.meta.json of each segment
```

The Python that summed the metadata read only `segment.json`,
`quantized.meta.json` and file sizes. It did not open a vector file.

### Step 5: symbols in the Qdrant binary

The sudo script ran `file` and `readelf -S` on `/proc/<pid>/exe` of the
production Qdrant process. Result in section 5.7.

### Step 6: the venv and one sgemm

```sh
python3 -m venv /srv/pdf-corpus/ingest/tq/.venv
.venv/bin/pip install numpy qdrant-client grpcio
.venv/bin/python -c "import numpy; numpy.show_config()"
OPENBLAS_NUM_THREADS=<n> .venv/bin/python scripts/sgemm_t.py
```

[`scripts/sgemm_t.py`](scripts/sgemm_t.py) times `T @ Q.T` with T =
200,000 × 320 and Q = 820 × 320, the shape of one T2a block, best of 5.

### Step 7: LAB egress

Tested from the host with `curl` to each host name:

| Host | Needed by | Result |
|---|---|---|
| `pypi.org`, `files.pythonhosted.org` | the venv | open (already in `LAB_EGRESS_HOSTS`) |
| `index.crates.io` | T1: cargo's crate index | blocked |
| `static.crates.io` | T1: crate downloads | blocked |
| `github.com` | T1: the two git dependencies of Qdrant (`qdrant/tonic`, `tikv/raft-rs`) | open |
| `static.rust-lang.org` | not needed: the Rust container image from Docker Hub has the toolchain | blocked |

### Step 8: the collection-level quantization of the pooled vectors

Read in step 4. See the results.

## 5. Results

### 5.1 Memory and compute [measured]

**Corrected by T1 (2026-11-03):** the VNNI rows below measure the old
benchmark program, not the CPU. VPDPBUSD runs at 2.0 per cycle, so
the 48-core peak is 12.3 T MAC/s. See `t1-kernel-benchmark.md`,
sections 3.4 and 5.7.

| Test | 2026-10-11 (12 × 16 GB) | 2026-11-01 (10 × 16 + 2 × 64 GB) |
|---|---|---|
| Read, 48 threads, both sockets | 180.7 GB/s | **115.2** first run; **143.3–147.5** in 3 later runs |
| Read, 96 threads | 179.0 GB/s | 128.8 GB/s |
| Read, one socket, local, 24 threads | 91–94 GB/s | 66.3 (node 0), 68.4 (node 1) first; 78.6–78.8 (node 0) later |
| Read, remote (CPU node 0, memory node 1) | 34 GB/s | 34.3 GB/s |
| Read, 1 thread | 12.2 GB/s | 11.3 GB/s |
| STREAM, 48 threads: Copy / Scale / Add / Triad | 156 / 114 / 130 / 131 GB/s | 98 / 82 / 87 / 80 GB/s (one run, right after the slow `read_bw` run) |
| AVX2 FMA, 48 threads | 1.73 T FMA/s, 2.25 GHz | 1.79 T FMA/s, 2.33 GHz |
| AVX-512 FMA, 48 threads | 3.03 T FMA/s, 1.97 GHz | 3.03 T FMA/s, 1.97 GHz |
| AVX-512 VNNI, 48 threads | 4.81 T MAC/s | 4.81 T MAC/s |
| 1 thread, AVX2 / AVX-512 implied clock | 2.4 / 2.0 GHz | 2.39 / 1.99 GHz |

`vnni_t`, one thread, VPDPBUSD per second:

| Kernel | Accumulators | G instructions/s |
|---|---|---|
| zmm | 10 | 1.478 |
| zmm | 20 | 0.443 |
| zmm | 28 | 0.442 |
| ymm | 20 | 0.559 |

**Reading of 5.1.** The compute rates did not change: the CPU, the
clock limit and the C-state setting are the same. The memory rates fell
by 20–36 % and change from run to run. Section 3.4 gives the cause. The
remote rate (34 GB/s) did not change, because the link between the
sockets sets that rate, not the DIMMs.

Effect on the plan: any memory-bound number in T3 and T4 (the prefetch
over the int8 copies, the rerank over the binary copy) depends on where
the pages of `qdrant-tq` land. The plan's risk item "the single-channel
RAM region" is now a measured fact. Each timing series must be repeated
after one restart of `qdrant-tq`, as the plan says.

The `vnni_t` drop from 10 to 20 accumulators is not explained. 20 zmm
accumulators plus 2 inputs fit in the 32 zmm registers, so the drop
probably comes from the compiler (the accumulators stay in memory). It
is the same binary as on 2026-10-11. A look at the assembly is a good
first item for T1.

### 5.2 Production collection [measured]

| Item | `dtic_archive_pages` |
|---|---|
| Points (pages) | 934,834 |
| Segments | 18 reported; **17 with data** + 1 empty appendable |
| Pages per data segment | 46,717 to 60,619 |
| `original` tokens | **1,173,656,993** (mean 1,255.5 per page) |
| `original` binary codes in RAM | 56.34 GB (48 B per token) |
| `original` f32 on disk | 1,566 GB of chunk files (1,502 GB of tokens + 4.3 % unused chunk space) |
| `pooled_rows`, `pooled_cols` tokens | 29,914,688 each (exactly 32 per page) |
| Pooled int8 codes in RAM | 9.69 GB each, 19.38 GB together (324 B per token: 320 codes + 4 B correction) |
| Pooled f32 on disk | 38.65 GB each |
| Pooled quantization (collection level) | `scalar`, `int8`, `quantile` 0.99, `always_ram` true |
| `original` quantization (per vector) | `binary`, `always_ram` true |
| HNSW (collection level, used by the pooled vectors) | `m` 16, `ef_construct` 100, `full_scan_threshold` 10,000, `on_disk` false |
| Optimizer | `default_segment_number` 18, `max_segment_size` 100,000,000 KB, `indexing_threshold` 20,000, `max_optimization_threads` 5 |

The int8 metadata of one segment shows how int8 works:
`{"alpha": 0.0036162878, "offset": -0.23317887, "multiplier": 0.000013077538}`.
In outline, the quantizer maps each f32 value v to an integer of about
(v − offset) ÷ alpha, clipped to 8 bits. `quantile` 0.99 sets the range
so that it holds 99 % of the values; the extreme 1 % are clipped, which
gives a finer step to the other 99 %. (Outline only: the exact formula
and the use of `multiplier` are not read in the source yet.)

| Item | `dtic_archive` (text, not in the test) |
|---|---|
| Points | 2,012,201, 8 segments, status green |
| Vector | 384 dims, `Cosine`, no quantization, no `on_disk` |

### 5.3 RAM [measured]

| Item | Value |
|---|---|
| `MemTotal` | 282.6 GiB |
| Production Qdrant RSS | 216.3 GiB |
| All anonymous memory (`AnonPages`) | 96.2 GiB |
| Page cache | 148.5–152.3 GiB |

The Qdrant RSS (216 GiB) is larger than all anonymous memory on the
host (96 GiB). RSS also counts the pages of mapped files that are in
RAM, and Qdrant maps the f32 vector files. The anonymous memory of
Qdrant is about 77 GiB [estimate: 96.2 GiB of all anonymous memory,
less 17.4 GiB for `colpali-server` and about 1.3 GiB for the other
processes]. That agrees with the codes: 56.3 GB binary + 19.4 GB int8 =
70.5 GiB, plus the heap. The other about 139 GiB of the RSS is page
cache, which the kernel can drop when another process needs RAM.
The "216 GiB RSS" figure in the plan is thus not 216 GiB of fixed use.

### 5.4 ZFS [measured]

| Item | Value |
|---|---|
| ARC max / size | 24 GiB / 22.1 GB |
| ARC hits / misses since boot | 125.5 M / 8.26 M |
| L2ARC filled | 147.8 GB of about 3.7 TB |
| L2ARC hits / misses since boot | **43** / 8.25 M |

The L2ARC almost never hits. A read that misses the ARC goes to the HDD
mirrors. This is not part of the plan, but it affects T3 and T4 with
oversampling 2.0 (which reads f32 rows for the rescore): those reads go
to the HDDs.

### 5.5 Python and BLAS [measured]

`numpy.show_config()` in the venv: BLAS `scipy-openblas` 0.3.34,
`DYNAMIC_ARCH`, core `SkylakeX`, `MAX_THREADS` 64.

| Threads | Time for 200,000 × 320 × 820 | Rate |
|---|---|---|
| 1 | 1,123.5 ms | 0.05 T FMA/s |
| 24 | 53.5 ms | 0.98 T FMA/s |
| 48 | 63.6 ms | 0.83 T FMA/s |
| 64 | 55.8 ms | 0.94 T FMA/s |
| 24, socket 0 only (`numactl -N0 -m0`) | 67.0 ms | 0.78 T FMA/s |

One thread does 46.7 G FMA/s, about 23 FMA per cycle at 2.0 GHz, out
of 32 for two AVX-512 FMA ports. The kernel thus uses AVX-512. The
multi-thread rate is about 1/3 of the 3.03 T FMA/s peak; the cause is
not measured, and it does not matter for T2a (next line).

Effect on T2a: the full scan needs about 16.5 T FMA (next section). At
0.9 T FMA/s, the compute takes about 18 s [estimate]. The read of about
80 GB from the HDDs takes about 4 minutes. The disk still sets the time.

### 5.6 Conditions to keep fixed (recorded)

| Item | Value |
|---|---|
| Qdrant | 1.19.2, commit `016542aa5deb6c66380bb137badf73d54f742bde`, image `qdrant/qdrant@sha256:b7b0444c4c351c970b98e90a6f89c2ee4287c65b44e52b4cb503fa5b2aa927ad` |
| Kernel | 6.12.113+deb13-amd64 |
| BIOS `PackageCStateLimit` | C0/C1, not changed (user decision 2026-11-01). One thread: 2.39 GHz AVX2, 1.99 GHz AVX-512 |
| Governor / `intel_pstate` / `no_turbo` | `powersave` / `active` / 0 |
| `vm.swappiness` | 60; swap 47 GiB, 0 used |
| PSI memory | 0.00 (avg10, avg60, avg300) |
| Ingest queue | 0 queued, 0 in progress (22,392 jobs in total) |
| Other processes | `colpali-server` RSS 18.2 GB, ingest JVM 0.75 GB, `llama-server` 0.1 GB |
| Load average | 0.08 |

### 5.7 Root items (2026-11-02) [measured]

**Clock under load** (`turbostat --Summary`, 48 threads, one per core):

| Kernel | Rate | `Bzy_MHz` | `Busy%` | Package power (both) | Instructions per cycle per core |
|---|---|---|---|---|---|
| AVX2 FMA | 1.79 T FMA/s | 2,356 | 48.6 | 211 W | 1.98 |
| AVX-512 FMA | 3.01 T FMA/s | 1,978 | 48.8 | 221 W | 1.98 |
| AVX-512 VNNI | 4.81 T MAC/s | 1,991 | 49.6 | 202 W | **0.79** |

`Busy%` is about 49 because 48 of the 96 logical CPUs run; the other 48
are the idle hyper-thread siblings. The power is far below the limit
(2 × 150 W TDP), so power does not limit the clock; the C0/C1 BIOS limit
does.

The last column is instructions per second per core ÷ `Bzy_MHz`. Both
FMA kernels reach 2 per cycle: both vector ports work. VPDPBUSD reaches
only 0.79 per cycle at the same clock as AVX-512 FMA. So the low VNNI
rate of 2026-10-11 is not a clock effect. The `implied clock 0.78 GHz`
that `peak` prints for VNNI is wrong: the program assumes 2 per cycle.
The cause of 0.79 per cycle is a question for T1 (port assignment of
VPDPBUSD on Cascade Lake, and the `vnni_t` accumulator result in 5.1).

**Qdrant binary:** `ELF 64-bit LSB pie executable ... not stripped`,
section `.symtab` present, no `.debug_*` sections. `perf` can thus name
the hot functions (for example `dotprod_raw_avx512_vnni` in T3), but it
cannot show source lines.

**Containers:** `pdf-rag-qdrant`, `pdf-rag-colpali`, `pdf-rag-llama`
healthy; `pdf-rag-http` "unhealthy" for 2 weeks. The unhealthy state is
a false alarm: the image healthcheck (`server-http/Dockerfile:37`)
probes `/q/health`, which returns 404 because the build has no health
extension. The service answers: `GET /kb` 200 in 0.79 s,
`GET /q/openapi` 200. Not part of this plan; see "Open items".

**DIMMs** (`dmidecode -t memory`, and the CIMC inventory, which agrees):

| Slots | Module | Rated | Configured | Ranks |
|---|---|---|---|---|
| A1, G1 (channel A of each CPU) | 64 GB Samsung `M386A8K40BM1-CRC` | 2400 MT/s | 2133 MT/s | 4 |
| B1–F1, H1–M1 | 16 GB SK hynix `HMA42GR7MFR4N-TF` | 2133 MT/s | 2133 MT/s | 2 |
| A2–M2 | empty (12 slots) | | | |

All 12 second slots are free, so 24 × 16 GB fits with no removal of a
16 GB module.

**Module type.** The user states that all 12 modules are RDIMMs
(2026-11-02). Thus the layout is a supported RDIMM-only layout, and the
only memory issue is the capacity mismatch per channel (section 3.4).
Note for the record: the Samsung part-number prefix `M386` is usually
an LRDIMM prefix (`M393` = RDIMM) [external]. The `Type Detail` line of
`dmidecode -t 17` was not captured in this run.

## 6. Corrections to the plan

| Plan statement | Fact from T0 | Effect |
|---|---|---|
| 18 segments; rescore of up to 180 pages | 17 data segments + 1 empty; up to 170 pages | G2 correction text; the projection to production uses 17 |
| Binary = 40 B per token | 48 B per token (u128 words) | Size table row "binary"; RAM figures |
| `original` ≈ 1.19 billion tokens, ≈ 1,275 per page (estimate) | 1,173,656,993; 1,255.5 per page | TurboQuant `original` sizes are 1.4 % lower |
| T2a: 63.75 M tokens, 82 GB, 16.7 T FMA | 62.8 M tokens, 80.3 GB, 16.5 T FMA (for 50,000 pages at the mean) | small |
| Memory: 181 GB/s, 91–94 GB/s per socket | 115–147 GB/s, 66–79 GB/s per socket, changes per run | the bandwidth numbers in the plan and in `query-path.md` are old |
| T2a compute: 11 s at half of 3.03 T FMA/s | about 18 s at the measured 0.9 T FMA/s | none: the disk sets the time |
| Production Qdrant RSS 216 GiB, as a fixed load | about 77 GiB is fixed (anonymous); about 139 GiB is page cache that the kernel can drop | more RAM headroom for `qdrant-tq` than the plan assumed |

Not checked yet: the plan says each TurboQuant token has 8 B of
extras. For `Cosine`, `compute_l2_length` returns `None`
(`turboquant/encoding.rs:206`) [source], so the extras can be 4 B. T2
measures the real size.

## 7. Open items

1. **Root items.** Done 2026-11-02 (section 5.7).
2. **Crate hosts for T1.** Done 2026-11-02. The user added
   `index.crates.io` and `static.crates.io` to `LAB_EGRESS_HOSTS`. After
   the apply, the pf table was empty (all LAB egress blocked) because of
   a stale hash file in the alias code; Claude cleared the hash, and the
   table holds 177 addresses again. From the C240: both crate hosts and
   PyPI answer 200. Details and the open refresh-interval question: the
   network changelog entry of 2026-11-02.
3. **Unrecorded firewall change.** The firewall config of 2026-10-26
   20:36 turned on NetFlow (all interfaces, target `127.0.0.1:2056`).
   The network changelog has no entry for it.
4. **`vnni_t` accumulator drop** (section 5.1). Closed by T1
   (`t1-kernel-benchmark.md`, section 3.4): GCC swapped the loops, so the
   20- and 28-accumulator runs were one dependency chain. The 0.79 per
   cycle of section 5.7 is also a benchmark artifact: VPDPBUSD runs at
   2.0 per cycle, and the 48-core peak is 12.3 T MAC/s, not 4.81.
5. **L2ARC with 43 hits** (section 5.4). Outside this plan. Record it
   for the storage work.
6. **Module type.** Closed: the user states all modules are RDIMMs
   (section 5.7).
7. **`pdf-rag-http` healthcheck** probes `/q/health`, which does not
   exist (section 5.7). A separate fix in the repo: add the
   `quarkus-smallrye-health` extension, or probe `/q/openapi`.

## 8. Decision: the DIMM layout stays (user, 2026-11-02)

The layout stays at 10 × 16 GB + 2 × 64 GB (288 GB) for all phases. It
does not go back to 12 × 16 GB, because 192 GB gives too little headroom
for bulk loads. 24 × 16 GB is a possible later purchase. The 64 GB DIMMs
cannot simply move to another machine: every platform needs matched
capacity per channel.

Effect on the tests:

- **Quality figures** (recall, nDCG, top-1 agreement) do not depend on
  the bandwidth. They are not affected.
- **Timing figures** in T3, T4, T3m and T5 vary with the page placement
  (section 3.4). Each `PATCH` rebuilds the quantized files, so each
  config gets a new placement. To keep the comparison fair:
  1. Measure each config in at least 2 windows, with a restart of
     `qdrant-tq` between them. Report the median and the spread.
  2. Run P0 (the int8 control) again in each window. Compare each
     config with the P0 run of the same window, not with an older P0.
  3. Record `numastat -p` for `qdrant-tq` in each window.
  4. Report a difference smaller than the P0 spread as "no result".
- **Projections to production** in T6 carry the note that production
  runs on the same mixed layout.
- **T1** (kernels in registers) and the T2a compute are not affected.
