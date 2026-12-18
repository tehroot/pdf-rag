# Plan: public search API limits v2 (after the Lambda quota increase)

Status: PROPOSAL, 2026-12-16, revision 4 (coordinator review R1–R3; the user: no reservation, the 1,000 shared). No code change, no deploy.
Each step below needs the user's go.

The account Lambda limit `ConcurrentExecutions` is now 1,000 (Service Quotas `L-B99A9384`,
case closed; `get-account-settings`: 1,000, unreserved 1,000). The v1 limits (finding 16,
[docs/runs/p5-api/README.md](../runs/p5-api/README.md)) kept the routes at 7 Lambdas or less.
This plan sets the new limits from the parts that come after the Lambda, not from 1,000.

## 1. Where each limit attaches

```mermaid
graph LR
  V[Browser<br/>web client] -->|"(L5) pageSlots, start interval"| CF[CloudFront<br/>/api/*, /pages/*]
  CF --> GW[HTTP API<br/>$default stage]
  GW -->|"(L2) route throttle<br/>burst + rate per route"| FN[Lambda pdf-rag-api<br/>256 MB arm64]
  FN -->|"(L1) no reservation:<br/>shared on demand"| POOL[(Account pool<br/>1,000)]
  ROMAN[roman Lambdas<br/>breaker included] --> POOL
  FN -->|"(L3) waits: WAIT_S,<br/>PAGE_WAIT_S, OVERLAY_WAIT_S"| DDB[(DynamoDB pdf-rag-jobs<br/>quota + queue counters)]
  DDB -->|"(L4) hot item a#queue:<br/>TransactionConflict"| DDB
  W[C240 search worker<br/>SLOTS = 2] -->|poll 1 s| DDB
  W --> SS[server-search]
  W --> S3[(S3 pages/)]
  CF -. "(L0) alarm: CloudFront requests" .-> AL[SNS e-mail<br/>manual action]
  FN -. "(L0) alarm: Lambda invocations" .-> AL
```

| Tap | Component | Today (v1) | Proposed (v2) | What sets the value |
|---|---|---|---|---|
| L0 | Early alarms (new, required) | none; the budget e-mail only | **3 alarms, e-mail; deploy first** | detect abuse in 1 h (A1, A2) and a throttle overrun in 5 min (A3), §7 |
| L1 | Lambda concurrency | none reserved; account limit 10 | **none reserved**; the account's 1,000 shared with roman on demand | the user's decision; not a cost guard, §3 |
| L2 | Route throttles (`ROUTE_LIMITS`) | Σ 7.0 | **Σ 38.6 ≤ 40** | worker capacity and the hold times, §4; now the main cost guard |
| L3 | Broker waits | search 5 s, page 0 s, overlay 0 s | search **8 s**, page **2 s**, overlay **2 s** | fewer round trips; covers a cold start, §5 |
| L4 | Queue counter `a#queue` | conflict retry, then 503 `busy` | no change; measure | test T4 in §8 |
| L5 | Web client page pacing | 4 parallel, 1 start/s per tab (PR #41) | **6 parallel, 1 start every 500 ms per tab** | 2 users at once at the site page rate, §6 |

## 2. Measured facts

| Fact | Value | Source |
|---|---|---|
| Account limit, unreserved | 1,000, 1,000 | `get-account-settings`, 2026-12-16 |
| Reserved concurrency on any function in the account | none (pdf-rag-api and the 5 roman functions) | `get-function-concurrency` |
| pdf-rag-api, last 7 days | 625 invocations, 105 throttles (finding 16, before the fix), 0 errors, max concurrency 10 | CloudWatch `AWS/Lambda` |
| Route run times after v1 (warm, one user) | page 503: p50 72 ms, max 175 ms; page 302: p50 22 ms; overlay 202: 59 ms; jobs: 5 ms; health: 38 ms | route log line |
| Worker | 2 jobs at once (`SLOTS`), poll every 1 s ± 20 % | `worker.py` |
| Queue caps | 20 shared (member + anonymous), 10 owner reserve; a job older than 120 s does not run | `jobs.py`, `worker.py` |
| Log bytes per invocation | 612 B (382 KB / 625) | `AWS/Logs IncomingBytes` |
| Largest search result (top_k 100) | 81 KB JSON, 28 KB packed | A8 G1 |
| Page copies that can exist | 934,834 pages × 3 widths = 2.8 M | `dtic_archive` |

**Worker run time per job kind** (job items of the last day in `pdf-rag-jobs`, `finished − started`;
the queue column is `started − created` and includes a cold start, see below):

| Kind | n | Run p50 | Run p90 | Run max | Created → claim p50 / p90 / max |
|---|---|---|---|---|---|
| search top_k 100 | 7 | 1.70 s | 2.03 s | 2.03 s | 0.67 / 3.88 / 3.88 s |
| search top_k 5 | 7 | 1.32 s | 1.53 s | 1.53 s | 0.92 / 3.75 / 3.75 s |
| search top_k 8, 10 | 1, 1 | 1.42 s, 1.13 s | | | 3.50 s, 0.26 s |
| page | 110 | 0.27 s | 0.41 s | 0.75 s | 2.10 / 6.50 / 11.96 s (finding 16 time included) |
| overlay | 8 | 0.24 s | 0.39 s | 0.39 s | 0.73 / 3.06 / 3.06 s |

The `ClaimToDoneMs` p99 of 1.85 s (all kinds) agrees with these values. The worker does **not**
hold a slot for about 7 s for a top_k 100 search: the 7 samples ran 1.7–2.0 s.

**One request split into its parts:** B's v0.3.1 live check, 22:38 UTC, one anonymous search,
top_k 100, visual_depth 200, `request_id` `01a28101-8c5a-7594-af0a-a51142cc5692`. B measured
9.0 s to the first row.

```mermaid
graph LR
  A["22:38:12.06<br/>Lambda start (cold)<br/>job.created"] -->|"3.25 s<br/>first boto3 use"| B["≈15.30<br/>job written<br/>(Jobs metric)"]
  B -->|"0.53 s<br/>queue + poll"| C["15.83<br/>claimed<br/>(started)"]
  C -->|"1.71 s<br/>worker run"| D["17.53<br/>done<br/>(finished)"]
  D -->|"0.25 s<br/>wait loop step"| E["17.78<br/>200 to the caller<br/>(route line 5,724 ms)"]
  E -->|"0.2–3.9 s<br/>paced thumbnails"| F["≈21<br/>first row<br/>(pages 18.02, 20.42, 21.68)"]
```

| Part | Time | Source |
|---|---|---|
| Lambda cold start to the job write | 3.25 s | `job.created` (handler start) to the `Jobs` metric line; `Init Duration` 89 ms only |
| Queue and worker poll | 0.53 s | `started − Jobs` line |
| Worker run (server-search, top_k 100) | 1.71 s | `finished − started`; `ClaimToDoneMs` 1,705 |
| Last wait-loop step | 0.25 s | `WaitMs` 2,479 from the job write |
| Search route, total | 5,724 ms (billed 5,817 ms) | route log line, `REPORT` |
| Page requests after the answer | 302 at +0.24 s, +2.6 s, +3.9 s; later exactly 1.0 s apart | route log lines (all 302, 24–153 ms each) |

**Finding 17 (new): a cold Lambda takes about 3.2 s before its first DynamoDB call.** The cold
`GET /api/health` at the same time took 3,347 ms (warm: 45 ms). `Init Duration` was only 89 and
113 ms. The `Cloud` object (boto3 import, session, DynamoDB resource, S3 client) is made in the
first handler call (`api.cloud()`), not at init, and at 256 MB the Lambda has about 1/7 of a
vCPU. This cause is probable, not verified. With v2, more containers start (about 40 at the L2
rates, not 10), so more callers see a cold start. Options, each its own go after a measurement: (a) make the `Cloud`
object at module load; (b) 512 MB memory (2× CPU; the waits then cost 2× per second); (c) Lambda
SnapStart for Python (it has its own charges). This plan does not depend on the fix: `WAIT_S` 8
covers a cold start (§5).

## 3. Lambda concurrency (L1): no reservation, the 1,000 shared on demand

The user's decision (2026-12-16): "Can we just have them autoscale within 1000? Idk why we need to
dedicate a portion specifically, really". Thus `pdf-rag-api` gets **no** reserved concurrency.
pdf-rag and roman's Lambdas (the breaker included) take executions from the account's 1,000 as they
need them. There is no guarantee and no cap for either project. Earlier revisions proposed 50 and
then 750 / 250; both are now alternatives only (§9).

This is acceptable for these reasons:

| Reason | Value |
|---|---|
| The real need is far below 1,000 | the account peak in the last 7 days was 10 executions (both projects together) |
| L2 limits pdf-rag | the route throttles keep pdf-rag near Σ 38.6 executions (§4) |
| An overrun is visible | alarm A3: `ConcurrentExecutions` of `pdf-rag-api` > 45 (§7) |
| A Lambda throttle (5xx, finding 16) needs the full account | it occurs only when both projects together use 1,000 |

| Remaining risk | Effect | Response |
|---|---|---|
| A flood past the best-effort L2 (AWS: HTTP API throttles "are applied on a best-effort basis and should be thought of as targets rather than guaranteed request ceilings") | pdf-rag could take most of the 1,000 and block roman's Lambdas, the breaker included | A3 e-mail, then the emergency stop (§8, rollback step 3) |

The reverse case also exists: a roman flood could take the 1,000 and block pdf-rag. Roman's own
controls cover that; it is not in the scope of this plan.

**L1 is not a cost guard.** If all 1,000 executions run all month, the Lambda cost is
$1{,}000 \times 0.25\,\text{GB} \times 2{,}592{,}000\,\text{s} \times \$0.0000133334 \approx \$8{,}640$
(shared with roman). The cost guards are L2 (the route throttles) and L0 (the alarms, §7).

The design rule for L2 stays. `MAX_HELD_LAMBDAS` = 40 is a design constant:

```math
\sum_{r} \left(B_r + R_r \cdot H_r\right) \le 40
```

$B_r$ is the route burst, $R_r$ the route rate (requests/s) and $H_r$ the longest hold time of one
request (s). The value 40 keeps the hold times, the worker load (§4) and the cost (§7) at the
values of this plan.

The only time that a reservation is set is the emergency stop: `put-function-concurrency` 0. CDK
does not manage that value, so a CDK deploy does not remove it; `delete-function-concurrency`
removes it (§8).

## 4. Route limits (L2)

The limit comes from the C240 worker, not from the Lambda. The search size for the plan is the
largest common search, top_k 100 (§2), with a margin:

- Planning value: 2.5 s per top_k 100 search (measured max 2.03 s, + 25 %).
- Search capacity: 2 slots / 2.5 s = 0.8 searches/s. Half of it stays free for page copies, so
  the search rate is **0.4/s** (34,560 searches a day site-wide).
- Page-copy capacity: the other half, 1 slot / 0.3 s ≈ 3.3 new pages/s (page run p50 0.27 s).
  The page rate is **4/s**. Pages that exist in S3 (302) do not use the worker; for them 4/s is
  the site-wide rate of the result grid.

| Route | Burst B | Rate R (/s) | Hold H (s) | B + R·H | Hold reason |
|---|---|---|---|---|---|
| `POST /api/search` | 3 | 0.4 | 9 | 6.6 | `WAIT_S` 8 + 1 |
| `GET /api/page/{doc_id}/{page}` | 8 | 4 | 3 | 20.0 | `PAGE_WAIT_S` 2 + conflict retries 0.6 + margin |
| `GET /api/overlay/{request_id}/{doc_id}/{page}` | 2 | 0.5 | 3 | 3.5 | `OVERLAY_WAIT_S` 2 + 0.6 + margin |
| `GET /api/jobs/{id}` | 5 | 5 | 0.25 | 6.25 | one read (5 ms measured) |
| `GET /api/health` | 2 | 1 | 0.25 | 2.25 | four reads (38 ms warm) |
| **Sum** | | | | **38.6** | ≤ 40 = C − M |

**If the searches come faster than the worker can run them** (searches slower than 2.5 s, or new
pages at the full page rate at the same time), the queue cap limits the backlog, not the Lambda:

1. The queue grows to 20 shared jobs (about 20 × 2.5 s / 2 slots = 25 s of work).
2. Then each new submit fails at once with 503 `busy`, `Retry-After` 10. The Lambda holds for
   about 0.1 s only, so L1 and L2 do not change.
3. A search in the queue that is not done after `WAIT_S` gets 202 and the client polls
   `GET /api/jobs/{id}` (rate 5/s). A job older than 120 s does not run: `deadline_expired`.
4. The owner has a separate reserve of 10 jobs and is served first.

Thus a worker overrun gives slower answers and 503 `busy`, never 5xx, and it does not raise the
Lambda hold time above H.

Notes:

- Jobs 5/s: each open search or overlay polls once a second (`POLL_MS` 1000), so 5/s serves
  about 5 waits at the same time.
- The stage default (10/s, burst 20) applies to no route; no change.
- `MAX_HELD_LAMBDAS` = 40, a design constant (§3). The infra test keeps the check
  Σ ≤ `MAX_HELD_LAMBDAS` and asserts that the function has NO `ReservedConcurrentExecutions`.
- L4, the queue counter: at the full rates, about 5 submits/s and 5 worker decrements/s change
  the one item `a#queue`. The conflict retry (3 tries, 50–200 ms jitter) covers a part of it. I
  cannot calculate the conflict rate reliably; test T4 measures it. If `Refused{conflict}` is more
  than 1 % of the submits, the fix is a sharded queue counter (a code change, its own go).

## 5. Broker waits (L3)

End-to-end search time, empty queue: submit 0.1 s + claim ≤ 1.2 s (poll 1 s ± 20 %) + run ≤ 2.0 s
(top_k 100) + one wait step 0.2 s ≈ **3.5 s warm**. A cold Lambda adds about 3.2 s (finding 17):
**≈ 6.7 s cold**.

| Wait | v1 | v2 | Effect on the caller | Effect on the hold |
|---|---|---|---|---|
| `WAIT_S` (search) | 5 s | **8 s** | A top_k 100 search answers 200 in one request also on a cold Lambda (6.7 s). With 5 s, the cold case gives 202 + polls. A search behind a queue still gets 202 after 8 s. | H 6 → 9 s |
| `PAGE_WAIT_S` | 0 s | **2 s** | About 90 % of new pages answer 302 in one request (page p95 2.3 s, finding 16), not 503 + `Retry-After` 1 + a retry. The 503 path stays for the rest. | H 1 → 3 s |
| `OVERLAY_WAIT_S` | 0 s | **2 s** | The overlay answers 200 in one request (run p90 0.39 s + claim ≤ 1.2 s), not 202 + a poll. | H 1 → 3 s |
| Lambda timeout | 10 s | **12 s** | `WAIT_S` 8 + the 1.5 s guard of `wait()` + margin. The HTTP API limit is 30 s. | none |

A wait costs more Lambda time than a 503 and a retry, but the difference is small: a 2 s page
wait is $0.25 \times 2 \times \$0.0000133334 = \$0.0000067$. A retry costs about \$0.0000022
(Lambda, HTTP API and CloudFront requests). The wait gives a faster page; the cost is in §7.

## 6. Web client (L5), for worker B

Do this change only after the server change (§9 order). An old client with the new server is
slower but correct. A new client with the old server collects 429s.

A per-tab pace of 250 ms (4 starts/s) is the full site-wide page rate: one tab takes all of it,
and a second user at the same time gets 429s. The proposal is **500 ms (2 starts/s per tab)**:
two users at once share the 4/s without 429s; a third user gets some 429s and the retry
(`RETRY_DELAYS_MS`) of RetryImage.

| Constant | File | v1 (PR #41) | v2 | Reason |
|---|---|---|---|---|
| `PAGE_PARALLEL` | `web/src/api/pageSlots.ts` | 4 | **6** | a new page now holds up to 2 s (`PAGE_WAIT_S`): 2 starts/s × 2.3 s ≈ 5 in flight |
| `PAGE_START_INTERVAL_MS` | `web/src/api/pageSlots.ts` | 1000 | **500** | 2 starts/s per tab = half the site page rate (4/s, burst 8) |
| comment "about 1 request/s site-wide (burst 1)" | `pageSlots.ts` | — | "about 4 requests/s site-wide (burst 8); 2/s per tab leaves room for 2 users" | text only |
| `RETRY_DELAYS_MS`, `THROTTLE_RETRY_MS`, `POLL_MS` | — | no change | no change | the 429 and 503 paths stay |

**Grid time** (the time to the last page start, $(N-1) \times$ interval; pages that exist in S3,
302 in about 30 ms; a new page adds its copy time, about 0.5–2 s):

| Thumbnails N | 1000 ms (v1) | **500 ms (v2)** | 250 ms (one tab only) | 250 ms, 2 users at once |
|---|---|---|---|---|
| 5 (default top_k) | 4 s | **2 s** | 1 s | 1–2 s, some 429 + retry |
| 20 | 19 s | **9.5 s** | 4.75 s | about 10 s or more: 8 starts/s against 4/s, the excess gets 429 and waits ≥ 1 s |
| 100 (top_k 100) | 99 s | **49.5 s** | 24.75 s | about 50 s or more, many 429s |

For new pages the worker is the limit: about 3.3 copies/s with searches at their rate (§4). At
500 ms one user uses about 60 % of it, so 2 users at once with only new pages see some 503 + retry.

Name of the change for B: **web: page pacing for the v2 route limits (6 parallel, 500 ms)**.

## 7. Cost check

Prices (us-east-1, Pricing API): Lambda arm \$0.0000133334 per GB-s and \$0.20 per million
requests; HTTP API \$1 per million; DynamoDB on demand \$0.625 per million WRU and \$0.125 per
million RRU; CloudWatch Logs \$0.50 per GB; S3 PUT \$0.005 and GET \$0.0004 per 1,000; CloudWatch
alarm \$0.10 a month. No free tier is subtracted (the account is shared with roman).

**Worst case.** One abusive client keeps every route at its rate for 30 days, with many IPv6 /64
networks, so the daily quotas do not stop it. Each request takes the longest time that the code
permits (search 9 s, new page 3 s, overlay 3 s) or the measured time (cached page 0.1 s, jobs
and health 0.05 s). Search results are the 100-hit size. New pages stop at 2.8 M, because then
every page copy exists. The worst case assumes that L2 holds; L1 does not limit the cost if L2
overruns (see the table "Not bounded" and alarm A3).

| Item (per month) | Requests | Lambda | HTTP API | DynamoDB | Logs | S3 | Total |
|---|---|---|---|---|---|---|---|
| **v2 caps, worst** | 28.3 M | \$82.87 | \$28.25 | \$87.55 | \$14.13 | \$23.35 | **\$236** |
| v1 caps today, worst (same method) | 6.2 M | \$17.09 | \$6.22 | \$32.26 | \$3.11 | \$16.36 | **\$75** |
| **Expected (assumption: 300 searches a day)** | 0.12 M | \$0.30 | \$0.12 | \$0.48 | \$0.04 | \$0.26 | **\$1.20** |
| Worker, fixed (poll 1/s, heartbeat 30 s) | — | — | — | \$0.22 | — | — | \$0.22 |
| L0 alarms (3) | — | — | — | — | — | — | \$0.30 |

Expected case assumptions per search: 10 page requests (4 new, 6 cached), 0.5 overlays, 1 job
poll, 1 health call; search 3.5 s, new page 1.2 s. Today (measured) is far below it: 625
invocations in 7 days.

Worst case per route (v2): search \$31 Lambda + \$30 DynamoDB; new pages \$29 + \$23 (one time:
the corpus has 2.8 M copies); overlay \$13 + \$16; jobs \$5 + \$11; cached pages \$4 + \$6.

**Not bounded by these limits:**

| Cost | Why L1/L2 do not limit it | Size |
|---|---|---|
| Requests that the HTTP API refuses with 429 | a 429 is after the CloudFront request; AWS does not say clearly if a throttled HTTP API request is billed | about \$1 (CloudFront) + up to \$1 (HTTP API) per million |
| CloudFront data out for `/pages/*.png` | the 302 target is a public CloudFront path; it does not go through the API | \$0.085 per GB after the free 1 TB |
| S3 storage of the page copies | every new page copy stays (immutable, no expiry) | grows to the corpus size, then stops |
| Lambda time above L2 (a best-effort throttle overrun) | no reservation: the ceiling is the account's 1,000, shared with roman; only A3 shows it | \$8.64 a month for each execution that stays busy all month; about \$8,640 at all 1,000 |

**Budget coupling.** The pdf-rag budget is \$10 a month (e-mail at 80 % actual and 100 %
forecast); billing data lags up to 24 h. pdf-rag spend also counts in roman's `roman-sky-breaker`
budget (\$80, the whole account). Worst-case time to trip it with pdf-rag spend only:

```math
t_{\text{trip}} = \frac{\$80}{\text{worst cost per month}} \times 30\ \text{days}:\quad \text{v1} \approx 32\ \text{days},\quad \text{v2} \approx 10\ \text{days}
```

Roman's own spend counts in the same \$80, so the real time is shorter. If L2 overruns, the time
is shorter again: no reservation stops it, and A3 is the signal. The roman budget filter
proposal (with the user) removes the tagged part of this risk.

**L0, the early alarms (required for v2).** v2 raises the worst case from \$75 to \$236 a month,
the budget data comes up to 24 h late, and L1 (no reservation) is not a cost cap. Thus the alarms (or the roman budget filter) go live
**before** the v2 limits. The action stays manual.

| Alarm | Metric | Threshold | Expected value | Detects |
|---|---|---|---|---|
| A1 | `AWS/Lambda` `Invocations`, `pdf-rag-api`, Sum, 1 h | > 5,000 | about 170 an hour (300 searches a day) | abuse of the API; v2 worst is about 39,000 an hour |
| A2 | `AWS/CloudFront` `Requests`, the site distribution, Sum, 1 h | > 20,000 (revise after one week of real traffic) | not measured yet | 429 floods and `/pages/*.png` floods, which A1 does not see |
| A3 | `AWS/Lambda` `ConcurrentExecutions`, `pdf-rag-api`, Maximum, 5 min | > 45 | 1–3 (10 at the finding-16 peak) | the best-effort throttles (L2, Σ 38.6) overrun; nothing else stops it before the account's 1,000 |

- All three alarms send an e-mail through one SNS topic `pdf-rag-alarms` (tag `project=pdf-rag`).
- Place: the `pdf-rag-budget` stack. It already takes the address on the command line
  (`-c budgetEmail=...`), so no address goes into the public repository. The user confirms the
  SNS subscription e-mail once.
- A1, A2 and A3 are `treatMissingData: notBreaching`.
- Manual actions when an alarm comes: deploy the v1 limits (rollback step 1, §8), or the
  emergency stop (rollback step 3).
- With an action within about 12 h, the worst-case cost of one abuse event is about
  \$236 / 30 / 2 ≈ \$4.

## 8. Test (A8 style) and rollback

Run after the server deploy, with the user's go, from the Mac (anonymous key of one home
network; the owner sign-in for T7 only).

| Test | What it does | Pass |
|---|---|---|
| T0 alarms (before v2) | `describe-alarms` for A1, A2, A3; SNS subscription confirmed; `set-alarm-state` ALARM on A1 once | e-mail received; state goes back to OK |
| T1 no reservation | read `get-function-concurrency` (pdf-rag-api) and `get-account-settings` | no reservation; unreserved 1,000 |
| T2 search burst | 3 searches at once (top_k 100), then 0.4/s for 60 s (top_k 100) | all 200 or 202 → done; 0 × 5xx; warm p95 ≤ 4 s; `started − created` < 2 s on warm Lambdas |
| T3 cold search | the first search after 15 min without traffic | 200 (not 202) within `WAIT_S` 8 s |
| T4 page grid | 40 new pages from 2 clients with the v2 pacing (6 parallel, 500 ms) | every page 302, most in 1 request; 0 × 429; `Refused{conflict}` ≤ 1 % of submits; 0 × 500 |
| T5 overlay | 5 overlays of one search | 200 in 1 request for most |
| T6 overrun | page route at 8/s for 30 s (2 × the rate) | 429s; 0 × 5xx; Lambda `Throttles` 0; `ConcurrentExecutions` max ≤ 45 (A3 stays OK) |
| T7 owner | one owner search during T4 | 200; owner queue not blocked |
| T8 hold times | route log query: `filter req = "api" \| stats pct(ms, 99), max(ms) by route` | each p99 ≤ H of §4 |
| T9 metrics | `ConcurrentExecutions` max, `Throttles`, `Errors`, ERROR log lines in the test window | max ≤ 40; 0; 0; 0 |

**Rollback**, each step its own go:

1. Server: deploy the `pdf-rag-api` stack from the commit that is live before v2 (now `b5f7d9d`).
   This restores the v1 route limits and waits. No reservation is involved.
2. Web: B releases the earlier tag (PR #41 pacing).
3. Emergency stop without a deploy: `aws lambda put-function-concurrency --function-name
   pdf-rag-api --reserved-concurrent-executions 0`. All API calls then fail with 5xx; the
   site and `/pages/` stay up; roman keeps the 1,000. A CDK deploy does not remove this value.
   To start the API again: `aws lambda delete-function-concurrency --function-name pdf-rag-api`.
4. The alarms stay in all cases; they do not change the API.

## 9. Order and decisions

```mermaid
graph TD
  D1{User: no reservation, rates of section 4,<br/>waits 8 / 2 / 2 s?} --> C0[C: alarm code in the budget stack]
  C0 --> G0[cdk diff to the user, go]
  G0 --> T0[T0: alarm e-mail received]
  T0 --> C1[C: limits code<br/>api-stack.ts, stacks.test.ts, openapi text]
  C1 --> R1[PR, review, merge]
  R1 --> G1[cdk diff to the user, go]
  G1 --> T1[Tests T1-T9]
  T1 -->|pass| B1[B: web pacing 6 / 500 ms and release]
  T1 -->|fail| RB[Rollback step 1]
  RF[Roman budget filter<br/>roman session, user's go] -. "may replace T0 as the gate" .-> C1
```

| Decision | Recommended | Alternative |
|---|---|---|
| Reserved concurrency | none: the 1,000 shared on demand (the user, 2026-12-16) | 750 pdf-rag / 250 roman (guarantees for both); 50 (a hard cost cap of \$432 a month) |
| Route limits | §4 (Σ 38.6) | if \$236 worst is too high: search and overlay 0.25/s → \$195; also page 2/s → \$179. Page 2/s alone saves about \$16 (new pages stop at 2.8 M, so the page rate is a small part) |
| Waits | 8 / 2 / 2 s | keep 5 / 0 / 0 s (lower hold, more round trips, 202 on every cold search) |
| Web pace | 6 parallel, 500 ms | 250 ms (faster for one user; 429s with 2 users) |
| Early alarms | required, deployed first | the roman budget filter first (it removes only the tagged part; the alarm still detects in 1 h) |
| Cold start (finding 17) | measure, then (a) module-level client | (b) 512 MB, (c) SnapStart |
| Worker `SLOTS` 2 → more | not in this plan | the next limit to raise after the Qdrant capacity work |

The files that change at the go: `infra/lib/budget-stack.ts` and its test (the alarms);
`infra/lib/api-stack.ts` (`ROUTE_LIMITS`, `MAX_HELD_LAMBDAS`, the
timeout, the three wait variables); `infra/test/stacks.test.ts`; the wait and 503 text in
`openapi/search-v1.yaml`; a v2 row and finding 17 in `docs/runs/p5-api/README.md`.
