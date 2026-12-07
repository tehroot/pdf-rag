# TE: energy preference (EPP) `performance` against `balance_performance` (2026-12-06)

Not in the plan. In TD, the clock rose with the load for both binaries
(stock 2.11 → 2.35 GHz, optg 1.76 → 2.00 GHz, K3). A turbo limit falls,
not rises, with more active cores. Thus at a low load something holds
the clock low; the probable cause is the power management. The user
asked on 2026-12-06: "Ok, lets change the host energy setting". Choices
of the user: bits2 again (stock and optg), and EPP back to
`balance_performance` after the test. Host: C240 `vector-store`,
`10.40.0.167`. Claude ran all commands.

State: **done.** 18:04:14 to 21:29:40, `## end rc=0`, baseline check PASS. EPP 96 × `balance_performance` (21:29:40). Logs in [`logs/`](logs/): `te-2026-12-06.log`, `te_results-2026-12-06.jsonl`, `te_patch-2026-12-06.jsonl`.

## 1. The setting

| Setting | Where | Value |
|---|---|---|
| EPP (`energy_performance_preference`) | OS, per CPU, at runtime | `balance_performance` on all 96 CPUs (test: `performance`) |
| Governor | OS (`intel_pstate` active, HWP) | `powersave` (not changed) |
| EPB (`energy_perf_bias`) | OS, per CPU | 6 (not changed) |
| `hwp_dynamic_boost` | OS | 1 (not changed) |
| C-states, turbo enable, Energy Efficient Turbo | BIOS (CIMC) | not read, not changed |

With HWP, the CPU selects the clock itself; EPP is the hint from the OS
(`performance` = 0, prefer speed; `balance_performance` = prefer speed
with some energy saving). The change needs no reboot. A BIOS change
needs a reboot of the C240, which stops production Qdrant, `tank` and
the Phi VM; it is a second step only if EPP does not explain the low
clock.

## 2. Questions

1. Does EPP `performance` raise the clock at 1–8 clients?
2. Does it change the clock at 32–96 clients (the turbo limit)?
3. Does it change q/s, latency and the optg gain?

## 3. The test

Script: [`scripts/te_epp.sh`](scripts/te_epp.sh); the load is
[`scripts/td_scale.py`](scripts/td_scale.py) (as in TD).

1. The official binary; `original` → TurboQuant `bits2`,
   `always_ram: true` (rebuild, about 80 min).
2. For stock and optg (EPP order `balance_performance` → `performance`),
   then stock and optg again (order `performance` →
   `balance_performance`; the reversed order shows an order effect):
   1. The binary into the container; a warm load (`td_scale.py` K3 8
      clients 20 s, K2 8 clients 40 s; labels `TE-*-warm`).
   2. For each EPP value: set it on all 96 CPUs and check it (the script
      stops if one CPU has a different value); K3 and K2 at 1, 8, 32 and
      96 clients (10 s warm, 30 s measured), each with 20 s of
      `perf stat` (the 6 TD events). Labels `TE-<run>-bala` and
      `TE-<run>-perf`.
3. EPP `balance_performance`; the official binary; `original` → binary
   (rebuild); baseline check.

A trap sets EPP back to `balance_performance` on all CPUs when the
script ends, also after a failure.

**Change from TD:** `perf stat -p` tries the attach up to 3 times (in TD,
the attach failed 2 times when a thread ended at the same time).

**Check before the run (17:58):** EPP `performance` written to all 96
CPUs and read back (96 × `performance`), then back to
`balance_performance` (96 × `balance_performance`).

## 4. Effect on the host

| Kind | What |
|---|---|
| **Changed** | EPP of all 96 CPUs (in turn; `balance_performance` at the end). This also affects production: with `performance`, the CPUs run faster and use more power. `qdrant-tq`: its binary (official at the end). `tq50k`: two rebuilds. |
| **Only read** | Governor, EPB, BIOS settings are not changed. Production Qdrant gets no request. `tank` gets no I/O. |
| **Load** | Two rebuilds and the query load (all 96 CPUs busy in the 96-client steps). |

## 5. Results

Settings at the start (18:04:14): governor `powersave`, `no_turbo` 0,
`hwp_dynamic_boost` 1, EPB 6, EPP 96 × `balance_performance`.

### 5.1 bits2 rebuild

PATCH to bits2 at 18:04:32 with the official binary. Green at
19:24:18 (4,786 s; TD: 4,936 s), 2 segments, 150,261 indexed vectors,
check PASS (`original` = `turbo` bits2, `always_ram`). ZFS settled at
86.9 GB used.

### 5.2 stock (19:24–19:37)

Binary stock `ed0aa7756bcb3b9f`. Warm load: K3 8 clients 71.6 q/s; K2
8 clients only 0.85 q/s, p50 9.9 s (the caches were cold after the
restart). EPP order: `balance_performance` (19:25:58, 96 CPUs), then
`performance` (19:31:36, 96 CPUs).

| EPP | Kind | Clients | q/s | p50 ms | p99 ms | Qdrant CPUs | GHz | L0 | L1 | L2 | IPC | CPU ms/query | host busy |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| bala | K3 | 1 | 9.0 | 108 | 133 | 1.0 | 2.13 | 1 % | 99 % | 0.0 % | 2.70 | 112 | 1 % |
| bala | K3 | 8 | 75.8 | 105 | 132 | 8.0 | 2.25 | 1 % | 99 % | 0.0 % | 2.69 | 105 | 8 % |
| bala | K3 | 32 | 292.5 | 107 | 162 | 31.9 | 2.24 | 1 % | 99 % | 0.1 % | 2.61 | 109 | 34 % |
| bala | K3 | 96 | 529.3 | 178 | 236 | 93.2 | 2.30 | 0 % | 99 % | 0.8 % | 1.58 | 176 | 98 % |
| bala | K2 | 1 | 2.6 | 270 | 3263 | 0.6 | 2.48 | 64 % | 36 % | 0.0 % | 2.66 | 239 | 1 % |
| bala | K2 | 8 | 27.9 | 284 | 349 | 8.0 | 2.45 | 63 % | 37 % | 0.0 % | 2.68 | 287 | 8 % |
| bala | K2 | 32 | 104.5 | 300 | 404 | 32.0 | 2.42 | 61 % | 39 % | 0.1 % | 2.56 | 306 | 34 % |
| bala | K2 | 96 | 187.9 | 503 | 624 | – | – | – | – | – | – | – | 98 % |
| perf | K3 | 1 | 10.0 | 97 | 124 | 1.0 | 2.36 | 1 % | 99 % | 0.0 % | 2.70 | 101 | 1 % |
| perf | K3 | 8 | 78.5 | 100 | 124 | 8.0 | 2.33 | 1 % | 99 % | 0.0 % | 2.69 | 102 | 8 % |
| perf | K3 | 32 | 318.6 | 98 | 125 | 31.9 | 2.38 | 1 % | 99 % | 0.0 % | 2.66 | 100 | 34 % |
| perf | K3 | 96 | 529.6 | 178 | 231 | 93.5 | 2.30 | 0 % | 99 % | 0.9 % | 1.58 | 177 | 98 % |
| perf | K2 | 1 | 3.7 | 266 | 323 | 1.0 | 2.59 | 63 % | 37 % | 0.0 % | 2.68 | 275 | 1 % |
| perf | K2 | 8 | 29.0 | 271 | 329 | 8.0 | 2.59 | 63 % | 37 % | 0.0 % | 2.66 | 276 | 8 % |
| perf | K2 | 32 | 116.7 | 270 | 326 | 32.0 | 2.61 | 63 % | 37 % | 0.0 % | 2.64 | 274 | 34 % |
| perf | K2 | 96 | 187.3 | 505 | 626 | 93.8 | 2.43 | 41 % | 57 % | 2.0 % | 1.56 | 501 | 98 % |

bala = `balance_performance`, perf = `performance`. GHz = `cycles` ÷
`ref-cycles` × 2.1 GHz. The perf columns are for the Qdrant process in
the 20 s window; q/s and latency are for the 30 s window.

Notes:

1. **EPP `performance` raises the clock at 1–32 clients.** K3:
   2.13 → 2.36 GHz at 1 client (+11 %), 2.25 → 2.33 GHz at 8,
   2.24 → 2.38 GHz at 32. K2: 2.45 → 2.59 GHz at 8, 2.42 → 2.61 GHz
   at 32. With `performance`, the clock is almost the same from 1 to
   32 clients. Thus the rise of the clock with the load in TD came from
   EPP `balance_performance`.
   **Correction (§5.4):** the 1-client value is not an EPP effect. The
   repeat run (reversed order) gives 2.27 GHz with `performance` and
   2.36 GHz with `balance_performance` at 1 client. The 1-client clock
   depends on the step before it. The EPP effect is clear only at
   8–32 clients.
2. **At 96 clients, EPP has no effect.** K3 2.30 GHz and 529 q/s with
   both values; K2 187 q/s with both values. At full load, another
   limit (turbo or power) sets the clock.
3. **q/s follows the clock.** K3: +11 % at 1 client, +4 % at 8, +9 %
   at 32, 0 % at 96. K2: +4 % at 8, +12 % at 32, 0 % at 96. K2 p50 at
   32 clients: 300 → 270 ms. IPC does not change, so the gain is only
   the clock.
4. **The clock stays far below the 3.7 GHz maximum also with
   `performance`:** 2.36 GHz at 1 client in license 1 (K3), 2.59 GHz
   with 63 % license 0 (K2). EPP is not the only limit. Possible causes
   (not tested): the license 1 turbo table of the CPU, or a BIOS
   setting (power limit, Energy Efficient Turbo). The C240 benchmark of
   2026-10-11 also found a turbo limit of about 2.8 GHz.
5. **K2 1 client with `balance_performance` is not reliable.** p99
   3,263 ms and only 0.6 Qdrant CPUs: some queries waited for I/O (the
   caches were not yet fully warm; the warm load ran K2 at 0.85 q/s).
   The repeat run (`TE-stock-r`, order `performance` first) shows if
   the order has an effect.
6. **Gap: no `perf` values for bala K2 96.** The first attach failed
   ("No such process", a thread ended). The retry check of the script
   has a defect: it looks for the text `ref-cycles`, and the second
   error message also contains `ref-cycles` ("for event (ref-cycles)").
   Thus the script stopped after the second try and kept the error.
   The script is running, so it stays as it is; q/s and host busy
   are correct for this step.

### 5.3 optg (19:37–19:50)

Binary optg `68fa275d450e7457`. Warm load: K3 8 clients 100.9 q/s; K2
8 clients 31.3 q/s (the caches were warm from the stock pass). EPP
order: `balance_performance` (19:39:00, 96 CPUs), then `performance`
(19:44:38, 96 CPUs).

| EPP | Kind | Clients | q/s | p50 ms | p99 ms | Qdrant CPUs | GHz | L0 | L1 | L2 | IPC | CPU ms/query | host busy |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| bala | K3 | 1 | 11.8 | 83 | 103 | 1.0 | 1.75 | 2 % | 0 % | 97.8 % | 2.16 | 85 | 1 % |
| bala | K3 | 8 | 95.1 | 82 | 103 | 8.0 | 1.79 | 2 % | 0 % | 98.2 % | 2.15 | 84 | 8 % |
| bala | K3 | 32 | 376.8 | 82 | 128 | 31.9 | 1.87 | 1 % | 0 % | 98.5 % | 2.03 | 85 | 34 % |
| bala | K3 | 96 | 757.7 | 124 | 160 | 93.1 | 2.00 | 0 % | 0 % | 99.9 % | 1.31 | 123 | 98 % |
| bala | K2 | 1 | 4.0 | 249 | 297 | 1.0 | 2.45 | 73 % | 4 % | 23.6 % | 2.55 | 254 | 1 % |
| bala | K2 | 8 | 30.1 | 263 | 318 | 8.0 | 2.33 | 72 % | 4 % | 23.7 % | 2.55 | 266 | 8 % |
| bala | K2 | 32 | 118.4 | 265 | 354 | 32.0 | 2.36 | 71 % | 4 % | 24.7 % | 2.48 | 270 | 34 % |
| bala | K2 | 96 | 210.1 | 453 | 586 | – | – | – | – | – | – | – | 97 % |
| perf | K3 | 1 | 13.2 | 73 | 94 | 1.0 | 1.97 | 2 % | 0 % | 97.7 % | 2.15 | 76 | 1 % |
| perf | K3 | 8 | 104.6 | 75 | 94 | 8.0 | 1.96 | 2 % | 0 % | 98.0 % | 2.15 | 76 | 8 % |
| perf | K3 | 32 | 414.0 | 75 | 111 | 31.9 | 1.99 | 1 % | 0 % | 98.4 % | 2.10 | 77 | 34 % |
| perf | K3 | 96 | 758.7 | 124 | 159 | – | – | – | – | – | – | – | 98 % |
| perf | K2 | 1 | 4.0 | 246 | 293 | 1.0 | 2.49 | 72 % | 4 % | 23.5 % | 2.55 | 250 | 1 % |
| perf | K2 | 8 | 32.1 | 245 | 300 | 8.0 | 2.47 | 72 % | 4 % | 23.8 % | 2.55 | 250 | 8 % |
| perf | K2 | 32 | 128.1 | 245 | 298 | 32.0 | 2.51 | 72 % | 4 % | 23.9 % | 2.52 | 250 | 34 % |
| perf | K2 | 96 | 209.7 | 454 | 599 | 93.2 | 2.38 | 55 % | 5 % | 39.1 % | 1.49 | 444 | 98 % |

optg gain (optg q/s ÷ stock q/s − 1) with each EPP value:

| Kind | Clients | Gain, bala | Gain, perf |
|---|---|---|---|
| K3 | 1 | +31.1 % | +32.0 % |
| K3 | 8 | +25.5 % | +33.2 % |
| K3 | 32 | +28.8 % | +29.9 % |
| K3 | 96 | +43.2 % | +43.3 % |
| K2 | 1 | (stock value not reliable) | +8.1 % |
| K2 | 8 | +7.9 % | +10.7 % |
| K2 | 32 | +13.3 % | +9.8 % |
| K2 | 96 | +11.8 % | +12.0 % |

Notes:

1. **EPP `performance` raises the optg clock at 1–32 clients, as for
   stock.** K3: 1.75 → 1.97 GHz at 1 client (+12.6 %), 1.79 → 1.96 GHz
   at 8 (+9.5 %), 1.87 → 1.99 GHz at 32 (+6.4 %). q/s: +11.9 %,
   +10.0 %, +9.9 %. K2: +6.6 % at 8 clients, +8.2 % at 32. At 96
   clients, no change (K3 758 q/s, K2 210 q/s with both values).
   **Correction (§5.4):** as for stock, the 1-client value is a
   position effect, not an EPP effect (repeat: 1.88 GHz with
   `performance`, 1.97 GHz with `balance_performance`).
2. **The license 2 penalty stays.** The optg ÷ stock clock ratio for
   K3 with `performance` is 0.83–0.84 (1.97/2.36, 1.96/2.33,
   1.99/2.38); with `balance_performance` it is 0.80–0.83. EPP raises
   both binaries by about the same amount.
3. **The optg gain does not change with EPP** (within the noise of
   one run): K3 +30 to +33 % at 1–32 clients and +43 % at 96 with
   `performance`. The same as TD (§4.5).
4. **Gaps: no `perf` values for bala K2 96 and perf K3 96.** Both
   attaches failed with "No such process". In the first step the first
   error message contained `ref-cycles`, so the script did not try
   again (the defect of §5.2 note 6). In the second step all 3 tries
   failed. At 96 clients, Qdrant starts and ends threads often, so
   `perf stat -p` fails often. q/s, latency and host busy are correct
   for these steps.

### 5.4 Repeat runs, reversed EPP order (19:50–20:16)

`TE-stock-r` (binary stock, 19:50:38) and `TE-optg-r` (binary optg,
20:03:31). Warm loads: stock K3 76.6 q/s, K2 28.5 q/s; optg K3
94.4 q/s, K2 29.4 q/s. EPP order: `performance` (19:51:52 and
20:04:45), then `balance_performance` (19:57:30 and 20:10:23); each
time 96 CPUs with the same value. At 20:16:01 the script set EPP to
`balance_performance` (96 CPUs).

| Run | Kind | Clients | q/s | p50 ms | p99 ms | Qdrant CPUs | GHz | L0 | L1 | L2 | IPC | CPU ms/query | host busy |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| TE-stock-r-perf | K3 | 1 | 9.7 | 101 | 128 | 1.0 | 2.27 | 1 % | 99 % | 0.0 % | 2.70 | 104 | 1 % |
| TE-stock-r-perf | K3 | 8 | 77.0 | 101 | 129 | 8.0 | 2.29 | 1 % | 99 % | 0.0 % | 2.68 | 104 | 8 % |
| TE-stock-r-perf | K3 | 32 | 302.5 | 102 | 164 | 31.9 | 2.36 | 1 % | 99 % | 0.1 % | 2.55 | 106 | 34 % |
| TE-stock-r-perf | K3 | 96 | 529.3 | 178 | 231 | 93.4 | 2.30 | 0 % | 99 % | 0.9 % | 1.58 | 176 | 98 % |
| TE-stock-r-perf | K2 | 1 | 3.7 | 265 | 322 | 1.0 | 2.59 | 64 % | 36 % | 0.0 % | 2.68 | 272 | 1 % |
| TE-stock-r-perf | K2 | 8 | 28.7 | 274 | 332 | 8.0 | 2.54 | 63 % | 37 % | 0.0 % | 2.68 | 279 | 8 % |
| TE-stock-r-perf | K2 | 32 | 111.8 | 280 | 384 | 32.0 | 2.57 | 62 % | 38 % | 0.1 % | 2.58 | 286 | 34 % |
| TE-stock-r-perf | K2 | 96 | 187.0 | 506 | 627 | 93.8 | 2.44 | 41 % | 57 % | 2.0 % | 1.56 | 501 | 98 % |
| TE-stock-r-bala | K3 | 1 | 10.0 | 98 | 124 | 1.0 | 2.36 | 1 % | 99 % | 0.0 % | 2.67 | 101 | 1 % |
| TE-stock-r-bala | K3 | 8 | 74.9 | 106 | 131 | 8.0 | 2.22 | 1 % | 99 % | 0.0 % | 2.69 | 107 | 8 % |
| TE-stock-r-bala | K3 | 32 | 283.3 | 110 | 169 | 31.9 | 2.21 | 1 % | 99 % | 0.1 % | 2.57 | 113 | 34 % |
| TE-stock-r-bala | K3 | 96 | 529.8 | 178 | 231 | 93.4 | 2.30 | 0 % | 99 % | 0.8 % | 1.58 | 176 | 98 % |
| TE-stock-r-bala | K2 | 1 | 3.6 | 269 | 327 | 1.0 | 2.55 | 63 % | 37 % | 0.0 % | 2.67 | 278 | 1 % |
| TE-stock-r-bala | K2 | 8 | 28.1 | 282 | 346 | 8.0 | 2.49 | 63 % | 37 % | 0.0 % | 2.68 | 285 | 8 % |
| TE-stock-r-bala | K2 | 32 | 103.2 | 304 | 425 | 32.0 | 2.41 | 61 % | 39 % | 0.2 % | 2.53 | 310 | 34 % |
| TE-stock-r-bala | K2 | 96 | 187.3 | 506 | 632 | – | – | – | – | – | – | – | 98 % |
| TE-optg-r-perf | K3 | 1 | 12.6 | 78 | 96 | 1.0 | 1.88 | 2 % | 0 % | 97.8 % | 2.15 | 80 | 1 % |
| TE-optg-r-perf | K3 | 8 | 101.2 | 77 | 109 | 8.0 | 1.91 | 2 % | 0 % | 98.2 % | 2.13 | 79 | 8 % |
| TE-optg-r-perf | K3 | 32 | 397.3 | 78 | 126 | 31.9 | 1.97 | 1 % | 0 % | 98.5 % | 2.03 | 80 | 34 % |
| TE-optg-r-perf | K3 | 96 | 758.9 | 124 | 160 | 93.2 | 2.00 | 0 % | 0 % | 99.9 % | 1.31 | 123 | 98 % |
| TE-optg-r-perf | K2 | 1 | 4.1 | 243 | 291 | 1.0 | 2.49 | 72 % | 4 % | 23.8 % | 2.58 | 248 | 1 % |
| TE-optg-r-perf | K2 | 8 | 32.4 | 242 | 295 | 8.0 | 2.48 | 72 % | 4 % | 23.9 % | 2.57 | 247 | 8 % |
| TE-optg-r-perf | K2 | 32 | 127.5 | 246 | 323 | 32.0 | 2.50 | 72 % | 4 % | 24.2 % | 2.52 | 251 | 34 % |
| TE-optg-r-perf | K2 | 96 | 210.1 | 452 | 594 | 93.3 | 2.37 | 55 % | 5 % | 39.3 % | 1.51 | 444 | 98 % |
| TE-optg-r-bala | K3 | 1 | 13.2 | 74 | 94 | 1.0 | 1.97 | 2 % | 0 % | 97.7 % | 2.15 | 76 | 1 % |
| TE-optg-r-bala | K3 | 8 | 98.3 | 81 | 101 | 8.0 | 1.85 | 2 % | 0 % | 98.0 % | 2.16 | 81 | 8 % |
| TE-optg-r-bala | K3 | 32 | 373.2 | 83 | 128 | 31.9 | 1.86 | 1 % | 0 % | 98.6 % | 2.03 | 86 | 34 % |
| TE-optg-r-bala | K3 | 96 | 758.2 | 124 | 160 | 93.0 | 2.00 | 0 % | 0 % | 99.9 % | 1.31 | 123 | 98 % |
| TE-optg-r-bala | K2 | 1 | 3.9 | 249 | 298 | 1.0 | 2.45 | 72 % | 4 % | 23.6 % | 2.55 | 257 | 1 % |
| TE-optg-r-bala | K2 | 8 | 31.1 | 253 | 309 | 8.0 | 2.40 | 72 % | 4 % | 23.8 % | 2.57 | 257 | 8 % |
| TE-optg-r-bala | K2 | 32 | 117.4 | 267 | 373 | 32.0 | 2.34 | 71 % | 4 % | 25.1 % | 2.48 | 273 | 34 % |
| TE-optg-r-bala | K2 | 96 | 210.9 | 452 | 593 | 93.4 | 2.37 | 55 % | 5 % | 39.3 % | 1.51 | 443 | 98 % |

Gaps: `TE-stock-r-bala` K2 96 has no `perf` values (3 failed
attaches). `TE-optg-r-bala` K2 96 has values from the third try.

**Position effect at 1 client.** The 1-client K3 step is the first
step after each EPP change. Its clock depends on the step before it,
not on EPP:

| Binary | Step before | EPP | GHz | q/s |
|---|---|---|---|---|
| stock | warm load (8 clients) | `balance_performance` (TE-stock) | 2.13 | 9.0 |
| stock | warm load (8 clients) | `performance` (TE-stock-r) | 2.27 | 9.7 |
| stock | K2 96 clients | `performance` (TE-stock) | 2.36 | 10.0 |
| stock | K2 96 clients | `balance_performance` (TE-stock-r) | 2.36 | 10.0 |
| optg | warm load (8 clients) | `balance_performance` (TE-optg) | 1.75 | 11.8 |
| optg | warm load (8 clients) | `performance` (TE-optg-r) | 1.88 | 12.6 |
| optg | K2 96 clients | `performance` (TE-optg) | 1.97 | 13.2 |
| optg | K2 96 clients | `balance_performance` (TE-optg-r) | 1.97 | 13.2 |

After the full-load step, the 1-client clock is the same with both EPP
values. After the warm load, `performance` is higher by 0.13–0.14 GHz.
The cause of this history effect is not known (not tested). K2 at
1 client with `balance_performance`: 3.6 q/s, 2.55 GHz in the repeat.
Thus the 2.6 q/s of §5.2 came from the cold caches.

### 5.5 Summary: mean of the two runs

| Binary | Kind | Clients | q/s bala | q/s perf | Change | GHz bala | GHz perf |
|---|---|---|---|---|---|---|---|
| stock | K3 | 1 | 9.5 | 9.8 | +3.7 % | 2.25 | 2.31 |
| stock | K3 | 8 | 75.3 | 77.8 | +3.2 % | 2.24 | 2.31 |
| stock | K3 | 32 | 287.9 | 310.6 | +7.9 % | 2.23 | 2.37 |
| stock | K3 | 96 | 529.5 | 529.5 | 0.0 % | 2.30 | 2.30 |
| stock | K2 | 1 | 3.6 ¹ | 3.7 | – | 2.55 ¹ | 2.59 |
| stock | K2 | 8 | 28.0 | 28.9 | +3.0 % | 2.47 | 2.56 |
| stock | K2 | 32 | 103.8 | 114.2 | +10.0 % | 2.42 | 2.59 |
| stock | K2 | 96 | 187.6 | 187.2 | −0.2 % | – | 2.44 |
| optg | K3 | 1 | 12.5 | 12.9 | +3.2 % | 1.86 | 1.92 |
| optg | K3 | 8 | 96.7 | 102.9 | +6.4 % | 1.82 | 1.94 |
| optg | K3 | 32 | 375.0 | 405.6 | +8.2 % | 1.87 | 1.98 |
| optg | K3 | 96 | 758.0 | 758.8 | +0.1 % | 2.00 | 2.00 |
| optg | K2 | 1 | 4.0 | 4.0 | +2.5 % | 2.45 | 2.49 |
| optg | K2 | 8 | 30.6 | 32.2 | +5.4 % | 2.37 | 2.48 |
| optg | K2 | 32 | 117.9 | 127.8 | +8.4 % | 2.35 | 2.50 |
| optg | K2 | 96 | 210.5 | 209.9 | −0.3 % | 2.37 | 2.38 |

¹ Only the repeat run (the first run had cold caches, §5.2 note 5).
GHz is the mean of the steps with `perf` values.

optg gain (mean q/s): K3 +32 / +28 / +30 / +43 % at 1 / 8 / 32 / 96
clients with `balance_performance`, +31 / +32 / +31 / +43 % with
`performance`. K2 +9 / +14 / +12 % at 8 / 32 / 96 clients with
`balance_performance`, +10 / +12 / +12 / +12 % at 1 / 8 / 32 / 96 with
`performance`.

Answers:

1. **Does EPP `performance` raise the clock at 1–8 clients?** A
   little. At 8 clients +0.07–0.12 GHz (q/s +3 to +6 %). At 1 client
   the step history has a larger effect than EPP (§5.4). The low
   1-client clock of TD (stock 2.11 GHz, optg 1.76 GHz) is probably the
   same history effect: in TD, the 1-client step came after
   `t4_bench.py` (a medium load, not a full load).
2. **At 32–96 clients?** At 32 clients the largest effect: +0.11 to
   +0.17 GHz, q/s +8 to +10 %, K2 p50 −20 to −30 ms. At 96 clients no
   effect: there the clock is set by another limit (stock K3 2.30 GHz,
   optg K3 2.00 GHz, with both EPP values).
3. **q/s, latency, optg gain?** q/s follows the clock; IPC does not
   change. The optg gain does not change with EPP (K3 +28 to +32 %
   at 1–32 clients, +43 % at 96; K2 +9 to +14 %).

Thus EPP `balance_performance` explains only a part of the rise of the
clock with the load in TD (the part at 8–32 clients). Also with
`performance`, the clock stays far below the 3.7 GHz maximum (stock K3
2.31–2.37 GHz in license 1, optg K3 1.92–2.00 GHz in license 2). That
limit is not EPP. A test of it needs BIOS settings (CIMC, reboot) or
the turbo tables of the Xeon Gold 6252; not done.

For production: `performance` gives up to +10 % q/s at a medium load,
nothing at full load, and uses more power (not measured). EPP is a
runtime setting and is reset at a reboot. EPP is
`balance_performance` again (96 CPUs, read at 20:16).

### 5.6 Restore (20:16–21:29)

EPP `balance_performance` on 96 CPUs at 20:16:01. Official binary
`984f46488bca713d` at 20:16:23. PATCH `original` → `{"binary":
{"always_ram": true}}`; green at 21:29:39 (4,396 s), 2 segments,
150,261 indexed vectors, check PASS. ZFS settled at 82.5 GB used.
Baseline check PASS (21:29:40). The trap wrote EPP
`balance_performance` again at the end (96 CPUs). Read at 21:3x: unit
`tq-te` inactive, EPP 96 × `balance_performance`, `tq50k` green, binary.
