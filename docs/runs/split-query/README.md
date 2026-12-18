# Run doc: P5 steps 5a (Qdrant API keys, D12) and 5f (the split query)

Plans: [public-search-v2.md](../../plans/public-search-v2.md) §6 (order 5a → 5f → 5b → 5c → 5d),
[public-search-v1.md](../../plans/public-search-v1.md) D12,
[pooled-nvme-split-code-v1.md](../../plans/pooled-nvme-split-code-v1.md) (5f code + host steps),
[pooled-nvme-split-v1.md](../../plans/pooled-nvme-split-v1.md) (5f architecture and evidence).

Host: the C240 `vector-store` (10.40.0.167), production Qdrant 1.19.2 in `pdf-rag-qdrant`,
data on `tank/qdrant`. Every host write in this doc ran only after the user's go.

## Part 5a: the Qdrant API key and the read-only key

### What and why

Production Qdrant has no key today. Any process on the host, any container on the compose
network, the WORK VLAN (port 6333 through OPNsense) and big-dumb on the direct cable
(6333 and 6334) can read and write every collection. The public search (P5) puts
server-search and a search worker in front of this Qdrant. D12 gives Qdrant two keys:

- the **full key** for `pdf-rag-http` (ingest writes) and operator scripts;
- the **read-only key** for server-search and every read-only tool, so that a fault or a
  compromise of the public path cannot write.

### Effect on data and on Qdrant

- No data changes. The collections, the points and the segments stay as they are.
- The switch recreates the `pdf-rag-qdrant` container. Qdrant loads its collections again:
  2–10 min (seen 2026-12-15). During the load, search and ingest fail or are slow.
- `pdf-rag-http` is recreated to get the key.
- After the switch, every client without the right key gets 401 (no key or a wrong key) or
  403 (a write with the read-only key).

### Inventory of Qdrant clients (read 2026-12-15)

Sources: the Qdrant access log since the container was created (2026-10-15; gRPC calls are
not in it), the units, timers and crontabs on the host, and a search of the scripts on the
host and in the repo worktrees.

```mermaid
flowchart LR
  subgraph C240["C240 host"]
    subgraph DN["compose network pdf-rag_default"]
      HTTP["pdf-rag-http<br/>REST :6333 + gRPC :6334"]
      Q[("pdf-rag-qdrant 1.19.2")]
    end
    P3["p3-search-dev unit<br/>server-search (worker B's web/ dev)"]
    MAP["worker A map export scripts"]
    BEN["gate, benchmark, ops scripts"]
  end
  MAC["Mac (WORK VLAN)"]
  BD["big-dumb (direct cable)"]
  HTTP -- "full key" --> Q
  P3 -- "read-only key" --> Q
  MAP -- "read-only key" --> Q
  BEN -- "read-only key (ops: full)" --> Q
  MAC -- "6333 only; read-only key" --> Q
  BD -. "6333 + 6334 open; no client seen" .-> Q
```

Access log, REST sources:

| Source | User agent | First → last (UTC) | Client |
|---|---|---|---|
| 172.18.0.5 | Java-http-client/21.0.12.1 | 10-19 → 12-15 | `pdf-rag-http` |
| 172.18.0.1 | Java-http-client/21.0.13.1 | 12-15 23:34 → 12-16 02:25 | `p3-search-dev` |
| 172.18.0.1 | Python-urllib/3.13 | 10-15 → 12-16 01:17 | host scripts (last 72 h: worker A's export scrolls) |
| 172.18.0.1 | curl/8.14.1 | 10-15 → 12-15 | ad hoc checks on the host |
| 10.30.0.155 | curl/8.7.1 | 10-23 → 10-25 | the Mac |
| 192.168.1.152 | Python-urllib/3.9, curl | 10-20 | stale (the old flat LAN) |

Not Qdrant clients: `pdf-rag-colpali`, `pdf-rag-llama`, the `roman-*` timers. No crontab.

| Client | Key support before 5a | Key after 5a | Change |
|---|---|---|---|
| `pdf-rag-http` | yes (`QDRANT_API_KEY`, REST header + gRPC `withApiKey`) | full | value in `.env`, recreate |
| `p3-search-dev` (`~/p3-dev/dev-server.sh`) | yes (`QDRANT_API_KEY`; server-search also reads `SEARCH_QDRANT_API_KEY`) | read-only | read the key from `.env` in the script, restart the unit |
| worker A: `~/map-work/mapbuild/src/mapbuild/export_pages.py`, `export_chunks.py`, `~/map-work/export_pages.py` | no | read-only | patch in worker A's branch (env key + header) before the next export |
| 5f gate tools: `/srv/pdf-corpus/ingest/recall/recall_check.py`, `concurrency.py`, `rescore_check.py`, `ground_truth.py` | no | read-only | patched in 5a step S6 |
| server-search service, search worker (5c) | yes | read-only | from the start |

### Scripts that return 401 after the switch (not patched in 5a)

Each one needs the same fix. In Python with `urllib`: add the header
`"api-key": os.environ["QDRANT_API_KEY"]` to each `urllib.request.Request`. In
`qdrant-client`: `QdrantClient(..., api_key=os.environ["QDRANT_API_KEY"])`. In shell:
`curl -H @<(printf 'api-key: %s\n' "$QDRANT_API_KEY")`. Run the tool with the right key in
`QDRANT_API_KEY` (read-only, except where the table says full).

| Script (on the C240) | Key | Fix |
|---|---|---|
| `/srv/pdf-corpus/gpu-prefetch/gpu_prefetch_bench.py`, `e2e_check.py`, `depth_check.py` | read-only | urllib header |
| `/srv/pdf-corpus/gpu-prefetch/run_bench.sh` (`qdrant:6333`) | read-only | curl header |
| `/srv/pdf-corpus/gpu-prefetch/export_pooled.py` (gRPC 6334) | read-only | `api_key=` |
| `/srv/pdf-corpus/qlat.py`, `qlat2.py`, `qlat3.py`, `qerr.py`, `hnsw_bench.py` | read-only | urllib header |
| `/srv/pdf-corpus/ingest/curve_sampler.py`, `dup_audit.py` | read-only | urllib header |
| `~/query-latency/cold_profile.py`, `~/p0-bench/o1_overlay_check.py`, `p0_export_sample.py` | read-only | urllib header |
| `~/tq-t2/t2_common.py` (used by `t2_copy.py`, `t2_finish.py`) | read-only | urllib header |
| `/srv/pdf-corpus/ingest/upgrade/step0.sh`, `stepcheck.sh` (upgrade checks: collection info, exact counts) | read-only | curl header |
| `/srv/pdf-corpus/ingest/int8_monitor.sh`, `swap_back.sh` (collection info, counts) | read-only | curl header |
| `/srv/pdf-corpus/ingest/space_brake.sh` (sends `PATCH` to `dtic_archive_pages`) | full | curl header |
| `/srv/pdf-corpus/ingest_runner2.py` (bulk runner; Qdrant scrolls and counts, ingest through `:8080`) | read-only | urllib header |
| ad hoc `curl http://10.40.0.167:6333/...` from the Mac | read-only | curl header; `/healthz`, `/livez`, `/readyz` need no key |

### Code and repo change (PR for 5a)

| File | Change |
|---|---|
| `docker-compose.auth.yml` (new) | passes `QDRANT_API_KEY` and `QDRANT_READ_ONLY_API_KEY` to the `qdrant` service as `QDRANT__SERVICE__API_KEY` / `QDRANT__SERVICE__READ_ONLY_API_KEY`; `docker compose` refuses to start when one is missing |
| `QdrantGrpcUpserter`, `QdrantClient`, `QdrantAuthException` (new) | a gRPC `UNAUTHENTICATED` / `PERMISSION_DENIED` on the page upsert fails the batch at ERROR level; no REST fallback. Other gRPC faults keep the REST fallback |
| tests | `QdrantGrpcUpserterTest.isAuthFailure_*`, `QdrantClientTest.upsertMultivectorPoints_grpcAuthFault_*` and `_grpcTransportFault_*` |
| `.env.example`, `docs/deployment.md`, `CLAUDE.md` | the two variables, the "Qdrant API keys" section, the header forms, two failure-mode rows |

The `qdrant-pooled` keys (5f) go into the same overlay with the 5f PR, when that service
exists in `docker-compose.yml`.

### Switch procedure

```mermaid
stateDiagram-v2
  [*] --> S0
  S0: S0 pre-checks (read only)
  S1: S1 chmod 600 .env
  S2: S2 generate the keys into .env (never printed)
  S3: S3 update the host repo to main, add the overlay to COMPOSE_FILE (+ optional gRPC on 127.0.0.1)
  S4: S4 recreate qdrant + pdf-rag-http
  S5: S5 p3-search-dev to the read-only key, restart
  S6: S6 patch the 5f gate tools
  G: Gate
  RB: Rollback: remove the overlay from COMPOSE_FILE, recreate
  S0 --> S1: no Qdrant job, ingest queue empty, counts recorded
  S1 --> S2
  S2 --> S3
  S3 --> S4: user and worker B told (S5 restarts their dev view)
  S4 --> S5: /readyz 200, both collections green
  S5 --> S6
  S6 --> G
  G --> [*]: all pass
  G --> RB: a gate fails
  S4 --> RB: Qdrant does not come up
```

- **S0:** no Qdrant job (no `map-*` unit, no benchmark); `GET /ingest/jobs` has no QUEUED or
  IN_PROGRESS job; exact counts: `dtic_archive` 2,012,201, `dtic_archive_pages` 934,834.
  No ZFS snapshot: no data changes (coordinator, 2026-12-15).
- **S2:** two keys from `openssl rand -hex 32`, written by a script straight into `.env`
  (mode 600, owner `<user>`). No key on a command line, in a log, in the repo or in a
  message.
- **S3:** the host repo moves from `1f43a19` to the new main (git bundle; the host key has no
  GitHub access). `COMPOSE_FILE=docker-compose.yml:docker-compose.auth.yml`.
- **S4:** `docker compose up -d qdrant pdf-rag-http`.

### Gate

| Check | Method | Pass |
|---|---|---|
| no key | `GET /collections` without a header | 401 |
| health without a key | `GET /readyz` | 200 |
| full key, search | one `search_documents` through `pdf-rag-http` on `dtic_archive` | hits, no warning |
| full key, ingest | one small PDF with `enable_visual_index=true` into the test KB `d12_probe`, then `DELETE /kb/d12_probe?confirm=true` | ingest OK; no "gRPC upsert ... failed" and no "was refused by Qdrant" line in the `pdf-rag-http` log |
| read-only key, read | `POST /collections/dtic_archive_pages/points/count` | 200 |
| read-only key, write | `PUT /collections/d12_ro_probe` | 403 |
| counts | exact counts | unchanged |
| server-search | one search through `p3-search-dev` | hits |

### Results (2026-12-15, EST)

| Step | Result |
|---|---|
| A | host repo `/srv/pdf-rag` fast-forwarded `1f43a19` → `79f2313` from a git bundle; `docker-compose.yml` unchanged |
| S0 | no Qdrant job; ingest queue empty; exact counts 2,012,201 / 934,834; both collections green (8 / 18 segments) |
| S1–S3 | `.env` mode 600; two 64-hex keys (never printed); `COMPOSE_FILE=docker-compose.yml:docker-compose.auth.yml`; `QDRANT_GRPC_PORT=127.0.0.1:6334` (user decision); root-only copies `/root/qdrant-keys.env`, `/root/p3-search-ro.env` |
| S4 | 22:17:13 Qdrant recreated. **Incident:** Qdrant opens 6333 only after the collections load; the TCP healthcheck (`start_period` 20 s) marked it unhealthy after 80 s, and compose did not start `pdf-rag-http`. Recovery: unit `d12-s4b` waited for `/readyz` (200 at 22:22:05, load ≈ 5 min) and `healthy`, then started `pdf-rag-http` (22:22:06). Outage of Qdrant and `pdf-rag-http`: 22:17:12–22:22:06. Fix in the repo: `start_period` 15m + `start_interval` 5s on both Qdrant services |
| S5 | `p3-search-dev` restarted with `-p EnvironmentFile=-/root/p3-search-ro.env` (worker B's command); healthz ready, `map_generation` g1; one search: fusion, 0 warnings, 3 hits |
| S6 | the four recall gate tools send `api-key` from `QDRANT_API_KEY` (global urllib opener; backups `*.pre-d12`) |
| Gate | **PASS 12/12** (`~/d12/g_gate.py`): no key → 401, `/readyz` 200; read-only key: exact counts, PUT → 403 and nothing created; full key through MCP: search 3 hits 0 warnings; visual ingest of a 3-page PDF into `d12_probe` completed (5 chunks, 3 pages, gRPC with the key, 0 fallback or auth lines); `DELETE /kb/d12_probe?confirm=true` removed both collections and 3 images; counts unchanged. The visual embed of the probe took about 34 s for 3 pages on the C240 CPU sidecar |

Note: the running `pdf-rag-http` image is from 2026-10-19 (`--no-build`), so the auth-fault
fix (`QdrantAuthException`) reaches production only with the image rebuild of host step H5.

## Part 5f: the split query

### Code (branch `corpus-map/p5-split`, both flags off by default)

Design accepted by the coordinator 2026-12-15: a `PooledQdrant` holder bean (not a
qualified producer) and `searchPagesDetailed` returning `PageSearch(hits, warnings, path)`.

| Part | Where | Test |
|---|---|---|
| second instance | `PooledQdrant` (config `ingest.qdrant-pooled.*`, `Optional` values), non-CDI constructors of `QdrantClient` and `QdrantGrpcUpserter` | `QdrantClientTest.secondInstanceCtor_sendsItsOwnKey` |
| batch prefetch, rerank by ids | `QdrantClient.queryBatchIds`, `queryByIds` | `QdrantClientTest.queryBatchIds_*`, `queryByIds_*`; body shapes in `ColPaliPipelineSplitTest.split_*` |
| pooled collection layout | `MultiVectorConfig.pooledOnDiskInt8` (int8 `quantile` 0.99 `always_ram`, f32 on disk, m 16), optimizer 18 segments, cap 100 GB: the values read from `dtic_archive_pages` on 2026-12-15 | `ColPaliPipelineSplitTest.pooledWrite_createsPooledCollection_*` |
| dual write, delete, drop | `ColPaliPipeline.ingestPages`, `deleteDoc`, `dropVisualIndex` | `pooledWrite_*`, `pooledWriteOff_*`, `deleteDoc_and_dropVisualIndex_*` |
| split read + fallback | `ColPaliPipeline.searchPagesDetailed`, `splitStatus`; `FusionEngine.runVisual` adds the warnings | `split_*` (500, timeout, 404, filter outside the pooled payload, empty union, rerank failure) |
| public surface | `PublicHitMapper` → `visual_split_fallback`; `/healthz` `split_query`; `openapi/search-v1.yaml` | `PublicHitMapperTest`, `ServiceTest.search_splitPrefetchDown_*`, `ContractTest` |
| compose | service `qdrant-pooled` (profile `pooled`, ports 127.0.0.1:6335/6336), its keys in `docker-compose.auth.yml`, `pdf-rag-http` env | `docker compose config` with and without the profile |

### Local validation on real Qdrant (2026-12-15, Mac, not production)

What: two Qdrant v1.19.2 containers with keys (main + pooled), a test collection with the
production layout of `dtic_archive_pages` (binary `original` m 0 on disk, f32 pooled on
disk, int8 quantile 0.99 `always_ram`), 3,000 points, dim 8, 30 docs. Why: WireMock checks
only request shapes; this checks the semantics. No effect on production.

| Check | Result |
|---|---|
| no key: `GET /collections` / `GET /readyz` | 401 / 200 |
| read-only key: `PUT /collections/ro_probe` / exact count | 403 / 200 |
| `scripts/pooled_backfill.py create` | collection + 3 indexes; config read back = `pooledOnDiskInt8` + 18 segments + 100 GB cap |
| `copy --limit 1000`, then resume from `--state` | 1,024 then 3,000 points; resume continued at the saved offset |
| `verify --sample 500` | counts 3,000 = 3,000; 0 mismatches (vectors bit for bit, payload) |
| split vs single, 40 queries (half with a `doc_id` filter), top_k 10, the Java request shapes | candidate sets identical; **score sequences identical in 40/40**; top-1 id agreement 0.90–0.95, top-10 id overlap 0.915 |

**Finding: ties.** The rerank uses the binary-quantized `original` with `rescore` false, so
its scores are coarse (integers at dim 8, for example 40, 38, 36). Points with the same
score come back in a different order in the two paths: the multistage query and the
`has_id` query visit the points in a different order. Every difference in the 40
queries was a tie: the same score at each rank, and the same ids strictly above the
10th score. With `rescore` true, both paths gave identical lists.

Effect on the §4 quality gate of the plan: "top-1 agreement ≥ 0.98, top-10 overlap ≥ 0.95"
counts a tie swap as a fault. At dim 320 with about 20 query tokens, ties are rarer than at
dim 8, but they can occur at the top-10 cut. **Proposal (decision for the coordinator and
the user):** the gate passes when, for each query, the score sequences are equal (to
1e-4) and the set of ids with a score strictly above the k-th score is equal; report the
raw id agreement next to it for information.

**Follow-up (coordinator, 2026-12-15): a stable order in all paths.** `ColPaliPipeline` asks
the rerank for `top_k + 16` (`TIE_HEADROOM`), sorts by score (descending) and point id
(ascending), and cuts to `top_k`, in the single, split and fallback paths. The prefetch
limits do not change. Local result on the same container pair, 100 queries (half
filtered): identical lists 100/100 (top-1 1.000, top-10 overlap 1.000); mean single query
2.10 ms at limit 10, 2.22 ms at limit 26. A tie group larger than 16 at the cut can still
differ. With `rerank-rescore` true (not the production setting), the 16 extra results can
add f32 reads; not measured.

### Host steps

| Step | Result |
|---|---|
| H1 | `mdadm` 4.4 installed (`--no-install-recommends`: no MTA, so `mdmonitor` cannot send mail; open item). Guards by serial passed; ADATA `2L422LAE14UP` wiped (old `pftest` XFS); SN770 `24274K808533` had no signature. L2ARC drives not touched |
| H2 | `/dev/md/pooled` (md127), RAID 1, metadata 1.2, internal bitmap, in `mdadm.conf`, initramfs updated. Resync about 100 min at about 158 MB/s (default md speed limits) |
| H3 | XFS label `qdpooled` (an XFS label has 12 characters maximum: the first run stopped at `-L qdrant-pooled`), mounted at `/srv/qdrant-pooled` (`noatime,nofail`, fstab by UUID); udev rule `70-md-pooled-readahead.rules` sets read-ahead to 64 KiB (at 60 it ran before `63-md-raid-arrays.rules` sets `MD_NAME` and did not match); `mdcheck_start`/`mdcheck_continue` and `fstrim` timers active; 2 GiB direct read after a cache drop: 2.5 GB/s (during the resync) |
| H4 | host repo `18ea92b`; `.env`: `COMPOSE_PROFILES=pooled`, `QDRANT_POOLED_DATA_DIR=/srv/qdrant-pooled`; `qdrant-pooled` v1.19.2 started alone (`--no-deps`), ports 127.0.0.1:6335/6336; no key 401, full key 200, read-only PUT 403; main Qdrant untouched |
| H5 | image `pdf-rag-pdf-rag-http:3288e39` built on the Mac (`buildx`, linux/amd64; the build first failed: `server-http/Dockerfile` missed `server-search/pom.xml` since P2, fixed in PR #19), loaded on the C240 (host id `sha256:05a4e4ef…`); previous image tagged `pre-h5-2026-12-15` (`sha256:2b526202d572…`); `QDRANT_POOLED_URL=http://qdrant-pooled:6333`, `INGEST_COLPALI_POOLED_WRITE=true`; only `pdf-rag-http` recreated (18 s down). Check 10/10: a probe ingest landed 3 points in both instances, pooled layout correct, `DELETE /kb` cleared both (the tag is the id before the 2026-12-18 history rewrite; now `5e2c400`) |
| H6 | resync ended 23:41 (the `md127` limit raised to 1 GB/s for the last 20 %, then back to the default). `create` + measurement: 86 points/s with one stream (≈ 3 h). Two bottlenecks removed: (1) `qdrant-pooled` built HNSW during the load (up to 22 cores): `indexing_threshold` 0 for the load; (2) the Python client was GIL-bound (8 threads = 100 % of one core): one process per UUID range (PRs #23, #24). 8 processes: 641 points/s; full run 00:26:45–00:50:01, 934,834 points; verify: exact counts equal, 1,000/1,000 sample points identical. Latency during the copy: warm 0.21 → 0.26 s. Then `indexing_threshold` 20,000 + `max_optimization_threads` 16; HNSW build 00:51–02:28 (≈ 98 min, 15–52 cores; a PATCH mid-build would cancel it, so no change) |
| H7 | gates and decision: plan §4 ("H7 result and decision"). `.env`: `INGEST_COLPALI_SPLIT_QUERY=true`, `COLPALI_PREFETCH_HNSW_EF=384`; only `pdf-rag-http` recreated (02:57:30–02:57:42). Each MCP search makes one `points/query/batch` on the pooled instance and one rerank on the main one; 5 hits, no warnings. **Fallback test:** `qdrant-pooled` stopped: 3/3 searches answered (5 hits) with the warning `visual split query fell back to the single-instance path (pooled instance unavailable)`, 3.84–3.95 s each (normal 0.8–1.0 s; the extra ≈ 3 s is the split timeout); green again 11 s after `docker start`; then no warnings. RAM available 131 GB |

### Open items

- The fallback costs the full 3 s split timeout on every search while the pooled instance is
  down. Proposal: a circuit breaker (skip the split for some seconds after a fallback).
- `COLPALI_PREFETCH_HNSW_EF=384` also applies to the fallback path on the main instance, and
  server-search needs the same value when it runs as a C240 service (5b/5c).
- Flaky test `ColPaliPipelineSplitTest.pooledWriteOff_ingestNeverCallsPooled` (one WireMock
  404 in worker B's run, 2026-12-16): not reproducible (5 random-order runs passed). The 404
  body was `not found`, which is not WireMock's unmatched-request text, so the request most
  likely reached another listener on the same port (several agents' processes on one Mac;
  Java resolves `localhost` to 127.0.0.1, then `::1`). Hardening later: WireMock bound to
  127.0.0.1 and `127.0.0.1` URLs in the tests.

- md alerts reach only the journal: no MTA on the C240, and none is installed. Planned:
  `PROGRAM` in `mdadm.conf` runs a script that logs each event (`logger -t mdadm-event`)
  and writes a state file under `/var/lib/mdadm-events/`. Wire it to the user's
  notification path later.
- The running `pdf-rag-http` image predates the 5a and 5f code; H5 builds it on the Mac
  (`docker buildx build --platform linux/amd64`; no LAB egress to Maven Central), loads it
  on the C240, and keeps the previous image id for a rollback.

## Part 5b (service): server-search on the C240

Owner: worker D (coordinator, 2026-12-16); the 5b depth code is worker B's, the
search-worker (5c) worker C's.

### What and why

The search-worker (5c) calls `server-search` on `127.0.0.1:8085`. Until now only worker B's
dev unit `p3-search-dev` (a host JVM, root, 1 search slot, a private map root, the
read-only key from `/root/p3-search-ro.env`) answered there. The service replaces it with a
container from `server-search/Dockerfile` and the overlay `docker-compose.public.yml`
(component doc §5). Effect on data: none (read-only key, read-only mounts).

### Cutover (each step with the user's go; the coordinator warns worker B first)

1. Build the image on the Mac from a main sha (`docker buildx build --platform
   linux/amd64 -f server-search/Dockerfile`), `docker save | gzip`, scp, `docker load`, tag
   `pdf-rag-server-search:<sha>` and `:latest`.
2. Host repo to that main sha (bundle). `.env`: `COMPOSE_FILE=…:docker-compose.public.yml`,
   `SEARCH_INDEX_GENERATION=dtic_archive-2026-12-16`. Check `/tank/map/current` = `g1`
   (read only; never written from here).
3. `systemctl stop p3-search-dev`, then `docker compose up -d --no-deps --no-build
   server-search`. Port 8085 is free between the two (a few seconds).

### Gates

| Check | Pass |
|---|---|
| `/healthz` | `ready` true, `map_generation` `g1`, `split_query` `on`, `generation` `dtic_archive-2026-12-16` |
| a search (`/v1/search`, `top_k` 5) | hits, no warnings; every hit has only the contract's `Hit` fields |
| a page route (`/v1/page/{doc_id}/{page}` of a hit) | 200, a PNG |
| key | the container's `SEARCH_QDRANT_API_KEY` is the read-only key (hash compare, not printed); `QDRANT_API_KEY` is blank |
| split | each search makes one `points/query/batch` on `qdrant-pooled` |
| exposure | 8085 is not reachable from the Mac (LAN) |
| latency | 10 searches, p50 |
| dev view | worker B checks the web dev view through the tunnel once |

### Results (2026-12-16, EST)

| Item | Result |
|---|---|
| Image | `pdf-rag-server-search:3055307` built on the Mac (CI's first `docker (server-search)` build also passed, 2 min 19 s); host id `sha256:7463f5f8…`, label rev `3055307fc3fe` (ids before the 2026-12-18 history rewrite; now `209b4d8`) |
| Host | repo `209b4d8`; `.env`: `COMPOSE_FILE=docker-compose.yml:docker-compose.auth.yml:docker-compose.public.yml`, `SEARCH_INDEX_GENERATION=dtic_archive-2026-12-16`; `/tank/map/current` = `g1` (read only); `pdf-rag-http` uses the same sidecar and embedder URLs as the overlay |
| Cutover | `p3-search-dev` stopped 03:37:58; `pdf-rag-server-search` ready 03:38:05 (7 s); no other container touched |
| Key | `SEARCH_QDRANT_API_KEY` = the read-only key (hash match); `QDRANT_API_KEY` blank |
| Gates | **PASS 7/7**: `/healthz` ready, `map_generation` g1, `split_query` on, generation; a search: fusion, 5 hits, 0 warnings; top-level fields = `SearchResponseInternal`, hit fields = `Hit`, all hits with map positions; page route 200 PNG (252 KB at w=512) |
| Split | 11 searches → 11 `points/query/batch` on `qdrant-pooled` |
| Exposure | 10.40.0.167:8085 not reachable from the Mac (LAN) |
| Memory | 285 MB of the 4 GB limit |
| Latency | 10 searches p50 2.47 s (max 4.22 s); 8 more: p50 1.80 s = text embed 29 ms + visual embed 468 ms (CPU sidecar) + visual 442 ms (split, ef 384) + **text 841 ms** |

### Open items (service)

- **The text side is the largest part of a search: 841 ms p50** on `dtic_archive` (2,012,201
  chunks, the main instance). The plan's estimate of about 1 s per search assumed a cheaper text
  side. Collection settings (read 2026-12-16): 384-dim Cosine, **no quantization**, HNSW m 16 /
  ef_construct 100 in RAM, 8 segments (`default_segment_number` 0 = auto),
  `on_disk_payload: true`. Not measured yet, a candidate cause: the payloads (the chunk text) of
  the 4 × `top_k` text candidates come from disk on `tank`. Measure before any change.
- The visual query embedding runs on the C240's CPU sidecar: 468 ms p50.
- Dev leftovers: `/root/p3-search-ro.env` (a copy of the read-only key) and `~/p3-dev`
  (88 MB). Nothing live references them (units, crons, scripts checked); only two docs do:
  `docs/runs/corpus-map-p3/scripts/dev-server.sh` (worker B's old dev command) and this run
  doc. Worker B's dev-view check through the tunnel passed (10 hits, all with g1 map
  positions; list and grid views, page view and overlay; a depth-10 search about 4.1 s end to
  end through the tunnel). Both removed afterwards (user's go); the old dev script is marked
  historical.

## Part 5b (depth): deploy and the depth gate (2026-12-16)

### Deploy

Both images from main `e08dcdb` (5b depth, PR #31; the probe-Error fix, PR #28), built on the
Mac, loaded on the C240; previous images tagged `:pre-e4880ba` (the id before the 2026-12-18 history rewrite). Each container recreated alone:
`server-search` 04:21:15–04:21:21 (host image `sha256:d65c3a9d…`), `pdf-rag-http` 04:21:21–04:21:28
(`sha256:ca97f9ab…`). The Qdrant containers were not touched. `server-search` takes the depth caps
from its own config (visual pages 200 on the split path, 20 on the single path, prefetch 400,
`top_k` up to 100); `pdf-rag-http` keeps 0 (no cap), so MCP results do not change.

### Depth gate (127.0.0.1:8085; 10 queries each; p50; first pass / repeat)

| `top_k` | `visual_depth` | visual stage | text | visual embed | total |
|---|---|---|---|---|---|
| 10 | 20 | 565 / 361 ms | 702 / 9 ms | ≈ 475 ms | 1.82 / 0.91 s |
| 50 | 100 | 966 / 631 ms | 439 / 14 ms | ≈ 475 ms | 1.89 / 1.12 s |
| 100 | 200 | **918** / 690 ms (gate ≤ 2 s: pass) | 248 / 26 ms | ≈ 450 ms | 1.73 / 1.20 s |

No warnings; hits = `top_k`. "First pass" means query texts not sent before; the host caches were
not dropped (that would slow production).

**Response size at `top_k` 100** (20 responses): raw max 112,952 bytes (p95 112,951, p50
104,483); gzip level 6 max 46,862 bytes (p95 46,861, p50 42,106). Under the 300,000-byte cap of
the API worker (option A).

### Text side: where the time goes

The direct production request (`/points/search`, no `hnsw_ef`), 20 new query texts:

| limit | ids only (first touch) | with payload, first | with payload, repeat | payload size |
|---|---|---|---|---|
| 40 | 124 ms | 16 ms | 10 ms | 51 KiB |
| 400 | 125 ms | 40 ms (max 110) | 34 ms | 505 KiB |

The payload read (`on_disk_payload: true`) is not the cost. The cold cost is the HNSW walk: the
text vectors (`vector_storage/vectors/chunk_*.mmap`) and the graph (`vector_index/links_compressed.bin`)
of `dtic_archive` are mmap files on `tank`; 2.48 of their 3.46 GiB were in the page cache at the
time of the measurement. A new query touches pages that come from the ARC, the L2ARC or the HDDs:
124–700 ms on a first touch, 10–30 ms on a repeat. This conflicts with the rule that search must
not depend on page-cache residency (CLAUDE.md).

Options (decision for the user): (a) an int8 scalar copy of the text vectors `always_ram`
(about 0.75 GB; f32 rescore only for the top candidates, the pooled-vector pattern; a collection
change on production that re-optimizes 2M points); (b) the text collection on the NVMe instance;
(c) a periodic warm read (no guarantee); (d) accept. The user chose (a), measured on a copy first.

## Text side: int8 test result and the page-cache watcher (2026-12-16)

### int8 on a copy (plan docs/plans/text-int8-v1.md): not adopted

A copy of `dtic_archive` (2,012,201 points, scroll copy at about 5,100 points/s with 4
processes, production warm latency +5–10 % meanwhile) on a test instance on
`tank/qdrant-texttest` (ARC and L2ARC off for its data). To force the evictions seen on
production, the test container ran under a 4 GiB memory limit (its anonymous memory was
2.15 GiB; `memory.stat` confirmed that the mapped pages count against the limit). This is
the worst case: the copy is under constant pressure, production only after big IO jobs.

| Run (4 GiB limit, cold first pass p50) | limit 40 | limit 400 | recall @40 / @400 vs exact f32 |
|---|---|---|---|
| f32, as production (no params) | 92 ms | 126 ms | 0.984 / 0.967 |
| int8 `always_ram`, no params | 613 ms | 1,780 ms | 0.886 / 0.912 |
| int8, rescore + oversampling 2.0 | 1,524 ms | 3,240 ms | 0.983 / 0.990 |
| int8, no rescore | 1,039 ms | 1,596 ms | 0.886 / 0.912 |

Findings:
- int8 was slower under memory pressure in every variant, and lost recall without rescore.
  Adding the quantization rebuilt 7 of 8 segments (new HNSW graphs); how much of the
  slowdown comes from the rebuild was not isolated (after removing the quantization again,
  the copy stayed `grey` under the limit). The test was stopped and the copy deleted.
- Both storage layouts are evictable mapped files: production's older segments use
  `InRamChunkedMmap`, segments built by 1.19.2 use `InRamMmap`; the collection configs are
  identical. (A first report that the copy held its vectors in anonymous memory was wrong.)
- Production's text files were 3.04 of 3.09 GiB resident again after the IO jobs ended: the
  cold cost appears only after big IO jobs.

Decision (user, 2026-12-16): keep f32; keep the files warm automatically.

### qdrant-warm: a page-cache watcher

`deploy/qdrant-warm/` (script, systemd service + timer, env example). Every 5 min the timer
measures with `fincore` how much of the HNSW files of `dtic_archive` (vectors
`chunk_*.mmap` / `matrix.dat` and `links_compressed.bin`, about 3.7 GB) is in the page cache.
Below 98 % it touches every page through `mmap` at idle IO priority. A plain `read()` does
not work on ZFS: it is served from the ARC and leaves the page cache as it is (first test:
`cat` left the residency at 91.9 %). Log: `journalctl -t qdrant-warm`. The service has no
`MemoryMax`: page-cache pages are charged to the reader's cgroup.

Test on the C240 (run by hand, before the install): residency 91.9 % → 100.0 % in 1 s (blocks
from the ARC); then 10 new text queries at limit 40: first touch p50 8.4 ms (max 52), repeat
6.7 ms; before the warm-up a first touch cost about 124 ms. Threshold and interval can be
tuned later (`/etc/default/qdrant-warm`, the timer).
