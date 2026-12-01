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
| T2 test collection | — | not started |
| T2a full-MaxSim truth | — | gate: discussion with the user |
| T3, T3m, T4, T5, T6 | — | not started |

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

## Scripts

The scripts that run on the host are in [`scripts/`](scripts/). A copy
goes to the host before each run. The copy in this folder is the
reviewed version.
