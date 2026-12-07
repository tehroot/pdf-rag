# TD: scaling test, 1 to 96 clients (2026-12-06)

Not in the plan. TC showed that the batch kernel (`optg`) runs in
AVX-512 license 2 at 1.76 GHz, and `stock` runs in license 1 at
2.12 GHz. But all TA–TC loads used at most 16 clients, and Qdrant used
only 5–6 of the 96 hardware threads. Thus no test showed how the two
binaries scale to the full host or to the second socket. The user asked
on 2026-12-06: "run a scaling test". Host: C240 `vector-store`,
`10.40.0.167`. Claude ran all commands.

State: **done** (13:29:39–17:23:50, rc=0, baseline check PASS).

## 1. Questions

1. How do q/s and latency change from 1 to 96 clients, `stock` against
   `optg`, for the rerank (K3) and the service query (K2)?
2. Does the clock of `optg` fall more than the clock of `stock` when
   more cores are active (the license-2 turbo limit falls with the
   number of active cores)?
3. How much does the second socket add (all Qdrant threads on node 0
   against all CPUs)?
4. Does the gain of `optg` stay, grow or go away at full load?

## 2. The test

Scripts: [`scripts/td_run.sh`](scripts/td_run.sh) (the run),
[`scripts/td_scale.py`](scripts/td_scale.py) (the load). Binaries from
TA/TB (`~/tq-build/bin`): `stock` `ed0aa7756bcb3b9f`, `optg`
`68fa275d450e7457`, `official` `984f46488bca713d`.

**The load (`td_scale.py`).** Each client is a closed loop: send a
query, wait for the answer, send the next query. Each client has its
own keep-alive HTTP connection. The clients run as threads, at most 4 in
one process (the Python GIL), so 96 clients = 24 processes. The clients
rotate through the 50 test queries; each client starts at a different
query. 10 s warm (not counted), then a 30 s measure window. A request
counts if it ends in the window. The query bodies are the same as in
`t4_bench.py`.

This load is different from the `t4_bench.py` load. `t4_bench.py` sends
batches of 50 queries, so the clients go idle at the end of each batch,
and it opens a new connection for each request. Thus the TD numbers at 1,
8 and 16 clients are not directly equal to the TA–TC numbers.

**The steps.**

1. The official binary; `original` → TurboQuant `bits2`,
   `always_ram: true` (rebuild, about 78 min).
2. For `stock`, `optg`, `stock`, `optg` (labels `TD-*`):
   1. The binary into the container; the full `t4_bench.py LABEL nors`
      (the TB/TC measurement; it also warms the caches).
   2. K3, then K2, at 1, 2, 4, 8, 16, 24, 32, 48, 64 and 96 clients. In
      each step, 13 s after the start (inside the measure window), 20 s
      of `perf stat -p <qdrant pid>` and the host CPU busy share from
      `/proc/stat`.
   3. One socket: all Qdrant threads pinned to node 0 (CPUs 0–23,
      48–71) with `taskset -a` (runtime only; the next restart clears
      it). K3 and K2 at 24 and 48 clients (labels `TD-*-s1`). Then all
      threads back to CPUs 0–95.
3. The official binary; `original` → binary (rebuild); baseline check.

**perf events.** `cycles`, `ref-cycles`, `instructions`, `task-clock`,
`core_power.lvl1_turbo_license`, `core_power.lvl2_turbo_license`.
License 0 = `cycles` − L1 − L2. TC had 8 events and multiplexing; the
NMI watchdog is on (`nmi_watchdog` 1) and takes one counter. With 6
events, the smoke test showed no multiplexing.

**The one-socket limit.** The Qdrant memory stays on both nodes (the
pinning moves only the threads). Thus in the one-socket steps, a part of
the memory reads go to the other socket. The `numastat` lines in the log
show the memory placement.

## 3. Effect on the host

| Kind | What |
|---|---|
| **Changed** | `qdrant-tq`: its binary (in turn; the official one at the end) and, for some minutes, the CPU affinity of its threads. `tq50k`: two rebuilds (bits2, then binary). |
| **Only read** | CPU settings. Production Qdrant gets no request. `tank` gets no I/O. |
| **Load** | At 64–96 clients, all 96 CPUs of the host are busy. Production Qdrant (`pdf-rag-qdrant`) gets no request, but a production query in this time is slower. |

## 4. Results

### 4.0 Smoke test (13:26–13:29, before the run)

On the state at the start (official binary, `original` binary
quantization), to check the scripts. Label `SMOKE` in
`td_results.jsonl`.

| Check | Result |
|---|---|
| K3, 8 clients, 10 s | 139.7 q/s, p50 57 ms, 0 errors, client 0.07 CPUs |
| K2, 96 clients, 10 s, first run | 0 requests in the window: the caches were cold after the TC rebuild, and the first requests took more than 13 s. In TD, `t4_bench.py` warms the caches first. |
| K2, 8 clients, 20 s, then 96 clients, 15 s | 34.85 q/s, then 243.33 q/s (p50 389 ms), 0 errors, client 0.18 CPUs |
| K3, 48 clients, 15 s, with `perf` (8 s) | 747.7 q/s, p50 62 ms. Qdrant 47.8 CPUs, **2.54 GHz**, IPC 2.58, license 1 only 1.2 % of cycles, license 2 0. No multiplexing. |

The last row gives a license-0 reference (an open item of TC): with
binary quantization and 48 busy threads, the clock is 2.54 GHz.

Settings at the start (13:29:39): governor `powersave`, `no_turbo` 0,
EPP `balance_performance`, `nmi_watchdog` 1. The load average was 33 from
the smoke test.

### 4.1 Rebuild to bits2

PATCH at 13:29:57 with the official binary. Green at 14:52:14 (4,936 s;
TC: 4,681 s). Indexed segments show `{"turbo": {"always_ram": true,
"bits": "bits2"}}` (PASS). `zfs` used 84.9 GB.

### 4.2 stock (14:52–15:12)

`t4_bench.py TD-stock nors` (the TB/TC measurement): K3 1/8/16 clients
8.91 / 57.18 / 91.29 q/s; K2 1/8/16 clients 3.12 / 21.43 / 33.86 q/s.
The same as TB/TC in the range of the noise.

The scaling steps (L0 = 1 − L1 − L2; CPU ms/query = Qdrant CPUs ÷ q/s;
GHz = `cycles` ÷ `ref-cycles` × 2.1):

| Run | Kind | Clients | q/s | p50 ms | p99 ms | Qdrant CPUs | GHz | L0 | L1 | L2 | IPC | CPU ms/query | host busy |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| TD-stock | K3 | 1 | 8.9 | 110 | 136 | 1.0 | 2.11 | 1 % | 99 % | 0.0 % | 2.69 | 114 | 1 % |
| TD-stock | K3 | 2 | 17.9 | 109 | 135 | 2.0 | 2.12 | 1 % | 99 % | 0.0 % | 2.69 | 112 | 2 % |
| TD-stock | K3 | 4 | 35.9 | 109 | 135 | 4.0 | 2.12 | 1 % | 99 % | 0.0 % | 2.70 | 112 | 4 % |
| TD-stock | K3 | 8 | 72.1 | 108 | 136 | 8.0 | 2.13 | 1 % | 99 % | 0.0 % | 2.69 | 111 | 8 % |
| TD-stock | K3 | 16 | 153.3 | 103 | 129 | 16.0 | 2.27 | 1 % | 99 % | 0.0 % | 2.69 | 104 | 17 % |
| TD-stock | K3 | 24 | 225.7 | 105 | 133 | 24.0 | 2.24 | 1 % | 99 % | 0.0 % | 2.68 | 106 | 25 % |
| TD-stock | K3 | 32 | 309.9 | 101 | 130 | 31.9 | 2.32 | 1 % | 99 % | 0.0 % | 2.66 | 103 | 34 % |
| TD-stock | K3 | 48 | 419.5 | 108 | 188 | 47.9 | 2.34 | 1 % | 99 % | 0.2 % | 2.39 | 114 | 50 % |
| TD-stock | K3 | 64 | 453.5 | 143 | 196 | 63.9 | 2.35 | 1 % | 99 % | 0.6 % | 1.93 | 141 | 67 % |
| TD-stock | K3 | 96 | 528.4 | 178 | 234 | 93.2 | 2.29 | 0 % | 99 % | 0.8 % | 1.58 | 176 | 98 % |
| TD-stock | K2 | 1 | 3.6 | 269 | 331 | 1.0 | 2.55 | 63 % | 37 % | 0.0 % | 2.66 | 278 | 1 % |
| TD-stock | K2 | 2 | 7.2 | 272 | 339 | 2.0 | 2.54 | 63 % | 37 % | 0.0 % | 2.68 | 278 | 2 % |
| TD-stock | K2 | 4 | 14.2 | 279 | 341 | 4.0 | 2.51 | 63 % | 37 % | 0.0 % | 2.68 | 283 | 4 % |
| TD-stock | K2 | 8 | 28.2 | 279 | 342 | 8.0 | 2.50 | 63 % | 37 % | 0.0 % | 2.68 | 284 | 8 % |
| TD-stock | K2 | 16 | 56.3 | 280 | 343 | 16.0 | 2.50 | 63 % | 37 % | 0.0 % | 2.68 | 284 | 17 % |
| TD-stock | K2 | 24 | 84.5 | 279 | 339 | 24.0 | 2.50 | 63 % | 37 % | 0.0 % | 2.67 | 284 | 25 % |
| TD-stock | K2 | 32 | 113.3 | 278 | 340 | 32.0 | 2.53 | 63 % | 37 % | 0.0 % | 2.65 | 282 | 34 % |
| TD-stock | K2 | 48 | 155.3 | 300 | 458 | 48.0 | 2.54 | 58 % | 41 % | 0.3 % | 2.42 | 309 | 50 % |
| TD-stock | K2 | 64 | 164.0 | 390 | 535 | 64.0 | 2.50 | 47 % | 51 % | 1.3 % | 1.94 | 390 | 67 % |
| TD-stock | K2 | 96 | 187.9 | 504 | 637 | – | – | – | – | – | – | – | 97 % |
| TD-stock-s1 | K3 | 24 | 209.8 | 108 | 186 | 24.0 | 2.34 | 0 % | 99 % | 0.3 % | 2.39 | 114 | 25 % |
| TD-stock-s1 | K3 | 48 | 266.7 | 176 | 232 | 46.1 | 2.31 | 0 % | 99 % | 0.8 % | 1.60 | 173 | 48 % |
| TD-stock-s1 | K2 | 24 | 68.2 | 348 | 493 | 24.0 | 2.48 | 53 % | 46 % | 0.9 % | 2.18 | 352 | 25 % |
| TD-stock-s1 | K2 | 48 | 93.0 | 510 | 652 | 45.6 | 2.41 | 42 % | 56 % | 1.8 % | 1.60 | 491 | 48 % |

- **K2 96 clients has no perf values.** `perf stat -p` attaches to each
  Qdrant thread. A thread ended during the attach, and `perf` stopped
  with "No such process" for `ref-cycles`. The q/s and the host busy
  share are valid. The same can occur in the other runs.
- **No multiplexing** in any step (no percentages in the `perf` output).
- Errors: 0 in all steps. Client CPU: at most 0.26 CPUs (K3, 96
  clients).

**Notes on stock.**

1. **Linear to 32 clients.** One client uses one Qdrant CPU. Up to 32
   clients, q/s grows with the clients and the latency stays the same
   (K3 p50 101–110 ms, K2 p50 269–280 ms).
2. **Above 48 clients, the hyper-threads share the cores.** The host has
   48 cores and 96 threads. From 48 to 96 clients, IPC falls (K3 2.39 →
   1.58) and the latency grows. K3 q/s grows +26 % (419.5 → 528.4), K2
   +21 % (155.3 → 187.9).
3. **The clock rises with the load** in license 1: K3 2.11 GHz at 1–8
   clients, 2.27–2.35 GHz at 16–64 clients. A turbo limit falls (not
   rises) with more active cores. Thus at 1–8 clients, license 1 does
   not hold the clock at 2.11 GHz. Something else does; probably the
   power management (governor `powersave`, EPP `balance_performance`),
   but this is not verified. **This corrects TC §4.4 item 2.**
4. **K2 runs at 2.50–2.55 GHz** with 63 % of its cycles in license 0 (the
   prefetch) and 37 % in license 1 (the rerank).
5. **The second socket doubles the throughput.** One full socket (node 0,
   48 clients on 48 threads) against the full host (96 clients on 96
   threads): K3 266.7 → 528.4 q/s (1.98×), K2 93.0 → 187.9 q/s (2.02×).
   At the same number of clients (48), two sockets give 1.57× (K3) and
   1.67× (K2), because one socket must use the hyper-threads. The
   `numastat` after the steps: Qdrant private memory 7.2 GB on node 0,
   1.2 GB on node 1.

### 4.3 optg (15:12–15:32)

`t4_bench.py TD-optg nors`: K3 1/8/16 clients 11.27 / 58.87 / 86.48 q/s;
K2 1/8/16 clients 3.37 / 23.79 / 36.58 q/s. The same as TB/TC.

| Run | Kind | Clients | q/s | p50 ms | p99 ms | Qdrant CPUs | GHz | L0 | L1 | L2 | IPC | CPU ms/query | host busy |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| TD-optg | K3 | 1 | 11.8 | 83 | 104 | 1.0 | 1.77 | 2 % | 0 % | 97.7 % | 2.15 | 85 | 1 % |
| TD-optg | K3 | 2 | 23.5 | 82 | 103 | 2.0 | 1.76 | 2 % | 0 % | 98.0 % | 2.15 | 85 | 2 % |
| TD-optg | K3 | 4 | 47.1 | 83 | 103 | 4.0 | 1.75 | 2 % | 0 % | 98.1 % | 2.16 | 85 | 4 % |
| TD-optg | K3 | 8 | 95.5 | 82 | 103 | 8.0 | 1.79 | 2 % | 0 % | 98.1 % | 2.15 | 84 | 8 % |
| TD-optg | K3 | 16 | 199.9 | 80 | 100 | 16.0 | 1.88 | 2 % | 0 % | 98.1 % | 2.14 | 80 | 17 % |
| TD-optg | K3 | 24 | 305.9 | 77 | 98 | 23.9 | 1.92 | 2 % | 0 % | 98.2 % | 2.14 | 78 | 25 % |
| TD-optg | K3 | 32 | 403.7 | 78 | 108 | 31.9 | 1.93 | 1 % | 0 % | 98.3 % | 2.11 | 79 | 34 % |
| TD-optg | K3 | 48 | 562.7 | 81 | 138 | 47.9 | 1.97 | 1 % | 0 % | 98.9 % | 1.93 | 85 | 50 % |
| TD-optg | K3 | 64 | 620.2 | 104 | 143 | 63.9 | 1.97 | 1 % | 0 % | 99.0 % | 1.59 | 103 | 67 % |
| TD-optg | K3 | 96 | 757.8 | 124 | 160 | 93.1 | 2.00 | 0 % | 0 % | 99.9 % | 1.31 | 123 | 98 % |
| TD-optg | K2 | 1 | 3.9 | 252 | 312 | 1.0 | 2.45 | 72 % | 4 % | 24.1 % | 2.51 | 259 | 1 % |
| TD-optg | K2 | 2 | 7.9 | 248 | 301 | 2.0 | 2.45 | 72 % | 4 % | 24.5 % | 2.52 | 255 | 2 % |
| TD-optg | K2 | 4 | 15.5 | 254 | 312 | 4.0 | 2.40 | 72 % | 4 % | 23.7 % | 2.56 | 258 | 4 % |
| TD-optg | K2 | 8 | 31.1 | 253 | 310 | 8.0 | 2.40 | 72 % | 4 % | 23.8 % | 2.56 | 257 | 8 % |
| TD-optg | K2 | 16 | 61.8 | 255 | 311 | 16.0 | 2.39 | 72 % | 4 % | 23.8 % | 2.55 | 259 | 17 % |
| TD-optg | K2 | 24 | 93.4 | 252 | 310 | 24.0 | 2.42 | 72 % | 4 % | 23.8 % | 2.54 | 257 | 25 % |
| TD-optg | K2 | 32 | 122.3 | 258 | 317 | 32.0 | 2.40 | 72 % | 4 % | 24.0 % | 2.52 | 262 | 34 % |
| TD-optg | K2 | 48 | 174.5 | 265 | 442 | 48.0 | 2.46 | 68 % | 4 % | 27.3 % | 2.33 | 275 | 50 % |
| TD-optg | K2 | 64 | 180.5 | 353 | 494 | 64.0 | 2.40 | 61 % | 5 % | 33.7 % | 1.85 | 355 | 67 % |
| TD-optg | K2 | 96 | 209.2 | 454 | 602 | 92.9 | 2.38 | 56 % | 5 % | 38.9 % | 1.49 | 444 | 97 % |
| TD-optg-s1 | K3 | 24 | 279.2 | 82 | 137 | 23.9 | 1.96 | 1 % | 0 % | 99.1 % | 1.90 | 86 | 25 % |
| TD-optg-s1 | K3 | 48 | 379.9 | 124 | 170 | 46.2 | 2.00 | 0 % | 0 % | 99.9 % | 1.32 | 122 | 48 % |
| TD-optg-s1 | K2 | 24 | 74.8 | 318 | 451 | 24.0 | 2.37 | 65 % | 4 % | 31.2 % | 2.07 | 321 | 25 % |
| TD-optg-s1 | K2 | 48 | 104.9 | 452 | 606 | 45.2 | 2.38 | 56 % | 5 % | 38.9 % | 1.54 | 431 | 47 % |

`perf` worked in all steps (also K2 at 96 clients). Errors: 0.

**optg against stock (first runs):**

| Clients | K3 stock | K3 optg | K3 gain | K2 stock | K2 optg | K2 gain |
|---|---|---|---|---|---|---|
| 1 | 8.9 | 11.8 | +33 % | 3.6 | 3.9 | +7 % |
| 8 | 72.1 | 95.5 | +32 % | 28.2 | 31.1 | +10 % |
| 16 | 153.3 | 199.9 | +30 % | 56.3 | 61.8 | +10 % |
| 32 | 309.9 | 403.7 | +30 % | 113.3 | 122.3 | +8 % |
| 48 | 419.5 | 562.7 | +34 % | 155.3 | 174.5 | +12 % |
| 64 | 453.5 | 620.2 | +37 % | 164.0 | 180.5 | +10 % |
| 96 | 528.4 | 757.8 | **+43 %** | 187.9 | 209.2 | **+11 %** |
| one socket, 48 | 266.7 | 379.9 | +42 % | 93.0 | 104.9 | +13 % |

**Notes on optg.**

1. **The gain does not fall with more clients.** K3 +30 to +43 %, K2 +7
   to +13 %, at all loads. At full load (96 clients) the gain is the
   largest. With hyper-threads (48 → 96 clients), optg gains +35 % (K3)
   and stock +26 %.
2. **The TA–TC result "the gain falls with more clients" was an
   artifact of the `t4_bench.py` load.** In this run, `t4_bench.py`
   gives optg +3 % at 8 clients (58.87 against 57.18), but the
   closed-loop load gives +32 %. `t4_bench.py` sends batches of 50
   queries (the clients go idle at the end of each batch), opens a new
   connection for each request, and measures only 150 queries (about
   2.5 s) at 8 clients. **This corrects TB §6.5 and TC §4.4 item 5.**
3. **The clock also rises with the load in license 2:** 1.75–1.79 GHz at
   1–8 clients, 1.88–2.00 GHz at 16–96 clients. optg ÷ stock clock =
   0.83–0.87 at all loads.
4. **K2 with optg** runs 24–39 % of its cycles in license 2 (the rerank)
   and 2.38–2.46 GHz.
5. **The second socket doubles the throughput** also for optg: one
   socket at 48 clients against the full host at 96 clients, K3 379.9 →
   757.8 q/s (1.99×), K2 104.9 → 209.2 q/s (1.99×). Thus optg and stock
   scale the same across the sockets.
6. **NUMA placement.** After the optg restart, the Qdrant private memory
   was 2.4 GB on node 0 and 6.0 GB on node 1 (stock: 7.2 / 1.2 GB). Thus
   in the optg one-socket steps, most of the private memory was on the
   other socket, and the result is still 1.99×. The effect of the remote
   memory is small for this load.

### 4.4 Repeats (15:31–16:08)

`t4_bench.py`: stock-r K3 1/8/16 clients 8.82 / 58.36 / 74.50 q/s, K2
3.12 / 21.52 / 35.50; optg-r K3 11.23 / 60.77 / 83.01, K2 3.41 / 22.04 /
36.52.

| Run | Kind | Clients | q/s | p50 ms | p99 ms | Qdrant CPUs | GHz | L0 | L1 | L2 | IPC | CPU ms/query | host busy |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| TD-stock-r | K3 | 1 | 9.0 | 110 | 136 | 1.0 | 2.13 | 2 % | 98 % | 0.0 % | 2.68 | 112 | 1 % |
| TD-stock-r | K3 | 2 | 17.9 | 109 | 149 | 2.0 | 2.15 | 1 % | 99 % | 0.0 % | 2.65 | 112 | 2 % |
| TD-stock-r | K3 | 4 | 35.6 | 109 | 143 | 4.0 | 2.12 | 1 % | 99 % | 0.0 % | 2.67 | 112 | 4 % |
| TD-stock-r | K3 | 8 | 71.7 | 109 | 135 | 8.0 | 2.12 | 1 % | 99 % | 0.0 % | 2.70 | 111 | 8 % |
| TD-stock-r | K3 | 16 | 153.3 | 103 | 131 | 16.0 | 2.28 | 1 % | 99 % | 0.0 % | 2.68 | 104 | 17 % |
| TD-stock-r | K3 | 24 | 231.7 | 102 | 129 | 23.9 | 2.30 | 1 % | 99 % | 0.0 % | 2.68 | 103 | 25 % |
| TD-stock-r | K3 | 32 | 302.8 | 104 | 142 | 31.9 | 2.28 | 1 % | 99 % | 0.0 % | 2.65 | 105 | 34 % |
| TD-stock-r | K3 | 48 | 416.8 | 108 | 190 | 47.9 | 2.34 | 1 % | 99 % | 0.3 % | 2.37 | 115 | 50 % |
| TD-stock-r | K3 | 64 | 455.4 | 142 | 196 | 63.9 | 2.35 | 1 % | 99 % | 0.6 % | 1.93 | 140 | 67 % |
| TD-stock-r | K3 | 96 | 528.3 | 179 | 234 | 93.4 | 2.29 | 0 % | 99 % | 0.8 % | 1.58 | 177 | 98 % |
| TD-stock-r | K2 | 1 | 3.7 | 266 | 324 | 1.0 | 2.56 | 63 % | 37 % | 0.0 % | 2.70 | 275 | 1 % |
| TD-stock-r | K2 | 2 | 7.3 | 265 | 325 | 2.0 | 2.56 | 63 % | 37 % | 0.0 % | 2.70 | 274 | 2 % |
| TD-stock-r | K2 | 4 | 14.4 | 271 | 340 | 4.0 | 2.54 | 63 % | 37 % | 0.0 % | 2.68 | 278 | 4 % |
| TD-stock-r | K2 | 8 | 28.4 | 278 | 340 | 8.0 | 2.51 | 63 % | 37 % | 0.0 % | 2.69 | 282 | 8 % |
| TD-stock-r | K2 | 16 | 55.0 | 287 | 350 | 16.0 | 2.44 | 63 % | 37 % | 0.0 % | 2.67 | 291 | 17 % |
| TD-stock-r | K2 | 24 | 84.5 | 279 | 343 | 24.0 | 2.50 | 63 % | 37 % | 0.0 % | 2.67 | 284 | 25 % |
| TD-stock-r | K2 | 32 | 110.9 | 284 | 348 | 32.0 | 2.48 | 63 % | 37 % | 0.0 % | 2.64 | 289 | 34 % |
| TD-stock-r | K2 | 48 | 148.5 | 315 | 478 | 48.0 | 2.52 | 56 % | 43 % | 0.5 % | 2.33 | 323 | 50 % |
| TD-stock-r | K2 | 64 | 168.7 | 377 | 543 | 64.0 | 2.52 | 49 % | 50 % | 1.1 % | 1.98 | 379 | 67 % |
| TD-stock-r | K2 | 96 | 187.3 | 505 | 637 | – | – | – | – | – | – | – | 98 % |
| TD-stock-r-s1 | K3 | 24 | 209.2 | 108 | 187 | 24.0 | 2.34 | 0 % | 99 % | 0.2 % | 2.38 | 115 | 25 % |
| TD-stock-r-s1 | K3 | 48 | 265.8 | 178 | 236 | 45.7 | 2.30 | 0 % | 99 % | 0.8 % | 1.61 | 172 | 48 % |
| TD-stock-r-s1 | K2 | 24 | 68.9 | 343 | 482 | 24.0 | 2.48 | 52 % | 47 % | 0.9 % | 2.19 | 348 | 25 % |
| TD-stock-r-s1 | K2 | 48 | 94.4 | 502 | 644 | 44.9 | 2.47 | 42 % | 57 % | 1.9 % | 1.61 | 476 | 47 % |
| TD-optg-r | K3 | 1 | 11.7 | 83 | 103 | 1.0 | 1.75 | 2 % | 0 % | 97.6 % | 2.15 | 86 | 1 % |
| TD-optg-r | K3 | 2 | 23.8 | 82 | 103 | 2.0 | 1.77 | 2 % | 0 % | 98.0 % | 2.16 | 84 | 2 % |
| TD-optg-r | K3 | 4 | 47.1 | 83 | 104 | 4.0 | 1.77 | 2 % | 0 % | 98.2 % | 2.14 | 85 | 4 % |
| TD-optg-r | K3 | 8 | 96.3 | 81 | 104 | 8.0 | 1.81 | 2 % | 0 % | 98.1 % | 2.15 | 83 | 8 % |
| TD-optg-r | K3 | 16 | 204.2 | 77 | 97 | 16.0 | 1.92 | 2 % | 0 % | 98.2 % | 2.15 | 78 | 17 % |
| TD-optg-r | K3 | 24 | 301.6 | 79 | 101 | 23.9 | 1.90 | 2 % | 0 % | 98.2 % | 2.14 | 79 | 25 % |
| TD-optg-r | K3 | 32 | 409.8 | 76 | 105 | 31.9 | 1.95 | 2 % | 0 % | 98.2 % | 2.12 | 78 | 34 % |
| TD-optg-r | K3 | 48 | 546.0 | 83 | 139 | 47.9 | 1.96 | 1 % | 0 % | 98.9 % | 1.88 | 88 | 50 % |
| TD-optg-r | K3 | 64 | 619.1 | 104 | 142 | 63.9 | 1.97 | 1 % | 0 % | 99.0 % | 1.58 | 103 | 67 % |
| TD-optg-r | K3 | 96 | 758.6 | 124 | 160 | 93.1 | 2.00 | 0 % | 0 % | 99.9 % | 1.31 | 123 | 98 % |
| TD-optg-r | K2 | 1 | 4.0 | 248 | 298 | 1.0 | 2.45 | 72 % | 4 % | 23.6 % | 2.55 | 254 | 1 % |
| TD-optg-r | K2 | 2 | 8.0 | 247 | 296 | 2.0 | 2.46 | 72 % | 4 % | 23.8 % | 2.56 | 251 | 2 % |
| TD-optg-r | K2 | 4 | 15.6 | 253 | 308 | 4.0 | 2.42 | 72 % | 4 % | 23.8 % | 2.56 | 257 | 4 % |
| TD-optg-r | K2 | 8 | 31.1 | 253 | 309 | 8.0 | 2.39 | 72 % | 4 % | 23.8 % | 2.56 | 257 | 8 % |
| TD-optg-r | K2 | 16 | 62.4 | 252 | 309 | 16.0 | 2.41 | 72 % | 4 % | 23.8 % | 2.55 | 256 | 17 % |
| TD-optg-r | K2 | 24 | 90.6 | 261 | 316 | 24.0 | 2.33 | 72 % | 4 % | 23.9 % | 2.55 | 265 | 25 % |
| TD-optg-r | K2 | 32 | 125.4 | 251 | 308 | 32.0 | 2.43 | 72 % | 4 % | 24.0 % | 2.54 | 255 | 34 % |
| TD-optg-r | K2 | 48 | 175.5 | 263 | 437 | 48.0 | 2.46 | 69 % | 4 % | 27.3 % | 2.34 | 273 | 50 % |
| TD-optg-r | K2 | 64 | 182.4 | 350 | 497 | 64.0 | 2.40 | 61 % | 5 % | 34.3 % | 1.88 | 351 | 67 % |
| TD-optg-r | K2 | 96 | 210.3 | 453 | 592 | 92.9 | 2.37 | 56 % | 5 % | 39.1 % | 1.51 | 442 | 97 % |
| TD-optg-r-s1 | K3 | 24 | 279.4 | 82 | 136 | 23.9 | 1.96 | 1 % | 0 % | 99.0 % | 1.91 | 86 | 25 % |
| TD-optg-r-s1 | K3 | 48 | 380.5 | 124 | 172 | 46.1 | 2.00 | 0 % | 0 % | 99.9 % | 1.33 | 121 | 48 % |
| TD-optg-r-s1 | K2 | 24 | 75.7 | 314 | 437 | 24.0 | 2.37 | 64 % | 4 % | 32.3 % | 2.11 | 317 | 25 % |
| TD-optg-r-s1 | K2 | 48 | 105.6 | 452 | 606 | 44.6 | 2.39 | 56 % | 5 % | 38.9 % | 1.56 | 422 | 47 % |

- K2 at 96 clients for stock-r has no `perf` values again ("No such
  process"). optg and optg-r had none of these failures.
- Errors: 0 in all steps.
- `numastat` after the steps: stock-r 7.6 / 0.8 GB, optg-r 7.7 / 0.8 GB
  (node 0 / node 1). optg-r (memory on node 0) and optg (memory mostly on
  node 1) give the same one-socket result (380.5 and 379.9 q/s). This
  confirms §4.3 note 6.

**The repeats agree.** All q/s values of a repeat are within 4 % of the
first run (the largest difference: stock K2 48 clients, 155.3 and
148.5 q/s). The clock values agree within 0.05 GHz.

### 4.5 Summary (means of the two runs)

| Clients | K3 stock | K3 optg | K3 gain | K2 stock | K2 optg | K2 gain |
|---|---|---|---|---|---|---|
| 1 | 8.9 | 11.8 | +31 % | 3.7 | 4.0 | +8 % |
| 8 | 71.9 | 95.9 | +33 % | 28.3 | 31.1 | +10 % |
| 16 | 153.3 | 202.1 | +32 % | 55.6 | 62.1 | +12 % |
| 32 | 306.4 | 406.8 | +33 % | 112.1 | 123.8 | +10 % |
| 48 | 418.1 | 554.4 | +33 % | 151.9 | 175.0 | +15 % |
| 64 | 454.4 | 619.7 | +36 % | 166.3 | 181.4 | +9 % |
| 96 | 528.3 | 758.2 | **+44 %** | 187.6 | 209.8 | **+12 %** |
| one socket, 48 | 266.2 | 380.2 | +43 % | 93.7 | 105.2 | +12 % |

Answers to §1:

1. **Scaling.** Both binaries scale linearly to 32 clients (one client =
   one Qdrant CPU; the latency stays the same). From 48 to 96 clients,
   the hyper-threads share the cores: stock K3 +26 %, optg K3 +37 %; K2
   +21 to +23 % for both binaries. The host maximum (96 clients): K3 528
   (stock) and 758 q/s (optg); K2 188 and 210 q/s.
2. **The clock.** It rises with the load for both binaries: stock
   2.11 → 2.29–2.35 GHz, optg 1.76 → 1.96–2.00 GHz (K3). optg runs at
   0.83–0.87 of the stock clock at all loads. The license-2 cost does
   not grow at full load.
3. **The second socket.** It doubles the throughput (1.98–2.02×, one
   full socket at 48 clients against the full host at 96 clients) for
   both binaries. The memory placement (node 0 or node 1) has almost no
   effect on this load.
4. **The gain of optg** stays at all loads and is the largest at full
   load: K3 +31 to +44 %, K2 +8 to +15 %. The TA–TC result that the
   gain falls with more clients was an artifact of the `t4_bench.py`
   load (§4.3 note 2).

**For a decision on a 256-bit kernel:** a 256-bit kernel can only win if
the license-2 clock costs more than the 512-bit width gives. At all
loads, optg uses 23–30 % less CPU per query than stock (K3: 78–123
against 103–177 ms) at 0.83–0.87 of its clock. No measured value shows a
loss from license 2 that grows with the load. A 256-bit build is not
recommended on this evidence; it is not measured.

**Limits.**

- `tq50k` has 2 segments and 50,087 pages. Production has 18 segments
  and 934,834 pages; the K2 prefetch on 18 segments has a different
  cost. Not measured.
- The clients run on the same host as Qdrant. They use at most 0.26
  CPUs, so this effect is small.
- The low clock at 1–8 clients (both binaries) is not explained. The
  probable cause is the power management (`powersave`, EPP
  `balance_performance`). A test with EPP `performance` would show it;
  that is a host setting change and needs the user's approval.

### 4.6 Rebuild back to binary

PATCH at 16:09:09 with the official binary (`984f46488bca713d`). Green
at 17:23:40 (4,471 s). Indexed segments show `{"binary": {"always_ram":
true}}` (PASS). `zfs` used 82.5 GB. Baseline check at 17:23:50: PASS.

End state, checked after the end: `qdrant-tq` runs the official binary
(`984f46488bca713d`); `tq50k` green, 2 segments, 50,087 points,
`original` binary `always_ram`; unit `tq-td` inactive.

### 4.7 Logs

| File | Content |
|---|---|
| [`logs/td-2026-12-06.log`](logs/td-2026-12-06.log) | the full script log (perf output, host busy, numastat) |
| [`logs/td_results-2026-12-06.jsonl`](logs/td_results-2026-12-06.jsonl) | `td_scale.py` records (also the `SMOKE` records of §4.0) |
| [`logs/td_t4results-2026-12-06.jsonl`](logs/td_t4results-2026-12-06.jsonl) | `t4_bench.py` results, labels `TD-*` |
| [`logs/td_raw-2026-12-06.jsonl.gz`](logs/td_raw-2026-12-06.jsonl.gz) | `t4_bench.py` per-query results, labels `TD-*` |
| [`logs/td_patch-2026-12-06.jsonl`](logs/td_patch-2026-12-06.jsonl) | the two PATCH records (`TD-bits2`, `TD-back`) |

## 5. Open items

- **The low clock at 1–8 clients.** The user approved a test with EPP
  `performance` (2026-12-06, "Ok, lets change the host energy
  setting"): TE, bits2 again, EPP back to `balance_performance` at the
  end.
- **`perf -p` fails when a thread ends during the attach** (2 of 4 K2
  96-client steps). Retry the attach in later scripts.
- **18 segments.** The scaling on the production layout is not
  measured.
