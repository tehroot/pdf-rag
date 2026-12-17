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

## Open

- Step 2 (the limits code: route limits Σ 38.6, waits 8/2/2 s, timeout 12 s; web pacing by
  worker B), after the user's go.
- A2 threshold: review after one week of traffic (plan §7).
