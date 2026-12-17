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

## Step 2: the limits code (2026-12-17, code; the deploy waits for the user's word)

The user: "ok limits v2 next yes" (before the search-terms work).

| File | Change |
|---|---|
| `infra/lib/api-stack.ts` | `ROUTE_LIMITS` v2 (search 3/0.4/9, page 8/4/3, overlay 2/0.5/3, jobs 5/5/0.25, health 2/1/0.25; Σ 38.6), `MAX_HELD_LAMBDAS` 40, timeout 12 s, `WAIT_S` 8, `PAGE_WAIT_S` 2, `OVERLAY_WAIT_S` 2; no reservation |
| `infra/test/stacks.test.ts` | Σ ≤ 40 (= 38.6), each hold time covers its wait, timeout ≥ `WAIT_S` + 1.5 s, no `ReservedConcurrentExecutions` |
| `openapi/search-v1.yaml` | the broker wait text (8 s / 2 s / 2 s) |

Template diff against the live `pdf-rag-api` (template only: NoEcho parameters): adds 0,
modifies 2 (the Lambda environment + timeout; the stage `RouteSettings`), replacements 0,
removes 0. The Lambda code does not change.

Next: the Api change set (`cdk deploy Api --exclusively --no-execute`), the user's execute, then
the tests T1–T9 of plan §8, then B's web pacing (6 parallel, 500 ms).
Rollback: the Api stack from `6f04c55` (v1 limits; the live v1 code since `7223e57`).

## Open

- Step 2 deploy and tests (above). Then worker B: web pacing 6 / 500 ms.
- A2 threshold: review after one week of traffic (plan §7).
