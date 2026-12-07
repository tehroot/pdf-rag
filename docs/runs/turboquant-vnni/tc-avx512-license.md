# TC: AVX-512 license counters under the MaxSim load (2026-12-05)

Not in the plan. In TA and TB, the CPU clock under the 8-client K3 load
on bits2 fell from 2.11 GHz (`stock`) to 1.75–1.76 GHz (`opta`, `optg`).
The probable cause is the AVX-512 frequency license of Cascade Lake, but
no counter showed it. The user asked on 2026-12-05: "Do option 1 after
part 3 finishes" (the license counters under the Qdrant load). Host: C240
`vector-store`, `10.40.0.167`. Claude ran all commands.

State: **done** (03:13:11–06:02:27, rc=0, baseline check PASS).

## 1. Background

A Cascade Lake core runs at one of three frequency levels ("licenses"):

| License | Instructions that ask for it | Clock |
|---|---|---|
| 0 | scalar, SSE, light AVX2 | highest |
| 1 | heavy AVX2 (FP, multiply), light AVX-512 (loads, logic, add) | lower |
| 2 | heavy AVX-512 (512-bit FP, multiply, FMA; `VPDPBUSD` is a 512-bit multiply-add) | lowest |

The core does not change the license for one instruction. It measures the
density of the heavy instructions over a short time and asks for a
higher license when the density is above a threshold. Thus a kernel with
the same instructions can run at a different license when these
instructions are dense (the batch kernel: long runs of `VPDPBUSD` over
64 rows) or sparse (the per-pair kernel: 16 `VPDPBUSD` per pair between
dispatch, reduction and postprocess).

Hypothesis: `stock` runs in license 0 or 1 most of the time; `optg` runs
in license 2 a large part of the time.

Also open: the `stock` clock (2.11 GHz) is below the turbo limit of the
C240 bench (about 2.8 GHz; `scaling_max_freq` 3.7 GHz). The settings are
read in the log (governor, `no_turbo`, EPP).

## 2. The test

Script: [`scripts/tc_license.sh`](scripts/tc_license.sh). Binaries from
TA/TB (`~/tq-build/bin`): `stock` `ed0aa7756bcb3b9f`, `optg`
`68fa275d450e7457`, `official` `984f46488bca713d`.

1. The official binary; `original` → TurboQuant `bits2`,
   `always_ram: true` (rebuild, about 80 min).
2. For `stock`, `optg`, `stock`, `optg`: the binary into the container;
   the full `t4_bench.py LABEL nors` measurement (labels `TC2-*`; it
   also warms the caches); then a 45 s 8-client K3 load, and 10 s into
   it, 20 s of `perf stat -p <qdrant pid>` with:

   | Event | What it counts |
   |---|---|
   | `cycles`, `ref-cycles` | core cycles; reference cycles at the TSC rate (2.1 GHz). Clock = cycles ÷ ref-cycles × 2.1 GHz |
   | `instructions`, `task-clock` | as in TA/TB |
   | `core_power.lvl0_turbo_license` | core cycles in license 0 |
   | `core_power.lvl1_turbo_license` | core cycles in license 1 |
   | `core_power.lvl2_turbo_license` | core cycles in license 2 |
   | `core_power.throttle` | core cycles while the core is throttled (for example, during a license change) |

   The four `core_power` events use the four general counters of a
   thread; `cycles`, `ref-cycles` and `instructions` use the fixed
   counters. So no multiplexing is expected (`perf` shows a percentage
   if it occurs).
3. The official binary; `original` → binary (rebuild, about 75 min);
   baseline check.

## 3. Effect on the host

| Kind | What |
|---|---|
| **Changed** | `qdrant-tq`: its binary (in turn; the official one at the end). `tq50k`: two rebuilds (bits2, then binary). |
| **Only read** | CPU frequency settings. Production Qdrant gets no request. `tank` gets no I/O. |
| **Load** | Two rebuilds of `tq50k` and the query load. |

## 4. Results

Settings at the start (03:13:11): governor `powersave` (intel_pstate),
`no_turbo` 0, `scaling_max_freq` 3,700,000 kHz, EPP
`balance_performance`. CPU: Xeon Gold 6252 @ 2.10 GHz.

### 4.1 Rebuild to bits2

PATCH at 03:13:26 with the official binary. Green at 04:31:27 (4,681 s;
T-series rebuilds took 4,400–4,700 s). Indexed segments show
`{"turbo": {"always_ram": true, "bits": "bits2"}}` (PASS). `zfs` used
84.9 GB after the rebuild.

### 4.2 License counters (20 s, 8-client K3 load, `nors`)

Raw values are in [`logs/tc-2026-12-05.log`](logs/tc-2026-12-05.log).
Derived values:

| Run | Clock (GHz) | L0 | L1 | L2 | Throttle | CPU/query (ms) | Mcycles/query | Minstr/query | IPC |
|---|---|---|---|---|---|---|---|---|---|
| TC2-stock | 2.116 | 1.41 % | **98.61 %** | 0.004 % | 0.030 % | 112.5 | 237.1 | 631.7 | 2.66 |
| TC2-optg | 1.760 | 2.22 % | 0.26 % | **97.41 %** | 0.048 % | 85.4 | 149.6 | 315.3 | 2.11 |
| TC2-stock-r | 2.118 | 1.36 % | **98.59 %** | 0.019 % | 0.029 % | 113.2 | 238.7 | 632.8 | 2.65 |
| TC2-optg-r | 1.758 | 2.52 % | 0.28 % | **97.21 %** | 0.049 % | 86.4 | 151.1 | 319.8 | 2.12 |

- Clock = `cycles` ÷ `ref-cycles` × 2.1 GHz. L0/L1/L2/throttle = the
  counter ÷ `cycles`.
- Queries in the 20 s window = load queries ÷ 45 × 20 (load: 2,350,
  2,750, 2,300, 2,700 queries in 45 s). The load counts come in steps of
  50 queries, so the per-query values have about ±2 % error.
- The counters are for the full Qdrant process (HTTP, search threads and
  the kernel), not for the kernel only.

**Multiplexing occurred.** `perf` shows 57 % (`cycles`), 71 %
(`ref-cycles`) and 86 % (the other events) of the time on the counters.
Thus all values are scaled estimates. The expectation in §2 (no
multiplexing) was wrong. A probable cause is the NMI watchdog, which
uses one counter; this is not verified. The check: in all four runs,
L0 + L1 + L2 = 99.9–100.0 % of `cycles`. Thus the scaled values agree
with each other, and the license fractions are reliable to about 0.1 %.

Repeats agree: stock and stock-r differ by less than 1 % in all values;
optg and optg-r differ by less than 2 %.

### 4.3 Bench numbers (the same as TB)

| Run | K3 1 c (q/s) | K3 8 c | K3 16 c | K2 1 c (q/s) | K2 1 c p50 | K2 8 c | K2 16 c |
|---|---|---|---|---|---|---|---|
| TC2-stock | 8.65 | 58.18 | 81.86 | 3.10 | 316 ms | 23.22 | 33.08 |
| TC2-optg | 11.55 | 66.32 | 87.66 | 3.43 | 287 ms | 23.67 | 35.41 |
| TC2-stock-r | 8.61 | 55.15 | 73.34 | 3.11 | 317 ms | 22.13 | 35.89 |
| TC2-optg-r | 11.48 | 65.11 | 82.94 | 3.39 | 290 ms | 21.76 | 37.38 |

optg against stock (mean of the two runs): K3 1 client +33.4 %, 8 clients
+16.0 %, 16 clients +9.9 %; K2 1 client +9.8 %. TB gave +32 % (K3) and
+9.5 % (K2) at 1 client. Quality values (`top1_vs_G2`, `overlap10`) are
the same as in TB, in the range of the tie-order changes.

### 4.4 Conclusion

1. **The hypothesis is confirmed.** `optg` runs 97 % of its cycles in
   license 2. `stock` runs less than 0.02 % in license 2. The clock drop
   (2.12 → 1.76 GHz, −17 %) is the change from license 1 to license 2.
   Throttle cycles are less than 0.05 % in all runs, so the license
   changes themselves cost almost nothing.
2. **`stock` is not in license 0.** It runs 98.6 % of its cycles in
   license 1. Thus the stock code also uses 512-bit (or heavy 256-bit)
   instructions, but not densely enough for license 2. This is why
   `stock` runs at 2.11 GHz and not at the turbo of the C240 bench
   (about 2.8 GHz, a license-0 load). The governor and EPP settings can
   also have an effect; this test does not separate that effect.
   **Correction (TD, 2026-12-06):** the conclusion that license 1 holds
   `stock` at 2.11 GHz is not right. In TD, `stock` runs 99 % in
   license 1 at 2.11 GHz with 1–8 clients, but at 2.27–2.35 GHz with
   16–64 clients. A license limit cannot rise with more active cores.
   Thus at this load something else holds the clock near the 2.1 GHz
   base clock; probably the power management (not verified). See
   [td-scaling.md](td-scaling.md) §4.2.
3. **The net effect.** `optg` needs 37 % fewer cycles per query (149.6
   against 237.1 M) and 50 % fewer instructions. The 17 % lower clock
   takes back a part of this gain: CPU time per query falls 24 %, not
   37 %. If `optg` ran at 2.12 GHz with the same cycles per query, the
   CPU time per query would be about 71 ms. This is an upper limit, not
   a forecast: a part of the work waits for memory and does not get
   faster with a higher clock.
4. **IPC falls from 2.66 to 2.11.** The batch kernel does more work per
   instruction (half the instructions for the same queries), so a lower
   IPC is not a defect.
5. **The gain falls with more clients** (+33 % at 1 client, +10 % at
   16). This test does not measure the cause. Two candidates: memory
   bandwidth with more cores in the batch kernel, and a lower turbo for
   more active cores. The clock at 1 client was not measured.
   **Correction (TD, 2026-12-06):** the fall is an artifact of the
   `t4_bench.py` load. With a closed-loop load, the K3 gain is +30 to
   +43 % at 1 to 96 clients. See [td-scaling.md](td-scaling.md) §4.3.

### 4.5 Rebuild back to binary

PATCH at 04:44:16 with the official binary. Green at 06:02:17
(4,681 s). Indexed segments show `{"binary": {"always_ram": true}}`
(PASS). `zfs` used 82.5 GB. Baseline check at 06:02:27: PASS (the config
equals the config after part 1 of T2).

End state, checked at 06:02:33: `qdrant-tq` runs the official binary
(sha256 `984f46488bca713d`); `tq50k` green, 2 segments, 50,087 points,
`original` binary `always_ram`; unit `tq-tc` inactive.

### 4.6 Logs

| File | Content |
|---|---|
| [`logs/tc-2026-12-05.log`](logs/tc-2026-12-05.log) | the full script log (settings, perf stat output) |
| [`logs/tc_results-2026-12-05.jsonl`](logs/tc_results-2026-12-05.jsonl) | `t4_bench.py` results, labels `TC2-*` |
| [`logs/tc_raw-2026-12-05.jsonl.gz`](logs/tc_raw-2026-12-05.jsonl.gz) | per-query results, labels `TC2-*` |
| [`logs/tc_patch-2026-12-05.jsonl`](logs/tc_patch-2026-12-05.jsonl) | the two PATCH records (`TC-bits2`, `TC-back`) |

## 5. Open items

- **The clock at 1 client.** Not measured. It tells if the smaller gain
  at 8 and 16 clients comes from the turbo limit for more active cores.
- **A license-0 reference.** A scalar load on the same cores gives the
  clock without AVX-512. It separates the license effect from the
  governor and EPP effect.
- **The multiplexing.** If exact counts are necessary, read fewer events
  per run (for example, the three license counters and `cycles` only).
