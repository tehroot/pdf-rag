# Run: API limits v2, step 1 (L0 alarms)

Plan: [docs/plans/api-limits-v2.md](../../plans/api-limits-v2.md) rev 4, §7 (L0). Worker C,
2026-12-17 (UTC). Each AWS write ran on the user's word in worker C's window.
PRs: #45 (code), #47 (fix: keep the managed policy Description). Step 2 (the limits code) has not
started; it needs a separate go.

## Overview

```mermaid
flowchart LR
  L["Lambda pdf-rag-api"] -->|Invocations, ConcurrentExecutions| A1["A1 pdf-rag-api-invocations<br/>> 5,000 / 1 h"]
  L --> A3["A3 pdf-rag-api-concurrency<br/>> 45 (max, 5 min)"]
  CF["CloudFront dtic"] -->|Requests| A2["A2 pdf-rag-cdn-requests<br/>> 20,000 / 1 h"]
  A1 & A2 & A3 -->|ALARM and OK| T["SNS pdf-rag-alarms"]
  T -->|e-mail| U[user]
  B["budget pdf-rag-monthly $25"] -->|e-mail| U
```

## What changed, and the effect

| Change | Effect |
|---|---|
| stack 0: policy `pdf-rag-cfn-exec-api` v3 gets `AlarmTopicPdfRag`, `AlarmTopicList`, `AlarmsPdfRag`, `AlarmsDescribe` (pdf-rag-* names only) | rights of the CloudFormation role only |
| Budget stack: topic `pdf-rag-alarms` + e-mail subscription, alarms A1–A3 (missing data = not breaching) | e-mail on an alarm and on the return to OK; the action is manual (plan §8) |
| budget `pdf-rag-monthly` $10 → $25 (decision D4 of the region-lock plan: the Pro plan is $15/month) | the budget e-mails at 80 % actual and 100 % forecast of $25 |

The API, the site and the data do not change.

## Steps

| Time (UTC) | Step | Result |
|---|---|---|
| — | read-only diff of the live stack 0 template | found that PR #45 changed the Description of `pdf-rag-cfn-exec-api`: IAM cannot update it, so CloudFormation would replace the policy and fail on the fixed name. Fixed in PR #47 before any deploy. |
| 03:48 | stack 0 change set (both protection parameters `UsePreviousValue`) | 1 change: `CfnExecApi` Modify `PolicyDocument`, Replacement False |
| 03:49 | execute (user: "execute") | UPDATE_COMPLETE; policy v3 |
| 03:5x | `cdk deploy Budget --exclusively -c budgetUsd=25 -c budgetEmail=<the live budget subscriber>` (user: "go budget 25"), guarded: deploy only if the diff is 5 adds + the budget amount, 0 removes | deployed |
| — | the user confirmed the SNS subscription | subscription ARN, not PendingConfirmation |
| 03:57:51 | T0: `aws cloudwatch set-alarm-state --alarm-name pdf-rag-api-invocations --state-value ALARM` (user: "go t0") | the user received the ALARM e-mail; back to OK at 03:58:40 by itself; SNS delivered 2, failed 0 |

Note: CDK makes the logical id of the e-mail subscription from the address. The id is in the
template in AWS and in the local `cdk.out` (git ignores it), never in the repository.

## Step 2: the limits code and its deploy (2026-12-17)

The user: "ok limits v2 next yes" (before the search-terms work). PR #55.

| File | Change |
|---|---|
| `infra/lib/api-stack.ts` | `ROUTE_LIMITS` v2 (search 3/0.4/9, page 8/4/3, overlay 2/0.5/3, jobs 5/5/0.25, health 2/1/0.25; Σ 38.6), `MAX_HELD_LAMBDAS` 40, timeout 12 s, `WAIT_S` 8, `PAGE_WAIT_S` 2, `OVERLAY_WAIT_S` 2; no reservation |
| `infra/test/stacks.test.ts` | Σ ≤ 40 (= 38.6), each hold time covers its wait, timeout ≥ `WAIT_S` + 1.5 s, no `ReservedConcurrentExecutions` |
| `openapi/search-v1.yaml` | the broker wait text (8 s / 2 s / 2 s) |

Deploy: change set `pdf-rag-limits-v2` (`cdk deploy Api --exclusively --no-execute`; the Lambda
`Environment` + `Timeout` and the stage `RouteSettings` direct, 6 dependents "Dynamic" re-reads of
the unchanged function ARN), executed on the user's word at 05:01:50 UTC. T1: no reservation;
account 1,000 / unreserved 1,000.

## Tests T2–T9, run 1 (05:04:49–05:07:08 UTC, the user: "go tests")

Script `t_v2.py` (anonymous, from the Mac): 27 top_k 100 searches (3 at once, then 0.4/s), 40 new
pages (w = 512) from 2 clients with the v2 pacing (6 parallel, 500 ms), 5 overlays, the page route
at 8/s for 30 s on pages that exist. T7: the user's owner search during the run.

| Test | Result | Pass |
|---|---|---|
| T2 | 26/27 × 200 in the first request, 0 × 429, **1 × 500**; p50 2.5 s, **p95 6.3 s** | ✗ |
| T4 | 37 × 302, **3 × 500**; 12/40 in 1 request | ✗ |
| T5 | 5/5 × 200 in 1 request, about 1 s | ✓ |
| T6 | 131 × 302, 100 × 429, 0 × 5xx; Lambda `Throttles` 0 | ✓ |
| T7 | the owner search ran | ✓ |
| T8 | search p99 6.9 s ≤ 9 s; **page p99 3.6 s (302) / 5.7 s (503) > H 3 s** | ✗ |
| T9 | `ConcurrentExecutions` max 15, `Throttles` 0, `Errors` 0, alarms OK | ✓ |

**Cause of the 4 × 500** (the C240 worker journal and the job table): the worker's `Cloud.finish()`
is one transaction [the job, the queue counter `a#queue`]. DynamoDB cancelled it with
`TransactionConflict` on the hot counter (plan risk L4). `finish()` had no conflict retry
(`submit()` has one), so the worker marked the computed job `internal`.

**Fix** (PR #59): `finish()` retries a conflict up to 8 times (jitter 0.05–0.2 s). A conflict writes
nothing, so a retry cannot release the slot twice; after a failed fence, `_finished_by()` tells an
earlier own write (lost answer) from another run. C240 update on the user's word ("go c240") at
05:16:47 UTC: the `pdfrag_cloud` wheel from main `2474b30` (sha256 `beeba2aa…`), `pip --no-deps
--force-reinstall` into the root-owned venv; dependencies, unit and env file unchanged.

## Tests, run 2 (after the worker fix; T3 after 15 min without traffic)

| Test | Result | Pass |
|---|---|---|
| T3 | cold top_k 100 search: 200 in the first request, 2.67 s, 100 hits | ✓ |
| T2 | 27/27 × 200 in the first request, 0 × 429; p50 2.24 s, p95 2.65 s | ✓ |
| T4 | 40/40 × 302, **0 × 500**; 13/40 in 1 request (max 6 requests, 20.7 s) | 0 × 500 ✓; "most in 1 request" ✗ |
| T5 | 5/5 × 200 in 1 request, about 1.1 s | ✓ |
| T6 | 132 × 302, 102 × 429, 0 × 5xx | ✓ |
| T8 | search p99 5.3 s ≤ 9 s; page p99 4.9 s (302) / 5.7 s (503) > 3 s | ✗ |
| T9 | max 12, `Throttles` 0, `Errors` 0, alarms OK | ✓ |

T4 "most in 1 request": 12 new pages at once (2 clients × 6) queue behind the 2 worker slots, so most
pages get 503 + a retry before the 302. No fault; the worker `SLOTS` are the next limit (plan §9).

## Finding 17: the cold start (measured, fixed)

Measured on the route log (the first request on each container against later ones, 2 h):

| Route | First request on a container | Later requests |
|---|---|---|
| health 200 | p50 3,487 ms | p50 49 ms |
| page 302 | p50 4,904 ms | p50 21 ms (max 2,221) |
| page 503 | p50 5,540 ms | p50 2,022 ms (max 2,221) |
| search 200 | p50 5,303 ms | p50 2,096 ms |

`REPORT` Init Duration was only about 110 ms. The cost was the boto3 import, the DynamoDB resource
and S3 client and the first TLS connection, in the first request. All the T8 values above H were
first requests; every warm page request was ≤ 2.2 s.

Fix (PR #60): `api.warm_in_init()` at import, only in a Lambda: it makes the client in the init
phase and makes no network call (the init phase has a 10 s limit; the client has the default 60 s
timeouts). Deployed with the search-terms step 4 (below) at 06:23:40 UTC. First cold start after it:
Init Duration 569 ms, first invoke 200 ms (health 197 ms). The cold total: about 3.6 s → about
0.77 s. One container so far; a full T8 under load is open.

## T8 under load after the cold-start fix (06:30:24 UTC, the user: "go t8")

The same load as run 2; the searches send `terms: "terms-v1"` (enforcement is on). 0 × 5xx.

| Test | Result | Pass |
|---|---|---|
| T8 | page p99 2.07 s (302) / 2.33 s (503) ≤ H 3 s; search p99 6.8 s ≤ 9 s; health p99 0.26 s | ✓ |
| cold starts | 10; Init p50 581 / max 797 ms; the first request on a container about +0.3 s against a warm one (health 72 vs 70 ms; page 503 2,318 vs 2,052 ms) | ✓ |
| T2 | 27/27 × 200 in the first request; p95 5.16 s > 4 s: 3 searches at once on 2 worker slots | ✗ |
| T4, T5, T6, T9 | 40/40 × 302 (12 in 1 request); 5/5; 132 × 302 / 102 × 429; max 12 at once, 0 throttles, 0 errors | ✓ |

## Worker slots (the user: "increase the worker slots", then "go 20")

The worker option `--slots` in the unit `ExecStart` (the code default stays 2). PRs #67 (4) and the
20-slot PR. Host steps: the unit installed, `daemon-reload`, restart (4 slots 06:37:02, 20 slots
06:42:41 UTC). The same load each time; the C240 sampled every 5 s (vmstat, iostat `md127`, zpool
iostat `tank`), the queue counter every 2 s, the run time per job from the job items.

| Measure | 2 slots (06:30) | 4 slots (06:37) | 20 slots (06:43) |
|---|---|---|---|
| T2 search p95 (rule ≤ 4 s) | 5.16 s | 3.14 s | 3.37 s |
| T4 new pages in 1 request | 12/40 | 29/40 | **40/40** |
| T4 slowest page | 16.3 s | 4.9 s | 4.0 s |
| page 503 `busy` | 52 | 11 | 0 |
| worker run, search p50 / p95 | 1.24 / 1.31 s | 1.25 / 1.33 s | 1.29 / 2.83 s |
| worker run, page p50 / p95 | 0.29 / 0.41 s | 0.32 / 0.43 s | 0.33 / 0.41 s |
| queue wait max (search / page) | 5.4 / 15.1 s | 1.2 / 4.3 s | 1.2 / 1.6 s |
| C240 CPU avg / max (96 CPUs) | — | 5 % / 20 % | 5.4 % / 32 % |
| `md127` max util; `a#queue` max | — | 2 %; 8 of 20 | 0 %; 5 of 20 |
| job errors / 5xx | 0 / 0 | 0 / 0 | 0 / 0 |

The v2 route bursts (search 3 + page 8 + overlay 2) can send about 13 jobs at once, so slots above
13 stay idle until the route limits rise. With 20 slots the page grid answers every new page in one
request. A search shares server-search with up to 12 page jobs, so its run p95 rises (1.33 → 2.83 s);
the user-side p95 does not change, because the queue wait falls. The queue limit 20 stays: with 20
slots every accepted job runs at once, and the 21st gets 503 `busy`. A conflict retry in `finish()`
is silent; the journal had 0 error lines. Rollback: `--slots 4`.

## Other deploys of the same night on these stacks

| Time (UTC) | Stack | Change | On the user's word | Check |
|---|---|---|---|---|
| 04:59:33 | `pdf-rag-site` | unlimited query log retention: no expiry; old versions expire only under `site/`, `map/`, `pages/` (PR #54) | "execute step 0" | lifecycle = 3 noncurrent rules + multipart clean-up |
| 05:12:54 | `pdf-rag-api` | search terms step 1: `TERMS_VERSIONS=terms-v1`, `TERMS_REQUIRED=false` (worker B's PR #57) | "execute" | no terms 200; terms-v1 200, the job records `terms`, `terms_source=request`; terms-v9 403; health `terms_accepted` null |
| 06:23:40 | `pdf-rag-api` | search terms step 4: `TERMS_REQUIRED=true` (PR #62) + finding 17 (PR #60) | "enforce A", then "execute" | no terms 403 `terms_required`; terms-v1 200; the owner: "worked after accepting terms as owner" |

A test of the CloudFront error cache for `/pages/` ("go cache test", 3 test objects, removed by
version id): the first request after the upload returned 200 in all 3 trials, so the 403 of a missing
page is not served from the edge cache. B's option B needs no `CustomErrorResponses`.

Rollback: limits v1 = the Api stack from `76afe68`; enforcement off = `TERMS_REQUIRED=false`.

## Open

- Route limits above v2: the worker (20 slots) and the C240 have room; the throttles are now the
  limit (a new plan and a new cost check first).
- A2 threshold: review after one week of traffic (plan §7).
