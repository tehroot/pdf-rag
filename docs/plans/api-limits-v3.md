# Plan: public search API limits v3 (search ≥ 4/s)

Status: PLAN, rev 4 (2026-12-17; rev 3: bursts, not a sustained load; the EC2 trigger; rev 4: the
build — the queue shards deferred, alarms A5/A6, the price class, E1 values). The swap-over runbook:
[docs/runs/swap-over-v3](../runs/swap-over-v3/README.md). Nothing is built, measured or deployed for v3. **FREEZE**: the site
is public (the user: "don't load it down or do anything that mucks with the routes"). Every
measurement and deploy below needs the user's word in worker C's window.

The user's targets:
- "we should really increase the rate capacity up";
- "we need to get 0.4/s up an order of magnitude at least": `POST /api/search` ≥ **4/s** site-wide,
  sustained;
- `MAX_HELD_LAMBDAS` = **750** ("just set it at 750 like i said previously"), still with no
  reservation: the 1,000 Lambdas of the account stay shared with roman on demand.

Order: the per-IP WAF rules ([waf-rate-limit-v1](waf-rate-limit-v1.md)) first (Count, then Block).
With higher site-wide limits, they are what stops one client from taking the budget.

## 1. Summary

```mermaid
graph LR
  V[visitors] --> WAF["WAF per-IP rules"]
  WAF --> GW["route throttles<br/>v2 search 0.4/s → v3 4/s"]
  GW --> L["Lambda (pool 1,000 shared)<br/>MAX_HELD 40 → 750"]
  L --> Q[("a#queue: 1 hot item<br/>→ 8 shards (§5)")]
  Q --> W["C240 worker<br/>20 slots, POLL_LIMIT 10 (§4)"]
  W --> SS["server-search"]
  SS --> E["colpali sidecar, CPU<br/>ONE query embedding at a time<br/>~0.48 s → ceiling ~2 searches/s"]
  SS --> QD["Qdrant pooled (NVMe) + main"]
```

| Question | Answer |
|---|---|
| Can the home side carry 4 searches/s today? | **No.** The query embedding is the limit: about 2 searches/s at most (§2). |
| What gets it there? | a parallel or faster query embedding (§3), a larger worker poll (§4), a sharded queue counter (§5) |
| Can the Lambda side carry it? | yes: about 9 Lambdas held for search at 4/s in practice, 36 at the worst wait (§6) |
| Cost at realistic traffic | a few dollars a month above the Pro plan (§8) |
| Cost if the limits are used all month | about \$1,490 a month at the v3 rates; **about \$6,500 a month if 750 Lambdas stay busy** (§8) |
| When is EC2 better? | at about 5–8 Lambdas busy on average (about \$45–70 a month of Lambda + HTTP API); a sustained-load alarm (A4) and a cost trigger tell the user (§10) |

## 2. The home side: proof that 4/s does not hold today

Read on the C240 (2026-12-17, read only) and in the code:

| Part | Fact | Capacity |
|---|---|---|
| Query embedding | container `pdf-rag-colpali`, `COLPALI_MODEL=TomoroAI/tomoro-colqwen3-embed-4b`, `COLPALI_DEVICE=cpu`; `sidecar/src/colpali_server/main.py` `async def embed_query` calls the blocking inference on the event loop of one uvicorn process | **one query at a time**, about 0.48 s each (T3 `embed_visual_ms` 481) → about **2.1 searches/s** for the whole site |
| Visual search | split query: pooled prefetch on `qdrant-pooled` (NVMe `md127`) + rerank on the main Qdrant; about 0.65 s per search (T3 `visual_ms` 663) | many in parallel (TurboQuant TD: Qdrant scales to 96 clients); `md127` ≤ 2 % busy in the tests |
| Worker | 20 slots; `POLL_LIMIT` 10 candidates per poll, a poll about every 1 s | about **10 new jobs claimed per second** |
| C240 CPU | 96 CPUs; avg 5 %, max 32 % in the tests | large |

The tests agree: at 3 searches at once the search run p95 was 1.33 s; with 12 page jobs beside them,
2.83 s. A search waits for the one embedding at a time.

**Little's law at 4 searches/s:** with about 1.25 s per search, 5 searches run at once on average. The
slots carry that; the one-at-a-time embedding (0.48 s × 4/s = 1.9 s of embedding work per second)
does not.

**Measurement M1** (the user's word, off-peak, about 5 min, directly against server-search
`127.0.0.1:8085` on the C240; no route, no Lambda, no quota): 1, 2, 4, 8, 16 searches at once, top_k
100, 60 s each. Record searches/s, p50/p95, `embed_visual_ms`, `visual_ms`, C240 CPU, `md127`. Stop
if p95 > 5 s or if live searches slow down. M1 runs again after each fix of §3.

## 3. Fixes for the query embedding (in order of effort)

| # | Fix | Where | Expected | Cost / risk |
|---|---|---|---|---|
| E1 | `def embed_query` (not `async`): FastAPI then runs it in its thread pool, so 2–4 queries embed at once in one process; set the torch threads per call | sidecar code, a rebuild of `pdf-rag-colpali` | 2–3× if CPU-bound threads scale (measure) | small; the same model in memory |
| E2 | 2–4 sidecar replicas on the C240 CPU, each with a share of the 96 CPUs, behind a balancer (as the old big-dumb pool) | compose | about linear with replicas | about 8 GB of memory per replica (4B model); check the free memory first (about 12 GB free in the tests) |
| E3 | A query embedding cache (same query text → the same vectors) | server-search or sidecar | high for repeated public queries | small |
| E4 | The query embedding on a GPU (the query-embed GPU plan: BC-250, fallback A2) | hardware | about 20–50 ms per query → 20+ searches/s | hardware + setup time |

Recommendation: E1 + E3 now (code, small), M1 again; E4 for 4/s with margin. E2 only if the memory
allows it.

## 4. Worker changes

| Item | v2 | v3 | Why |
|---|---|---|---|
| Slots | 20 | 40 | at 4 searches/s + up to 16 new pages/s + 4 overlays/s, about 24 jobs run at once |
| `POLL_LIMIT` | 10 | 50 | 10 per poll limits the claims to about 10/s |
| Poll interval | 1 s ± 20 % | 1 s, but poll again at once when the last poll was full and a slot is free | claims follow the load |

## 5. The hot queue counter `a#queue`

Every job changes the one item `a#queue` twice in a transaction (submit +1, finish −1). At 4 searches/s
+ 4 overlays/s + up to 16 new pages/s that is up to 48 transactional updates a second on one item.
DynamoDB cancels concurrent transactions on one item (`TransactionConflict`); the tests already saw it
at about 2 jobs/s. The submit gives up after 3 tries (503 `busy`); the finish after 8.

**Rev 4: deferred.** The build keeps one counter and adds a log line for each conflict retry (submit
and finish), so the v3 test measures the rate. Reason: the reconcile step (it corrects a lost
decrement) would need the shard of each job, and the dispatch index has the keys only. The retries
already held at the v2 test load (0 failures after the `finish()` fix). Shard if the v3 test shows
final conflicts (`"final":true`) or more than about 5 % of the jobs with a retry.

The shard design for later: **8 shards** `a#queue#0` … `a#queue#7`. The submit picks a random shard and checks the
shard's cap (16 each, 128 in total; §7); the job item records its shard; the finish decrements
that shard. The conflicts fall by about 8×. A full shard → try one other shard, then 503 `busy`.
The heartbeat and `/api/health` sum the shards. This is a code change in `aws.py` and `jobs.py`
(the Lambda and the worker), with tests, and a worker reinstall. The cap: 128 in total (16 per shard), for the search burst of §7.

Also: a log line for each conflict retry (submit and finish), so the test shows the rate.

## 6. The Lambda side

| Item | Value |
|---|---|
| Search hold, real | p50 about 2.1 s end to end (T2), so 4/s holds about **8–9 Lambdas** |
| Search hold, worst | `WAIT_S` 8 + 1 = 9 s, so 4/s holds **36** |
| `MAX_HELD_LAMBDAS` | **750** (the user). A design ceiling for Σ (burst + rate × H), not a reservation. |
| Account pool | 1,000, shared with roman on demand. Σ of §7 is 667 only during a full burst; in normal use pdf-rag holds a few, so roman keeps most of the pool. A full burst leaves roman at least 333. |

## 7. Proposed v3 route limits: large bursts, rates sized to the home side

The user: "that's a sustained load, and at that point it's worth switching to EC2 at that point, but
this allows us to scale burstiness much better without being pinned at 40". So v3 gives **large
bursts** (a spike from a public post is served at once) and **rates that the home side can carry**.
A sustained load is the signal for an always-on API path (§10), not for more Lambdas.

| Route | v2 burst / rate | **v3 burst / rate** | H (s) | B + R·H |
|---|---|---|---|---|
| `POST /api/search` | 3 / 0.4 | **100 / 2** (rate → 4 after the embedding fix, §3) | 9 | 118 (136 at 4/s) |
| `GET /api/page/{doc_id}/{page}` | 8 / 4 | **200 / 16** | 3 | 248 |
| `GET /api/overlay/{request_id}/{doc_id}/{page}` | 2 / 0.5 | **40 / 4** | 3 | 52 |
| `GET /api/jobs/{id}` | 5 / 5 | **200 / 40** | 0.25 | 210 |
| `GET /api/health` | 2 / 1 | **20 / 5** | 0.25 | 21.25 |
| **Σ held** | 38.6 | | | **649 (667 at search 4/s) ≤ 750** |

- **Search burst 100:** 100 searches start at once. The home side then works through them at about
  2/s (about 50 s for all, so most get 202 and poll). The queue cap must hold such a burst: **128**
  (8 shards × 16, §5), not 60. A job older than 120 s does not run (`deadline_expired`), so a burst
  above about 2/s × 100 s is not useful before the embedding fix.
- **Search rate 2/s now, 4/s after §3:** the rate is the sustained home capacity (M1 confirms it).
- **Page burst 200 / rate 16:** most page requests are 302s of existing copies (a few ms); a new copy
  takes about 0.3 s on one of 40 slots.
- **Jobs burst 200 / rate 40:** the polls of a search burst (each waiting search polls about once a
  second).
- The per-IP WAF limits stay (search 10/min per IP): one IP takes at most a small part of a burst.

## 8. Cost

Prices: Lambda arm \$0.0000133334 per GB-s (256 MB = 0.25 GB) and \$0.20 per M requests; HTTP API
\$1.00 per M; DynamoDB on demand \$0.625 per M WRU and \$0.125 per M RRU; S3 PUT \$5 per M, HEAD
\$0.40 per M, storage \$0.023 per GB-month; CloudWatch Logs \$0.50 per GB. A month = 2.592 M s.
One Lambda busy all month = \$8.64.

**Stated plainly: if traffic really holds 750 Lambdas all month, the Lambda time alone is about
\$6,480 a month** (all 1,000: about \$8,640), on the account that roman shares. Only the alarms (§9)
and the user's action stop that; there is no reservation and no automatic stop. The v3 throttles
allow Σ 649 only for a burst; the rates allow about 89 busy at most when they are used all the time.

| Scenario | Lambda | Requests (Lambda + HTTP API) | DynamoDB | S3 | Logs | CloudFront | **Total / month** |
|---|---|---|---|---|---|---|---|
| Expected, today's traffic (a few hundred searches a day) | < \$1 | < \$1 | < \$1 | < \$1 | < \$1 | Pro \$15 | **about \$16–20** |
| Busy, 10,000 searches a day, with bursts | about \$3 | about \$2 | about \$5 | about \$2 | about \$1 | Pro \$15 | **about \$28** |
| The v3 rates used all month (search 2/s, page 16/s, overlay 4/s, jobs 40/s, health 5/s; every request holds its full H) | 2·9 + 16·3 + 4·3 + 40·0.25 + 5·0.25 = 89 busy → **\$770** | 67/s → 174 M → \$35 + \$174 | about \$220 | log PUT 2/s → \$26; HEAD 16/s → \$17 | about \$45 | **Business \$200** | **about \$1,490** |
| 750 Lambdas busy all month | **\$6,480** | — | — | — | — | — | **> \$6,500** |

- **CloudFront:** the Pro plan allows 10 M requests a month (about 3.9 requests/s on average, all
  paths, `/map` and `/pages` included). Bursts are fine; a sustained rate above that for 2–3 months
  leads to slower delivery. The next tier is **Business, \$200 a month, 125 M requests**.
  WAF-blocked requests do not count.
- **The query log:** each search writes one record (about 15 KB, vectors included) with unlimited
  retention: 1 M searches a month = about 15 GB, +\$0.35 a month for each month kept.
- **Roman's unfiltered budgets:** at the full-use rate (about \$50 a day) roman's \$80 breaker would
  trip in under 2 days. Before v3, the user should decide again on excluding `project=pdf-rag` from
  roman's budgets (the earlier decision D6 accepted the Pro plan's \$15 only).

## 9. Alarms and budget, so they still warn early

| Alarm / budget | v2 | **v3** | Reason |
|---|---|---|---|
| A1 Lambda invocations in 1 h | > 5,000 | **> 50,000** (about 14/s for an hour) | normal public traffic is below 1,000/h; a burst of a few minutes stays below |
| A2 CloudFront requests in 1 h | > 20,000 | **> 30,000** | the Pro allowance is about 13,900/h on average |
| A3 Lambda executions at once (max, 5 min) | > 45 | **> 680** | just above Σ 667: an overrun of the throttles. 750 is the design ceiling, not the alarm. |
| A4 (new) sustained load: Lambda `Duration` sum in 1 h | — | **> 28,800 s** (8 Lambdas busy on average for an hour) | the EC2 trigger of §10; it does not fire on a burst of a few minutes |
| A5 (new, review) Lambda `Errors` in 5 min | — | **> 0** | an unhandled fault (the API answers its own errors as JSON) |
| A6 (new, review) worker silent: `pdf-rag-api/HeartbeatAgeS` max in 5 min | — | **> 90 s** | the API then answers 503 `home_offline`; no data (no traffic) is no alarm |
| Budget `pdf-rag-monthly` \$25 | actual 80 %, forecast 100 % | **+ actual 50 %** | the billing data comes up to 24 h late; A1–A6 are the early warning |

## 10. When to switch to EC2 (an always-on API path)

The API Lambda mostly waits (for its job, in a loop of DynamoDB reads). Lambda bills the whole wait;
an always-on server with an async framework holds hundreds of waits on one small instance.

| Path | Monthly cost |
|---|---|
| Lambda + HTTP API | \$8.64 × (average Lambdas busy) + \$1.20 × (M requests) |
| EC2: 2 × t4g.small (on demand, about \$12.30 each, 2 AZ) + an Application Load Balancer (about \$16.40 + LCU, about \$20) | **about \$45–60**, plus the setup and the operation (patching, deploys, health checks) |

```math
8.64\,n + 1.2\,r = 55 \;\Rightarrow\; n \approx 5 \text{ at } r = 10 \text{ M requests a month}
```

So EC2 becomes cheaper at about **5–8 Lambdas busy on average** (about \$45–70 a month of Lambda
and HTTP API cost). Below that, Lambda is cheaper and has no operation work.

**Trigger** (any one):
1. A4 fires (8 busy on average for 1 h) on 3 days in one week;
2. the Lambda + HTTP API cost in Cost Explorer is above **\$75** in a month;
3. the CloudFront requests stay above the Pro allowance (A2) for a week.

Then C writes an EC2 plan for the user (the user decides). The earlier "no EC2" decision was made for
the old Lambda limit of 10 and does not cover this case.

## 11. Tests (the freeze)

1. **M1** before and after each embedding fix (§2), off-peak, the user's word.
2. **Build:** cdk tests (Σ ≤ 750; each hold ≥ its wait; no reservation; alarms A1–A4); the shard
   counter tests (submit, finish, a full shard, the health sum); the worker poll test.
3. **Deploy** in an off-peak window the user chooses: the worker (reinstall), then the Api stack, then
   the Budget stack (alarms).
4. **Load test in the same window** (the user's word): the v2 T2–T9 at the v3 rates, plus a search
   test at 4/s for 60 s **only after M1 shows ≥ 4/s**. A staging stage does not isolate anything: it
   uses the same worker, sidecar, Qdrant and table.
5. Rollback: the Api stack from the commit before v3; the worker from the commit before v3.

## 12. Decisions for the user

| Id | Question | Recommendation |
|---|---|---|
| V1 | M1 (5 min of direct search load on the C240, off-peak) | yes |
| V2 | Embedding fixes: E1 + E3 now; E4 (GPU) for 4/s with margin | yes |
| V3 | The v3 throttles of §7 (large bursts; search 2/s, then 4/s after §3; Σ 667), `MAX_HELD_LAMBDAS` 750, queue cap 128 | yes, after the WAF rules are in Block |
| V4 | Sharded queue counter, worker poll and slots (§4, §5) | yes, before the v3 throttles |
| V5 | Alarms A1–A4 and the budget alerts of §9 | yes |
| V8 | The EC2 trigger of §10 | yes |
| V6 | Roman's budgets: exclude `project=pdf-rag` before v3 | yes (a change on roman's side, the user's call) |
| V7 | Accept the worst case: about \$1,490 a month at full v3 use; about \$6,500 a month at 750 busy Lambdas | the user's call |
