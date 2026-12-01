# T1: kernel benchmark (2026-11-03)

Plan section: "T1: kernel benchmark (no Qdrant data)" in
[`../../plans/turboquant-vnni-test-v1.md`](../../plans/turboquant-vnni-test-v1.md).
Host: C240 `vector-store`, `10.40.0.167`, through the jump host
`root@10.30.0.1`. Claude ran all commands. The sudo commands used the
password file `~/.config/cisco-utils/c240.pw` on the Mac (made by the
user on 2026-11-03), sent to `sudo -S` over ssh. The password is not
stored on the C240.

State: done. Section 5.1 has the short answer.
Raw logs: [`logs/t1-2026-11-03.log`](logs/t1-2026-11-03.log) (main run)
and [`logs/t1_extra-2026-11-03.log`](logs/t1_extra-2026-11-03.log)
(second run). The criterion data of each run is in
`~/tq-t1/results-2026-11-03/` on the C240.

## 1. Purpose

T1 measures the TurboQuant scoring kernels alone, with no Qdrant server
and no data from `dtic_archive_pages`. It answers:

1. How many nanoseconds does one 320-dim dot product take, for each
   kernel (scalar, SSE, AVX2, AVX-512 VNNI) and each bit size (1, 2, 4)?
2. What is the VNNI ÷ AVX2 ratio? This is the largest gain that VNNI
   can give inside Qdrant (plan Q4, Q6).
3. Does the ratio hold when all cores run at the same time (clock,
   shared memory)?
4. How fast are the kernels that the HNSW build calls (the *weighted*
   symmetric kernels, F5)? This is input for Q5.
5. Why did T0 measure only 0.79 VPDPBUSD per cycle? (T0 open item 4.)

## 2. Effect on the host

| Kind | What |
|---|---|
| **Created** | `~/tq-t1/` on the C240: the Qdrant v1.19.2 source (`qdrant/`, 50 MB), the vendored crates (`qdrant/vendor/`, 1.4 GB), the build output (`qdrant/target/`, 1.2 GB), an empty cargo cache (`cargo-home/`), the image tar (`rust-1.98.1.tar.gz`, 343 MB), the scripts, `vpdpbusd_asm` and the results (`results-2026-11-03/`). The Docker image `rust:1.98.1-slim-trixie` (1.8 GB on disk). On the Mac: the same source, the vendored crates and the image tar in the session scratchpad (deleted with the session), and the image in Docker Desktop. |
| **Changed** | Nothing. The scratch edit to `turbo_simd.rs` is in `~/tq-t1/qdrant` only. It is a copy of the source, not the source of the running Qdrant. |
| **Only read** | `/proc/cpuinfo`; the old benchmark binaries in `~/bench-2026-10-11` (disassembled). |
| **Load** | Two builds: 32 s and 8 s on 32 jobs. The main run (03:43–04:02 EST): one core for about 14 minutes, then 24 or 48 cores at the same time for about 5 minutes. The second run: one core for about 2 minutes, then 48 cores for 4 s. During the 48-core parts every physical core was busy, so a production query at that time was slower. Each benchmark process used a 64 MB buffer (48 × 64 MB = 3 GB at most). |
| **Firewall** | Not changed. The Docker pull and the crate download failed on the LAB egress filter (section 3.1). The image and the crates came through the Mac instead. |

Nothing in T1 wrote to a Qdrant collection, to `/tank`, or to the
production containers.

## 3. Concepts

### 3.1 Why the image and the crates came through the Mac

The LAB VLAN can reach only the hosts in the firewall alias
`LAB_EGRESS_HOSTS`. OPNsense resolves the host names in the alias to IP
addresses and puts the addresses in a pf table. A connection to an
address that is not in the table is dropped.

The alias has no refresh interval (`updatefreq` empty). So the table
holds the DNS answers from the time of the last apply. Content delivery
networks (CDNs) give different addresses over time. On 2026-11-03:

| Host | Addresses in the DNS answer | In the pf table |
|---|---|---|
| `production.cloudfront.docker.com` (Docker image layers) | 4 | 0 |
| `registry-1.docker.io` | 8 | 3 |
| `index.crates.io` | 4 | 0 |
| `static.crates.io` | 1 | 0 |
| `github.com` | 1 | 1 |

`docker pull` failed with `dial tcp 3.167.56.9:443: i/o timeout`. The
crate hosts, opened on 2026-11-02, were also not reachable any more.

A firewall change needs the user's approval. So T1 used a path that
needs no firewall change:

1. `docker pull --platform linux/amd64 rust:1.98.1-slim-trixie` on the
   Mac, then `docker save` to a tar, `scp` to the C240, and
   `docker load`.
2. `cargo vendor --locked` on the Mac. This downloads every crate in
   `Cargo.lock` (881 packages, including the git dependencies
   `qdrant/tonic` and `tikv/raft-rs`) into a `vendor/` directory. It
   checks each crate against the checksum in `Cargo.lock`. The
   directory went to the C240 with `tar | ssh`. A `.cargo/config.toml`
   tells cargo to use `vendor/` in place of crates.io.

The content is the same as a direct download: the same registry, the
same checksums.

**Image check.** After `docker load`, the C240 shows the image ID
`sha256:73817541…`, and the Mac shows `sha256:3807bfc7…`. These are
different objects, not different images. On the Mac, Docker shows the
*config* digest. `docker save` writes a new single-platform *index*
around the image, and the C240 shows the digest of that index. Two
checks show that the image is the same:

- The list of layer digests (`RootFS.Layers`) has the same SHA-256 on
  both hosts (`9e95dd13…`).
- The config digest `3807bfc7…` is the blob that the C240's own failed
  `docker pull` asked Docker Hub for (it is in the error URL).

### 3.2 The benchmark program

Qdrant's source has a benchmark file,
`lib/quantization/benches/turbo_simd.rs`. It uses the `criterion`
library. criterion runs a function many times and reports the time per
call as a 95 % interval: `time: [low mid high]`. This document uses the
middle value.

The benchmark makes a **pool** of random encoded vectors. By default
the pool is 64 MB, and the order of access is shuffled. 64 MB is much
larger than the CPU caches (L1d 32 KB and L2 1 MB per core, L3
35.75 MB per socket), so each call reads its vector from DRAM. This is
the **cold** case. The variable `TURBO_SIMD_POOL_KB` sets a smaller
pool. A 16 KB pool fits in L1, so the time is the kernel's compute
time only. This is the **hot** case.

**What a cold time means.** criterion calls the function again and
again, and the next vector does not depend on the last result. So the
CPU can start the DRAM read of the next call before the current call
ends. A cold time is therefore a *throughput* (calls per second with
overlap), not the latency of one call. In an HNSW search the next
vector depends on the last score, so there is less overlap. The cold
times are a lower limit for a graph walk. [estimate]

The benchmark groups that matter here:

| Group | What one call does | Where Qdrant uses it |
|---|---|---|
| `query{4,2,1}bit_dotprod_cold` | One encoded query (kept in cache) against one stored vector. "Asymmetric" scoring. | Every search, the MaxSim rerank, and the neighbour search in the HNSW build (F3, F4, F5a). |
| `query{4,2,1}bit_dotprod_scan` | One query against 512 stored vectors in a row. `per_vector` = 512 single calls; `batch` = one call for all 512. | `per_vector` is the MaxSim pattern (F3: one call per token pair). `batch` is what a batched MaxSim could get. |
| `query{4,2,1}bit_score_cold` | One stored vector against one stored vector, unweighted. | Nothing in TQ+ mode (Qdrant always uses TQ+). Shown for completeness. |
| `query{4,2}bit_score_weighted_cold` | One stored vector against another, with the TQ+ `D'²` weights. **Added for T1** (section 4, step 4). | The neighbour selection in the HNSW build at 2 and 4 bits (F5b). |
| `query1bit_score_cold` | The 1-bit vector-against-vector score. | The neighbour selection at 1 bit (F5b). |
| `query1bit_vs_bq_scalar8bits` | The TurboQuant 1-bit query against Qdrant's binary quantization with an 8-bit query. | The A1 option (plan Q7): an 8-bit query over the 1-bit `original` codes. |

Inside each group, each row is one kernel: `scalar` (plain Rust, the
reference), `sse`, `avx2`, `avx512_vnni`, and `dotprod` or `dispatch`.
`dotprod` / `dispatch` is the function that Qdrant calls. It picks the
kernel at run time.

### 3.3 Which kernel Qdrant picks on this CPU

`SimdBackend::detect()` (`turboquant/simd/mod.rs:50`) checks the CPU
features once and picks the first match: AVX-512 VNNI (needs `avx512f`,
`avx512bw`, `avx512vnni`), then AVX2, then SSE. The Xeon Gold 6252 has
all three AVX-512 flags, so the search kernels run VNNI.

Two kinds of kernel never use VNNI on this CPU:

- **The weighted symmetric kernels (2 and 4 bits).** The dispatcher
  sends both the `Avx512Vnni` and the `Avx2` backend to the AVX2 kernel
  (`query4bit/mod.rs:238-244`). There is no AVX-512 version.
- **The 1-bit vector-against-vector kernel** (`score_1bit_internal`) and
  the separate `Query1bitSimd` type. Their AVX-512 version needs
  `avx512_vpopcntdq`. This is an Ice Lake instruction. Cascade Lake
  does not have it (`/proc/cpuinfo` lists no `avx512_vpopcntdq`). So
  they use AVX2.

The 1-bit *query* kernel of the generic `QuerySimd` type
(`query1bit_dotprod_cold/avx512_vnni`) does have a VNNI version.

### 3.4 VPDPBUSD, and why T0 measured 0.79 per cycle

VPDPBUSD multiplies 64 pairs of 8-bit numbers (unsigned × signed) and
adds them, 4 at a time, into 16 32-bit sums. One instruction is 64
multiply-adds (MAC). A 320-dim dot product needs only 5 of them. So the
other instructions of a kernel (unpack the 4-bit codes, load, add the
16 sums, scale the result) can cost more than VPDPBUSD.

T0 measured 4.81 T MAC/s with `peak vnni512` on 48 cores. At the
measured clock (1,991 MHz) this is 0.79 VPDPBUSD per core per cycle.
`peak fma512` reached 1.98 per cycle.

The disassembly of the two old programs gives the cause:

- **`peak fma512`**: the loop has 16 `vfmadd132ps` and nothing else.
- **`peak vnni512`**: the loop has 16 `vpdpbusd`, about 32
  register-to-register copies (`vmovdqa32`, `vmovdqa64`), and one store
  to the stack. GCC 14 kept each accumulator in two registers and
  copied it on each iteration. The copies use the same vector ports as
  VPDPBUSD, so they take the place of VPDPBUSD.
- **`vnni_t` with 20 and 28 accumulators**: GCC swapped the two loops.
  The outer loop walks the accumulators in memory. The inner loop runs
  all 100 M iterations on **one** register. That is one dependency
  chain, so the rate is set by the *latency* of VPDPBUSD (each
  instruction waits for the last one), not by its throughput. This
  explains 0.443 G/s: about 1 instruction per 4.5 cycles.

The new program [`scripts/vpdpbusd_asm.c`](scripts/vpdpbusd_asm.c)
writes the loop in inline assembly, so the compiler cannot add
instructions. The loop body is exactly:

```
vpdpbusd %zmm31,%zmm30,%zmm0
vpdpbusd %zmm31,%zmm30,%zmm1
...                          (16 independent accumulators, zmm0..zmm15)
vpdpbusd %zmm31,%zmm30,%zmm15
dec    %rax
jne    <loop>
```

The FMA kernel in the same program has the same form.

### 3.5 Clock "licenses"

An Intel Xeon of this generation lowers the core clock when the core
runs wide vector code: a small drop for dense AVX2 code, a larger drop
for dense AVX-512 code. The clock goes back up some time after the
wide code stops. [external, Intel optimization manual] T1 measured the
clock of one core under each kind of code with `turbostat --cpu 2`
(section 5.5). This matters because the clock drop applies to *all*
code on that core while it lasts, not only to the vector kernel.

## 4. Steps

### Step 1: get the source and check the version

```sh
mkdir -p ~/tq-t1 && cd ~/tq-t1
git clone --depth 1 --branch v1.19.2 https://github.com/qdrant/qdrant.git
git -C qdrant log -1 --format=%H      # 016542aa5deb6c66380bb137badf73d54f742bde
```

This is the commit of the running image (T0, section 5.6).
`Cargo.toml` says `rust-version = "1.98"`. Debian 13 has rustc 1.85.1,
so the build needs the Rust image.

### Step 2: image and crates through the Mac (section 3.1)

```sh
# Mac
docker pull --platform linux/amd64 rust:1.98.1-slim-trixie
docker save rust@sha256:4cd82946...ab7 rust:1.98.1-slim-trixie | gzip -1 > rust-1.98.1.tar.gz   # 343 MB
cargo vendor --locked --versioned-dirs vendor > vendor-config.toml                         # 881 dirs, 1.3 GB
scp rust-1.98.1.tar.gz vector-store:tq-t1/
tar -cf - vendor | gzip -1 | ssh vector-store 'tar -C ~/tq-t1/qdrant -xzf -'
# C240
mkdir ~/tq-t1/qdrant/.cargo && mv vendor-config.toml ~/tq-t1/qdrant/.cargo/config.toml
sudo docker load -i ~/tq-t1/rust-1.98.1.tar.gz
```

The `rust` tag is a multi-platform index. `rust@sha256:4cd82946…` is
that index on Docker Hub. The amd64 image inside it has the manifest
`sha256:fce83543…` and the config `sha256:3807bfc7…`.

### Step 3: the scratch edit and the build

The patch [`scripts/t1_turbo_simd_320.patch`](scripts/t1_turbo_simd_320.patch)
does two things to the copy in `~/tq-t1/qdrant`:

1. It adds 320 to `DIMS_4BIT`, `DIMS_2BIT` and `DIMS_1BIT`. These lists
   feed the `score_*` groups. The `dotprod_*` groups read the variable
   `TURBO_SIMD_DIMS` instead, so the run sets `TURBO_SIMD_DIMS=320`.
2. It adds the group `bench_score_weighted_cold` (step 4).

```sh
sudo docker run --rm --network none --user 1000:1000 \
  -e HOME=/tmp -e CARGO_HOME=/cargo-home \
  -v ~/tq-t1/qdrant:/src -v ~/tq-t1/cargo-home:/cargo-home -w /src \
  rust:1.98.1-slim-trixie \
  cargo bench -p quantization --bench turbo_simd --offline --locked --no-run -j 32
```

- `--network none`: the container has no network, so the build can use
  only the vendored crates. `--offline --locked` makes cargo fail
  instead of trying a download or a change to `Cargo.lock`.
- `--user 1000:1000`: the files in `target/` belong to `<user>`,
  not to root.
- `cargo bench --no-run` builds with the `bench` profile (optimized,
  `lto = false`, `codegen-units = 256`) and does not run anything. The
  release image uses `lto = "fat"` and `codegen-units = 1`. The kernels
  are small functions with `#[target_feature]`, so the effect of this
  difference on the kernels is probably small. [estimate]
- No `target-cpu` flag: the kernels pick VNNI at run time (F6).

Output: `rustc 1.98.1`, 32 s, binary
`target/release/deps/turbo_simd-a4e6f8bbe42e7330`. It links only to
`libc`, `libm` and `libgcc_s`, and the C240 has the same glibc (2.41)
as the image. So the benchmarks run on the host, outside the
container, as `<user>`.

The first build had only the dims edit. The second build (8 s) added
the weighted group. The other groups are the same code in both builds.

### Step 4: the weighted group (scratch addition)

The plan asks for the weighted symmetric kernels, because the HNSW
neighbour selection calls them (F5b). `turbo_simd.rs` does not have
them. The public functions are `score_{4,2}bit_internal_weighted` (the
dispatcher) and `score_{4,2}bit_internal_weighted_scalar`. On this CPU
the dispatcher runs the AVX2 weighted kernel (section 3.3), which is
what Qdrant runs. The group gives each kernel a random weight vector of
length `dim` in the real range `0 … i16::MAX − 1`
(`turboquant/quantization.rs:76-86`). The weight values do not change
the time.

### Step 5: the main run

Script: [`scripts/t1_run.sh`](scripts/t1_run.sh), started as a
transient systemd unit so that it does not depend on the ssh session:

```sh
sudo systemd-run --unit=tq-t1 --collect sh /home/<user>/tq-t1/t1_run.sh
```

criterion options for every run:
`--bench --warm-up-time 2 --measurement-time 5 --noplot`. (`--bench` is
necessary: without it, a criterion binary runs each benchmark once as a
test.)

| Part | Cores | Pool | Benchmarks |
|---|---|---|---|
| 1a | CPU 2 | 64 MB (cold) | all 49 at dim 320 |
| 1b | CPU 2 | 16 KB (hot, L1) | all except the scan groups (they need ≥ 512 vectors) |
| 1c | CPU 2 | 512 KB (hot, L2) | the scan groups |
| 2 | CPUs 0–23 (socket 0), then 0–47 (both sockets) | 64 MB and 16 KB | 6 kernels: 4-bit and 2-bit `dotprod_cold`, 4-bit `score_cold`, each AVX2 and VNNI. All processes run the same kernel at the same time. `turbostat --Summary` gives the clock. |

CPUs 0–47 are the physical cores. CPUs 48–95 are their hyper-thread
siblings and stayed idle.

### Step 6: the second run

Script: [`scripts/t1_extra.sh`](scripts/t1_extra.sh), as root with
`sudo sh`. It runs the weighted group (cold and hot), measures the
clock of CPU 2 under four kinds of code, and runs `vpdpbusd_asm` on one
core and then on 48 cores. The first attempt failed in its single-core
parts: the script gave turbostat a shell function, and turbostat can
start only a program. The fixed script uses a variable. The 48-core
numbers of both attempts are the same.

## 5. Results

All times are criterion middle values for one call at dim 320, on one
core, unless the row says otherwise. [measured]

### 5.1 Short answer

1. **VNNI ÷ AVX2 for the search kernel (hot, one core):** 1.36× at
   4 bits, 1.54× at 2 bits, 1.76× at 1 bit. Cold (DRAM): 1.50×, 1.26×,
   1.34×. On 48 cores the ratio stays (1.36× hot, 1.45× cold at
   4 bits).
2. **This is far below the instruction ratio.** A 4-bit 320-dim dot
   product with VNNI takes about 62 cycles. The 5 VPDPBUSD in it need
   2.5 cycles at the measured peak. The rest of the kernel (unpack,
   loads, sums, call, scaling) sets the time.
3. **The VNNI kernel lowers the core clock** from 2,792 MHz to
   2,427 MHz (−13 %). In cycles, the VNNI gain at 4 bits is 1.50×; the
   clock drop takes about a third of it away. In Qdrant the lower clock
   also applies to the HNSW walk and to everything else on that core.
   T5 must measure the net effect.
4. **The HNSW build kernels do not use VNNI.** The weighted symmetric
   kernels run AVX2: 84 ns (4 bits) and 110 ns (2 bits) hot.
5. **VPDPBUSD runs at 2.0 per cycle** on this CPU, the same as FMA.
   The 0.79 of T0 came from extra copies that GCC put in the old
   benchmark loop. The true 48-core peak is 12.3 T MAC/s, not 4.81.
6. **One core does not run faster than 2.8 GHz**, also with scalar
   code. The T0 statement "turbo capped at 2.4 GHz" applies to dense
   AVX2 FMA code only.

### 5.2 Search kernel: one query against one stored vector

`query{N}bit_dotprod_cold`. Hot = 16 KB pool (part 1b), cold = 64 MB
pool (part 1a).

| Bits | Kernel | Hot (ns) | Cold (ns) |
|---|---|---|---|
| 4 | scalar | 362.6 | 403.8 |
| 4 | SSE | 50.3 | 130.5 |
| 4 | AVX2 | 35.0 | 125.4 |
| 4 | **VNNI** | **25.7** | **83.4** |
| 4 | `dotprod` (Qdrant's call: VNNI + scaling) | 27.8 | 89.9 |
| 2 | scalar | 354.1 | 386.4 |
| 2 | SSE | 50.4 | 126.2 |
| 2 | AVX2 | 48.8 | 114.6 |
| 2 | **VNNI** | **31.6** | **91.0** |
| 2 | `dotprod` | 32.6 | 102.5 |
| 1 | scalar | 249.6 | 284.5 |
| 1 | SSE | 50.0 | 94.3 |
| 1 | AVX2 | 43.4 | 85.6 |
| 1 | **VNNI** | **24.6** | **64.0** |
| 1 | `dotprod` | 28.6 | 70.2 |
| 1 (wide query, 16-bit) | VNNI | 33.6 | 81.7 |
| 1 (wide query, 16-bit) | AVX2 | 55.1 | 96.8 |

VNNI ÷ AVX2 (time of AVX2 ÷ time of VNNI):

| Bits | Hot | Cold |
|---|---|---|
| 4 | 1.36 | 1.50 |
| 2 | 1.54 | 1.26 |
| 1 | 1.76 | 1.34 |

**Reading.** At 4 bits the cold gain is larger than the hot gain. The
cold time is not "hot time + one DRAM read": the DRAM part is 58 ns for
VNNI and 90 ns for AVX2. A probable cause is the overlap of section
3.2: the shorter VNNI kernel lets the CPU keep more DRAM reads in
flight. This is not proven. [estimate] The 2-bit and 1-bit cold gains
are smaller than the hot gains, as expected when DRAM sets most of the
time.

Run-to-run spread: the hot 4-bit AVX2 kernel gave 35.0 ns in part 1b
and 33.2 ns in the second run (5 %). Differences below about 5 % in
these tables are not results.

### 5.3 The scan groups: per call against batched

`query{N}bit_dotprod_scan`, 512 vectors per iteration, 512 KB pool (in
L2, part 1c). Time per vector = time per iteration ÷ 512.

| Bits | `per_vector` (Qdrant `dotprod`, one call each) | `batch` (Qdrant's choice = VNNI) | `batch_avx2` | `batch` VNNI ÷ AVX2 | `per_vector` ÷ `batch` |
|---|---|---|---|---|---|
| 4 | 21.0 ns | 16.2 ns | 24.8 ns | 1.53 | 1.29 |
| 2 | 25.2 ns | 18.2 ns | 40.0 ns | 2.20 | 1.39 |
| 1 | 18.2 ns | 10.9 ns | 35.0 ns | 3.21 | 1.67 |

**Reading.** The batch kernels show a larger VNNI gain than the single
calls, because the batch amortizes the per-call work over 512 vectors.
MaxSim in Qdrant calls `score()` once per token pair (F3), so it pays
the `per_vector` cost. A batched MaxSim would be 1.3–1.7× faster in the
kernel. This is a number for Q6, not a change that this plan makes.

### 5.4 HNSW build kernels: one stored vector against another

Hot = 16 KB pool, cold = 64 MB pool. Each call reads two vectors.

| Kernel | Hot (ns) | Cold (ns) | Used by Qdrant? |
|---|---|---|---|
| 4-bit **weighted**, `dispatch` (= AVX2 weighted) | **84.4** | **216.1** | yes: TQ+ neighbour selection (F5b) |
| 4-bit weighted, scalar | 540.3 | 623.6 | no |
| 2-bit **weighted**, `dispatch` (= AVX2 weighted) | **110.4** | **197.8** | yes |
| 2-bit weighted, scalar | 566.9 | 622.6 | no |
| 1-bit, `dispatch` (= AVX2) | **32.3** | **117.5** | yes, at 1 and 1.5 bits |
| 1-bit, SSE | 30.2 | 112.6 | no |
| 4-bit unweighted, `dispatch` (= VNNI) | 65.7 | 165.7 | no (TQ+ uses the weighted one) |
| 4-bit unweighted, AVX2 | 68.0 | 182.9 | no |
| 2-bit unweighted, `dispatch` (= VNNI) | 83.5 | 165.3 | no |

**Reading.** The weighted kernel that Qdrant uses at 4 bits is 1.3×
slower than the unweighted VNNI kernel that it does not use. At 1 bit
the SSE kernel is 7 % faster than the AVX2 kernel that the dispatcher
picks. This is near the run-to-run spread.

### 5.5 Clock of one core under each kind of code

`turbostat --cpu 2`, `Bzy_MHz` = the mean clock while the CPU is busy.

| Code on CPU 2 | `Bzy_MHz` |
|---|---|
| Scalar shell loop (no vector code) | 2,794 |
| 4-bit AVX2 search kernel (criterion, hot) | 2,792 |
| Weighted symmetric kernels (AVX2) | 2,799 |
| 4-bit **VNNI** search kernel (criterion, hot) | **2,427** |
| Dense AVX-512 loop (`vpdpbusd_asm`: FMA and VPDPBUSD) | 1,995 |
| T0: dense AVX2 FMA loop, 48 cores | 2,356 |

**Reading.**

- One core runs at most at about 2.8 GHz. The 6252's maximum turbo is
  3.7 GHz [external, Intel ARK]. So a limit stays in place. The C0/C1
  BIOS setting is the probable cause, as T0 said, but the limit is
  2.8 GHz, not 2.4 GHz.
- The VNNI search kernel takes the core down by 13 %. Each criterion
  sample is mostly kernel calls, so the core stays at the AVX-512
  clock. In Qdrant, search code mixes the kernel with graph code. How
  long the core stays at the lower clock in that mix is not known.
  [estimate]
- In cycles: 25.4 ns × 2.427 GHz = 62 cycles (VNNI);
  33.2 ns × 2.792 GHz = 93 cycles (AVX2). The ratio in cycles is 1.50;
  the ratio in time is 1.31 (this run) to 1.36 (part 1b).

### 5.6 All cores at the same time (part 2)

Median time per process. N processes, one per physical core.

| Kernel | Pool | 1 core | 24 cores (socket 0) | 48 cores | `Bzy_MHz` at 48 | Package power at 48 (both sockets) |
|---|---|---|---|---|---|---|
| 4-bit AVX2 search | 16 KB | 35.0 | 34.6 | 34.7 | 2,728 | 263 W |
| 4-bit VNNI search | 16 KB | 25.7 | 25.6 | 25.6 | 2,426 | 278 W |
| 2-bit AVX2 search | 16 KB | 48.8 | 49.8 | 49.9 | 2,446 | 236 W |
| 2-bit VNNI search | 16 KB | 31.6 | 31.4 | 31.4 | 2,430 | 270 W |
| 4-bit AVX2 unweighted score | 16 KB | 68.0 | 68.1 | 68.0 | 2,793 | 277 W |
| 4-bit VNNI unweighted score | 16 KB | 63.9 | 63.9 | 63.9 | 2,430 | 240 W |
| 4-bit AVX2 search | 64 MB | 125.4 | 179.6 | 179.4 | 2,790 | 262 W |
| 4-bit VNNI search | 64 MB | 83.4 | 123.8 | 123.3 | 2,617 | 263 W |
| 2-bit AVX2 search | 64 MB | 114.6 | 183.9 | 185.6 | 2,653 | 248 W |
| 2-bit VNNI search | 64 MB | 91.0 | 128.0 | 127.6 | 2,615 | 260 W |
| 4-bit AVX2 unweighted score | 64 MB | 182.9 | 283.3 | 277.3 | 2,796 | 271 W |
| 4-bit VNNI unweighted score | 64 MB | 165.7 | 264.8 | 258.5 | 2,615 | 262 W |

In each row the slowest process is at most 5 % slower than the median,
except the 4-bit AVX2 hot row (max 40.5–40.6 ns, +17 %, at 24 and 48
cores).

**Reading.**

- **Hot:** the time per call on 48 cores is the same as on one core.
  The all-core clock under these kernels is the same as the one-core
  clock (2.43 GHz with VNNI, up to 2.79 GHz without). So the
  single-core T1 numbers scale to 48 cores for compute-bound work.
- **Cold:** each call takes about 45 % longer with all cores busy, for
  both kernels. 24 cores on one socket give the same time as 48 cores
  on two sockets. So the limit is per socket: each socket's memory
  system, not the link between sockets. This agrees with the T0
  memory finding (each socket has one channel with 48 GB of its
  capacity). [estimate]
- The VNNI ÷ AVX2 ratio on 48 cores: 1.36 hot and 1.45 cold at 4 bits;
  1.59 hot and 1.45 cold at 2 bits.

### 5.7 VPDPBUSD peak (`vpdpbusd_asm`)

| Kernel | 1 core (CPU 2), G instr/s | Clock | Per cycle | 48 cores, G instr/s (sum) | 48 cores, per core per cycle |
|---|---|---|---|---|---|
| FMA, 16 accumulators | 3.99 | 1,995 MHz | 2.00 | 191.7 | 2.00 |
| **VPDPBUSD, 16 accumulators** | **3.99** | 1,995 MHz | **2.00** | **191.7** | **2.00** |
| VPDPBUSD, 8 accumulators | 2.91 | 1,995 MHz | 1.46 | 139.5 | 1.46 |

48-core clock 1,994 MHz, package power 199 W.

**Reading.**

- VPDPBUSD has the same throughput as FMA: 2 per cycle. The 48-core
  peak is 191.7 G × 64 MAC = **12.3 T MAC/s**. The T0 and 2026-10-11
  value of 4.81 T MAC/s was a limit of the old program, not of the CPU.
- With 8 accumulators the rate falls to 1.46 per cycle. 8 independent
  chains are not enough to fill 2 ports when each instruction must wait
  for the last one on its chain. This agrees with a latency of about
  5 cycles. [estimate; the latency was not measured directly]
- The search kernel uses 5 VPDPBUSD per 320-dim call. At 2 per cycle
  that is 2.5 of its 62 cycles. VNNI makes the multiply almost free;
  the remaining cost is in the other instructions.

### 5.8 The A1 option: 8-bit query over binary codes

`query1bit_vs_bq_scalar8bits`, one query against one 320-dim code.

| Path | Hot (ns) | Cold (ns) |
|---|---|---|
| TurboQuant 1-bit, 8-bit query (`Query1bitSimd`, AVX2 here) | 28.1 | 69.5 |
| TurboQuant 1-bit, 16-bit query (`Query1bitWideSimd`) | 34.8 | 88.4 |
| Qdrant binary quantization, 8-bit query (`Scalar8bits`) | **165.9** | **198.4** |

**Reading.** The A1 option (plan Q7) would score the 1-bit `original`
codes with an 8-bit query through Qdrant's `Scalar8bits` path. That
path is a scalar loop: 166 ns per token pair hot, 5.9× the TurboQuant
1-bit kernel. This is input for the Q7 CPU-time question. T4 measures
it inside Qdrant.

## 6. Corrections to the plan

| Plan text | Fact from T1 |
|---|---|
| T1: "Compare it with the `vnni_t` peak of 4.81 T MAC/s." | The peak is 12.3 T MAC/s (2.0 VPDPBUSD per core per cycle). 4.81 was a limit of the old benchmark loop (section 3.4). Also correct the C240 bench record of 2026-10-11 and T0 section 5.1. |
| T0 / memory: "BIOS C0/C1 limit caps turbo at 2.4 GHz". | One core and all cores reach 2.79–2.80 GHz with scalar and light AVX2 code. 2.4 GHz is the clock under dense AVX2 FMA. The VNNI search kernel runs at 2.43 GHz. |
| T1 step 2: "Also run the weighted symmetric kernels." | The benchmark does not contain them. T1 added a scratch group (section 4, step 4). |
| T1 step 1: "Add 320 to `DIMS_4BIT`, `DIMS_2BIT` and `DIMS_1BIT`." | The `dotprod_*` groups do not read these lists. They read `TURBO_SIMD_DIMS`. The lists feed only the `score_*` groups. |
| T5 compares VNNI with AVX2 in a guest with `-avx512vnni`. | Still valid, and now more important: the kernel gain is only 1.3–1.8×, and VNNI code lowers the core clock by 13 %. The net gain in Qdrant can be small or negative. |
| Q6: "Does the per-call overhead in MaxSim (F3) remove the kernel gain?" | Partly measured: per-call scoring is 1.29× (4 bits) to 1.67× (1 bit) slower than batched scoring in the kernel alone (section 5.3). |

## 7. Open items

1. **Firewall refresh for `LAB_EGRESS_HOSTS`.** Without a refresh
   interval, CDN hosts fail after some hours or days. Proposed before;
   still needs the user's approval. T1 did not need it, but T2 and
   later may need PyPI or Docker Hub again.
2. **The cold-gain asymmetry at 4 bits** (section 5.2) is explained only
   by an estimate. A latency-bound variant (each index depends on the
   last score) would test it. Not needed for the plan's decision.
3. **The bench profile differs from the release profile** (`lto`,
   `codegen-units`). The kernel times can differ a little from the
   kernels in the release binary. T3 measures the release binary with
   `perf`.
4. **Keep or remove `~/tq-t1`.** It is 3 GB plus the 1.8 GB image. T5
   and T3 can use the built benchmark again. Keep it until T6; the
   ledger has the remove commands.
