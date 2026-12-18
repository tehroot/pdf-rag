# Run: the swap-over to limits v3, the GPU query embedding, the worker v3 (2026-12-17)

Runbook: [README.md](README.md). Plans: [api-limits-v3](../../plans/api-limits-v3.md) (rev 4),
[waf-rate-limit-v1](../../plans/waf-rate-limit-v1.md) (rev 2). Worker C, all times UTC. Each host
write and each AWS write ran on the user's word in worker C's window. PRs: #71–#76 (code and
runbook), #81 (WAF 300 s windows), #82 (alarms without a budget replacement), #83 (heartbeat
schedule).

## Overview

```mermaid
flowchart LR
  V[visitor] --> CF["CloudFront (Pro plan)<br/>WAF pdf-rag-site: geo + per-IP rate rules (Count)"]
  CF --> GW["HTTP API: v3 route throttles"]
  GW --> L["Lambda pdf-rag-api<br/>queue cap 128"]
  EB["EventBridge pdf-rag-heartbeat<br/>every 5 min"] --> L
  L --> T[(DynamoDB pdf-rag-jobs)]
  T --> W["C240 worker v3<br/>40 slots, poll 50"]
  W --> SS["server-search<br/>SEARCH_SLOTS 8, PAGE 4"]
  SS --> N["nginx colpali-query (C240)"]
  N -->|"primary, 37 ms"| G["big-dumb RTX A4500<br/>10.250.0.2:8120 (direct link)"]
  N -.->|"backup, about 1.5 s"| C["C240 CPU sidecar<br/>1 x 48 threads, HF offline"]
  L -->|"HeartbeatAgeS, Errors, Duration"| A["alarms A1-A6"]
```

## Result

| Step | State | Time |
|---|---|---|
| S1 WAF per-IP rate rules (Count) + price class | **live**, in Count mode (run 1 failed, see below) | 08:33 |
| S2 sidecar E1 (query thread pool) | **live**, now 1 query at a time with 48 threads, HF offline | 07:44, final 08:06 |
| S3 M1 measurement | done; it found the `SEARCH_SLOTS` limit and **harmed 2 live searches** | 07:45–07:50 |
| Capacity stages 1–3 | done; `SEARCH_SLOTS` 2 → 4, `SEARCH_PAGE_SLOTS` 2 → 4 | 07:53–07:56 |
| G1–G4 GPU query embedding (not in the runbook) | **live**; `SEARCH_SLOTS` 4 → 8 | 08:14–08:22 |
| S4 worker v3 | **live** (40 slots, `TasksMax` 128) | 17:09 |
| S5 roman breaker \$200 | **open**: the request is with the roman session | — |
| S6 Api v3 throttles + queue cap 128 | **live**. The user accepted the risk of the \$80 roman breaker. | 08:31 |
| S7 alarms A1–A6 | **live** without the 50 % budget alert | 08:40 |
| A6 heartbeat schedule | **live** | 08:59 |
| S8 v3 tests | not run (freeze: the site is public) | — |
| WAF Count → Block | not run. The user records the rate rules as complete in Count; Block only after a review of the counts. | — |

Search capacity, inside server-search, paced (one slot stays free for live traffic):

| Configuration | At once | Searches/s | p50 | p95 | Query embedding p50 | C240 CPU avg / max |
|---|---|---|---|---|---|---|
| Start: `SEARCH_SLOTS` 2, CPU 2 x 24 | 2 | 0.94 | 2.09 s | 2.53 s | 1,245 ms | 38 % / 46 % |
| Stages 1–2: slots 4, CPU 4 x 24 | 3 | 1.02 | 2.87 s | 3.88 s | 1,592 ms | 59 % / 74 % |
| slots 4, CPU 1 x 48 | 3 | 1.13 | 2.66 s | 3.37 s | 1,287 ms | 72 % / 85 % |
| slots 4, **GPU** | 3 | 3.45 | 0.86 s | 1.05 s | 36 ms | 40 % / 49 % |
| slots 8, **GPU** | 7 | **4.42** | 1.57 s | 1.82 s | 37 ms | 83 % / **92 %** |

The query embedding was the limit until G3. Now the C240 CPU (Qdrant and server-search) is the
next limit: 92 % at 7 searches at once. The v3 search throttle (2 searches/s) is below half of the
measured 4.42/s, as plan §2 requires.

## S1: the WAF per-IP rate rules (Count)

**Run 1 (07:38): failed, rolled back by CloudFormation, no change.** WAF answered: "one or more WAF
features that are not included in the CloudFront Pricing Plan". The Pro plan accepts a rate-rule
window of 300 s only (roman's rules use 300 s). The fix (PR #81) keeps the average rates and
changes the window:

| Rule | Per IP | Window | `Retry-After` |
|---|---|---|---|
| 20 search (`POST /api/search`) | 50 | 300 s | 310 s |
| 21 page + overlay | 750 | 300 s | 310 s |
| 22 all `/api/` | 1,500 | 300 s | 310 s |

**Run 2 (08:33): live.** The change set had only the ACL (`Rules`, `CustomResponseBodies`) and the
distribution (`PriceClass` 100 → All, the value that the Pro plan had set; drift now `IN_SYNC`).
The ACL uses 24 WCU. The 3 rate rules count and block nothing. Worker B's web tag web-v0.7.0
(pause all `/api/` calls of the tab on a 429 `rate_limited`) has been live since about 08:00.

## S2: the sidecar E1 on the C240

What: the `/embed_query` endpoint runs in a bounded thread pool (PR #73), so a query embedding does
not stop the event loop. Effect on data: none (the query vectors only; no Qdrant write).

Steps (07:44), as in the runbook: the rollback tag `pdf-rag-colpali-server:pre-e1`; the production
clone to main by `git bundle` + `merge --ff-only` (`2094d3a`); a thin image (the old image + the new
`sidecar/src/`, no network); the 2 new variables; a config diff with only those 2 variables;
recreate `colpali-server` alone with its own file set. The model was ready after 40 s. Only
`pdf-rag-colpali` was recreated.

Effect: with 24 torch threads one query embedding took 783 ms (about 480 ms with 48 threads before).

## S3: M1 and the fault

M1 sent 1, 2, 4, 8 and 16 searches at once to `127.0.0.1:8085`, 60 s per level (07:45–07:50).

| At once | Searches | Searches/s | p50 | Refused (503 `busy`) |
|---|---|---|---|---|
| 1 | 42 | 0.69 | 1.43 s | 0 |
| 2 | 57 | 0.94 | 2.09 s | 0 |
| 4 | 62 | 1.01 | 1.97 s | 38,362 |
| 8 | 59 | 0.95 | 2.08 s | 63,367 |
| 16 | 58 | 0.95 | 2.15 s | 59,482 |

- **The limit:** server-search has its own setting `SEARCH_SLOTS` (default 2) and answers 503
  `busy` to a third parallel search. Thus the ceiling was about 1 search/s.
- **The fault (worker C):** the test held both slots for about 3 min and retried each 503 at once,
  with no pause (about 160,000 refused requests). **2 of the 4 public searches in that window
  failed** (`deadline_expired`). Lesson: before a load test on a live service, read the service's
  own concurrency limits, stay below them, and pause on 503. All later tests use a paced script
  with one slot free and a 2 s pause on an error.

## Capacity stages 1–3 and the 1 x 48 test

| Stage | Change | Restart |
|---|---|---|
| 1 (07:53) | sidecar `COLPALI_QUERY_CONCURRENCY` 2 → 4 (4 x 24 threads) | 13 s |
| 2 (07:53) | server-search `SEARCH_SLOTS` 2 → 4, `SEARCH_PAGE_SLOTS` 2 → 4 (config diff: only these 2) | 9 s |
| 3 (07:54) | paced test, 3 at once, 2 min | — |
| 1 x 48 (07:57) | sidecar 1 query at a time, 48 threads | **8.5 min, see below** |

Parallel embeddings on the CPU gave no gain: 4 x 24 made each embedding slower (1,592 ms), and
1 x 48 gave 1.13 searches/s against 1.02.

**Outage, 07:57–08:06 (visual search text-only for about 8.5 min; no search failed).** The LAB
firewall now drops the traffic to `huggingface.co` (it does not refuse it). The model load waited on
network retries. Fix (the user approved): an override with `HF_HUB_OFFLINE=1` and
`TRANSFORMERS_OFFLINE=1` (the model is in the local cache). With it the sidecar was ready in 21 s.

## G1–G4: the query embedding on the big-dumb RTX A4500

Why: the CPU embedding (about 0.5–1.6 s) was the limit; a GPU embedding is about 30 times faster.
The A4500 was idle (190 MB used by roman's render daemon). Effect on data: none. The page vectors
were also made on GPUs, so a GPU query embedding is closer to the ingest numerics.

| Step | Host | Change | Result |
|---|---|---|---|
| G1 (08:14) | big-dumb | container `colpali-q-a4500`: the E1 image, the GPU selected by UUID (not by index), bf16, HF offline, query concurrency 1, port bound to the direct-link address `10.250.0.2:8120` only | ready; 8.9 GB VRAM |
| G2 | C240 → big-dumb | `/healthz`, `/info` (`device: cuda`), one `/embed_query` | 59 ms through nginx (first call) |
| G3 (08:16) | C240 | nginx `pdf-rag-colpali-query`: the A4500 primary, the CPU sidecar `backup`; server-search `COLPALI_SIDECAR_URL` → `http://colpali-query:8090` (config diff: only this variable) | backup test: GPU container stopped → 1,573 ms through the CPU; GPU back → 365 ms (warm-up) |
| G4 (08:17–08:22) | C240 | paced test 3 at once; `SEARCH_SLOTS` 4 → 8; paced test 7 at once | 3.45 and 4.42 searches/s (table above) |

nginx settings: `max_fails=2 fail_timeout=15s` on the primary, `proxy_connect_timeout 1s`,
`proxy_next_upstream error timeout http_502 http_503 http_504 non_idempotent`, 2 tries. nginx
resolves `colpali-server` at start: restart `colpali-query` after a `colpali-server` recreate.

SSH over the direct link (C240 `10.250.0.1` ↔ big-dumb `10.250.0.2`): each user key is authorized
with a `from=` restriction and no agent or X11 forwarding; the host keys are pinned. The C240 nft
rule accepts TCP 22 from `10.250.0.2` on the direct-link interface only (the user approved the
rule).

**These host files are not in the repo yet** (a PR waits for the user's word):

| Host | File or object | Effect if lost |
|---|---|---|
| C240 | `docker-compose.hf-offline.yml` | a sidecar recreate can hang on `huggingface.co` again |
| C240 | `docker-compose.colpali-query.yml`, `colpali-query.nginx.conf` | a server-search recreate without this file goes back to the CPU sidecar (slower, not broken) |
| C240 | `.env`: `SEARCH_SLOTS=8`, `SEARCH_PAGE_SLOTS=4`, `COLPALI_QUERY_CONCURRENCY=1`, `COLPALI_TORCH_THREADS=48` | — (kept in `.env`) |
| big-dumb | the `docker run` of `colpali-q-a4500` and its thin-image Dockerfile | no restart definition in the repo |

Recreate commands on the C240 until then:

```
# server-search: always with the colpali-query file
sudo docker compose -f docker-compose.yml -f docker-compose.auth.yml -f docker-compose.public.yml \
  -f docker-compose.colpali-query.yml up -d --no-deps --no-build server-search
# colpali-server: always with the HF offline file
sudo docker compose -f docker-compose.yml -f docker-compose.hf-offline.yml \
  up -d --no-deps --no-build colpali-server
```

## S6 and S7: the v3 throttles and alarms

**S6 (08:31):** the Api change set had the stage `RouteSettings` and the Lambda code only, no
replacement.

| Route | Burst | Rate / s | Hold per call (s) |
|---|---|---|---|
| `POST /api/search` | 100 | 2 | 9 |
| `GET /api/page/…` | 200 | 16 | 3 |
| `GET /api/overlay/…` | 40 | 4 | 3 |
| `GET /api/jobs/{id}` | 200 | 40 | 0.25 |
| `GET /api/health` | 20 | 5 | 0.25 |

The most Lambdas that a full burst can hold:

```math
\sum_{\text{routes}} \left(\text{burst} + \text{rate} \times \text{hold}\right) = 649.25 \le 750 = \texttt{MAX\_HELD\_LAMBDAS}
```

Check: 3 searches answered 200 in the first request (about 1.5 s); `/api/health` showed
`queue.cap` 128.

**S7, first try (08:32): stopped before the execute.** The Budget change set replaced the monthly
budget, because the new 50 % notification changes `NotificationsWithSubscribers`. Worker C deleted
the change set. The fix (PR #82) has no 50 % alert. **S7 (08:40):** 3 alarms modified, 3 added; the
budget `pdf-rag-monthly` (\$25, 2 notifications) did not change.

| Alarm | Threshold |
|---|---|
| A1 API invocations | > 50,000 / h |
| A2 CloudFront requests | > 30,000 / h |
| A3 Lambdas at once | > 680 |
| A4 sustained load (the EC2 trigger) | `Duration` > 28,800,000 ms / h (8 Lambdas busy on average) |
| A5 Lambda errors | > 0 in 5 min |
| A6 worker silent | `HeartbeatAgeS` > 90 s, 2 of 2 periods of 5 min, missing data = breaching |

## The A6 heartbeat schedule (PR #83)

Why: the API Lambda wrote `HeartbeatAgeS` only on an API request. With no traffic, a dead worker
gave no alarm. The user chose option B: an EventBridge rule `pdf-rag-heartbeat`, `rate(5 minutes)`,
sends `{"pdfrag_heartbeat": true}` to the Lambda. The Lambda reads the worker's heartbeat item,
writes the metric and one log line, and writes nothing to the table.

Deploy order (each change set checked first): stack 0 (`CfnExecApi` policy document only:
`events:*` on `rule/pdf-rag-*`), Api 08:59 (+ the rule, + the invoke permission, ~ the Lambda code),
Budget 09:01 (the 6 alarms only). First scheduled heartbeat 09:05:03:
`{"req":"heartbeat","online":true,"age_s":24.6}`; A6 OK.

## S4: the worker v3 on the C240

The coordinator relayed the user's go. Worker C did not use the relay for a host write; the user
typed "go s4" in worker C's window.

Steps (17:09): build the `pdfrag_cloud` wheel and take the unit from main `d98eccc`; copy both; check
both sha256 values on the host; back up the unit (`.bak-2026-12-17-s4`);
`pip install --no-index --no-deps --force-reinstall`; install the unit; `daemon-reload`; one
restart at 17:09:16. Then wait one heartbeat period.

| Check | Before (17:09) | After (17:14) |
|---|---|---|
| Unit | `--slots 20`, `TasksMax` 64 | `--slots 40`, `TasksMax` 128 |
| Memory | 72 MB | 51 MB (`MemoryMax` 384M unchanged) |
| Worker | active | active, 0 restarts, "waiting for jobs" |
| Heartbeat (scheduled) | online, age 10.7 s | online, age 16.1 s |
| Alarms A1–A6 | OK | OK |
| `/api/health` | online, queue 0 / 128 | online, queue 0 / 128 |
| One search through the public API and the worker | 200, 2.03 s, 20 hits | 200, 1.81 s, 20 hits |
| API calls in 30 min | 32 (6 are heartbeats) | 34 |

The worker writes no journal line per job. Count the traffic with the Lambda `Invocations` metric.
Rollback: the unit backup (20 slots, `TasksMax` 64) and the wheel from `2474b30`, the same steps.

## Open

| Item | Note |
|---|---|
| S5 roman breaker \$80 → \$200 | in roman's CloudFormation stack `roman-sky`; the request is with the roman session |
| Repo PR for the host files above | the user's word |
| WAF Count → Block | after a review of the Count statistics; the user decides |
| S8 v3 tests | after the freeze; paced, below the live slots |
| big-dumb pool compose | it selects GPUs by index; index 1 is now the A4500. Change to UUIDs before a pool start. |
| big-dumb model-switch | it refuses LLM swaps while `colpali-q-a4500` runs; its stacks use `count: all` |
| Next capacity limit | the C240 CPU (92 % at 4.4 searches/s) |
