# Run log: TurboQuant and AVX-512 VNNI test on vector-store

This folder records the execution of
[`../../plans/turboquant-vnni-test-v1.md`](../../plans/turboquant-vnni-test-v1.md).
The plan says what to test and why. These documents say what was done,
with the exact commands, what each step did to the data and to Qdrant,
and the results.

Each phase has one document. Each document has the same sections:

1. **Purpose.** What the phase must find out.
2. **Effect on the host.** What the phase creates, changes or only reads.
   Read this section first if you want to know what happened to the data.
3. **Concepts.** The background that you need to understand the steps.
4. **Steps.** The exact commands and their raw output.
5. **Results.** The numbers, next to the older numbers.
6. **Corrections to the plan.** Facts that the phase found and that make
   the plan wrong.
7. **Open items.** What is not done, and why.

**Legend for numbers** (the same as the plan). **[measured]** = measured
on our hosts. **[estimate]** = a calculation or a judgement.
**[source]** = read in the Qdrant v1.19.2 source (commit `016542aa5deb`).
**[external]** = from a third-party source.

## Phases

| Phase | Document | State |
|---|---|---|
| T0 host baseline | [t0-host-baseline.md](t0-host-baseline.md) | done (root items 2026-11-02) |
| T1 kernel benchmark | [t1-kernel-benchmark.md](t1-kernel-benchmark.md) | done 2026-11-03 |
| T2 test collection | [t2-test-collection.md](t2-test-collection.md) | done 2026-12-03: C1–C3 pass, build 2,791 s; G1; PATCH round trips 6a/6b/7b full rebuilds 2,957–3,721 s, 7a no rebuild (conflicts with F13); baseline check pass |
| T2a full-MaxSim truth | — | gate: discussion with the user |
| T3 pooled matrix | [t3-pooled-matrix.md](t3-pooled-matrix.md) | done 2026-12-04 00:20 (rc=0, baseline check PASS); RAM candidate bits2 + rs2, no speed gain |
| T4 `original` matrix | [t4-original-matrix.md](t4-original-matrix.md) | done 2026-12-04 10:22 (rc=0, baseline check PASS); Q7 no; TurboQuant bits4 top-1 0.96 but about +140 GB RAM; O0 `rs2` best on 1 segment, production cost not measured |
| T4b 2-bit codes on disk (HDD / NVMe L2ARC) | [t4b-codes-on-disk.md](t4b-codes-on-disk.md) | done 2026-12-04 15:39 (rc=0, baseline check PASS); 2-bit on disk: RAM about 0, warm unchanged, cold p50 2.29 s (HDD) / 0.405 s (91 % NVMe L2ARC), about 0.2–0.25 s at 100 % [extrapolation] |
| MaxSim source check | [maxsim-source-check.md](maxsim-source-check.md) | done 2026-12-04: per-pair `score()` calls confirmed in v1.19.2; a batch kernel exists but MaxSim does not use it |
| MaxSim option A (design note) | [maxsim-option-a.md](maxsim-option-a.md) | written 2026-12-04; not built, not measured; lists the 3 changes and the 15 levers from the source |
| TA MaxSim option A, built and measured | [ta-maxsim-option-a.md](ta-maxsim-option-a.md) | done 2026-12-04 (19:45–23:10): equal scores; bits2 rerank +29 % q/s, but K2 −6 % and binary −22 %: needs a gated version |
| TB gated MaxSim option A (new loop only with a batch kernel) | [tb-maxsim-option-a-gated.md](tb-maxsim-option-a-gated.md) | done 2026-12-05 (23:48–03:12): equal scores; binary as stock; bits2 K3 +32 % q/s (CPU −22 %), K2 +9.5 % at 1 client |
| TC AVX-512 license counters (the clock drop with the batch kernel) | [tc-avx512-license.md](tc-avx512-license.md) | done 2026-12-05 (03:13–06:02): optg 97 % of cycles in license 2, stock 98.6 % in license 1; clock 2.12 → 1.76 GHz; CPU/query −24 % (cycles −37 %) |
| TD scaling test, 1 to 96 clients, stock against optg, one and two sockets | [td-scaling.md](td-scaling.md) | done 2026-12-06 (13:29–17:24): linear to 32 clients, second socket 2.0×; optg gain K3 +31 to +44 %, K2 +8 to +15 % at 1–96 clients (the TA–TC fall with clients was a load artifact); clock rises with load for both |
| TE energy preference (EPP) `performance` against `balance_performance`, stock and optg on bits2 | [te-epp-performance.md](te-epp-performance.md) | measurements done 2026-12-06 20:16: `performance` +8 to +10 % q/s at 32 clients, +3 to +6 % at 8, 0 at 96; optg gain unchanged; the 1-client clock depends on the step before; done 21:29 (rc=0, baseline check PASS, EPP restored) |
| TF pooled vectors in a second Qdrant instance on NVMe (split query) | [tf-pooled-nvme.md](tf-pooled-nvme.md) | done 2026-12-06 (21:30–21:56, rc=0): cold p50 2.74 s (HDD) → 0.34 s (NVMe split), 8.0 ×; warm 0.245 → 0.178 s; quality = today against the exact reference; `qdrant-pf` and `nvtest` still in place |
| TP profile of the cold split query on NVMe: CPU, read wait (drive and ZFS), run queue, HTTP, per query | [tp-nvme-profile.md](tp-nvme-profile.md) | done 2026-12-07: cold 351.7 ms per query = int8 walk 72, kernel fault path 64, drive 66, binary rerank 48, ZFS completion 28 ms; per 128 KB record 570 µs, of which drive 240 µs (queue depth 1) |
| TP levers: mechanism, expected effect, risk and test of each lever from TP (mmap advice, `recordsize`, XFS on mdadm, `init_on_alloc`, Optane, segments, int8 VNNI, optg) | [tp-levers.md](tp-levers.md) | explanation; levers 1–3 tested in TP2 (mmap advice correction: the rescore mapping is always sequential) |
| TP2 storage levers on one segment: ZFS read-ahead, `recordsize` 64K/32K, ext4 and XFS with read-ahead 0/40/64/128 KiB, profiles of the best variant | [tp2-storage-levers.md](tp2-storage-levers.md) | done 2026-12-07: ext4 or XFS + read-ahead 64 KiB cold 346 → 237 ms (−31 %), XFS = ext4, p90 453 → 278 ms, warm the same; per cold read 570 → 150 µs; ZFS read-ahead +56 ms, `recordsize` −10 ms; the cold query is now mostly CPU (int8 walk 81 ms). `nvtest` destroyed, `qdrant-pf` on XFS; `xfsprogs` installed |
| TF2 the split query with 18 data segments (`tq50k_s18`, `tq50k_pooled_s18` on XFS) | [tf2-segments.md](tf2-segments.md) | done 2026-12-07 (17:39–21:42, rc=0): split cold 0.19 s (queries 1–10) against 0.27 s with 1 segment; today's HDD path 4.3 → 9.9 s; 18 segments read 4.1 × (68.8 MB, 1,292 reads), in parallel; warm 1 client 112 ms; quality vs R slightly better (0.60 / 0.728); production estimate 0.25–0.4 s cold; 4 collections stay |
| TG an AVX-512 VNNI kernel for the int8 prefetch (lever 7): `vnni256`/`vnni512`, call shape `pair`/`row` | [tg-int8-vnni.md](tg-int8-vnni.md) | plan 2026-12-08, waits for go; saturation check passed (codes 0–127), scores must be bit-identical |
| T3m, T5, T6 | — | not started (T3m needs T2a) |

## Ledger: what exists on the hosts because of this run

Every object that this run creates goes into this table, with the phase
that made it and how to remove it. Production objects (`/tank/qdrant`,
the production Qdrant container, `dtic_archive*`) are never in this
table, because the run does not change them.

| Object | Host | Phase | Size | Remove with |
|---|---|---|---|---|
| `/srv/pdf-corpus/ingest/tq/.venv` (NumPy 2.5.4, qdrant-client 1.20.0, grpcio 1.85.1) | C240 | T0 | 126 MB | `rm -rf /srv/pdf-corpus/ingest/tq/.venv` |
| `~/tq-t0/` (benchmark log, clock samples, `sgemm_t.py`) | C240 | T0 | 24 KB | `rm -rf ~/tq-t0` |
| Debian packages `linux-cpupower`, `linux-perf` (6.12.113-1), installed by the user's sudo run | C240 | T0 | small | `sudo apt-get remove linux-cpupower linux-perf` |
| `findings/opnsense_config/config_2026-11-01_1807_running.xml` (export before the change) | Mac, network folder | T0 | 91 KB | keep: it is the rollback copy |
| `findings/opnsense_config/config_2026-11-01_crates_apply.xml` (the change was applied by the user in the GUI, 2026-11-02) | Mac, network folder | T0 | 91 KB | keep with the export |
| `index.crates.io`, `static.crates.io` in the firewall alias `LAB_EGRESS_HOSTS` | OPNsense | T0 | — | remove the two names in Firewall → Aliases |
| `/root/LAB_EGRESS_HOSTS.md5.txt.2026-11-02` (copy of the stale alias hash) | OPNsense | T0 | 32 B | `rm` |
| `~/tq-t1/` (Qdrant v1.19.2 source with the scratch patch, vendored crates, build output, image tar, scripts, `vpdpbusd_asm`, results) | C240 | T1 | 2.9 GB | `rm -rf ~/tq-t1` |
| Docker image `rust:1.98.1-slim-trixie` (loaded from the Mac's tar) | C240 | T1 | 1.8 GB | `sudo docker image rm rust:1.98.1-slim-trixie` |
| Docker image `rust:1.98.1-slim-trixie` (linux/amd64) | Mac, Docker Desktop | T1 | 0.9 GB | `docker image rm rust:1.98.1-slim-trixie` |
| `~/.config/cisco-utils/c240.pw` (C240 sudo password, made by the user, mode 600) | Mac | T1 | 8 B | `rm` (and change the password if it was ever pasted in chat) |
| `logs/` in this folder (copies of the T1 run logs) | repo | T1 | 67 KB | keep |
| ZFS dataset `tank/qdrant-tq` (quota 400G) + snapshot `@move-2026-12-03` | C240 | T2 | 82.5 GB | old copy since 2026-12-03 (not used); `sudo zfs destroy -r tank/qdrant-tq` after the user says so |
| ZFS pool `wdtest` (mirror of WD2000FYYZ S/N WD-WCC1P1217358 + WD-WCC1P1236126), dataset `wdtest/qdrant-tq` | C240 | T3 (moved 2026-12-03: tank mirror-0 degraded) | 82.5 GB | `sudo zpool destroy wdtest` (after the container is removed) |
| Container `qdrant-tq` (127.0.0.1:6343/6344, restart `no`, storage `/wdtest/qdrant-tq` since 2026-12-03), collection `tq50k` | C240 | T2 | — | `sudo docker rm -f qdrant-tq` |
| `~/tq-t2/` (scripts, `t2_docs.json`, `t2_copy.done`, `t2_verify.json`, results) | C240 | T2 | small | `rm -rf ~/tq-t2` |

## Scripts

The scripts that run on the host are in [`scripts/`](scripts/). A copy
goes to the host before each run. The copy in this folder is the
reviewed version.
