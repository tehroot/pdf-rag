# Run: region lock on dtic (roman's geo rules) and the CloudFront Pro plan

Plan: [docs/plans/waf-region-lock-v1.md](../../plans/waf-region-lock-v1.md) rev 4. Worker C,
2026-12-17 (UTC). Each AWS write ran on the user's word in worker C's window.
PRs: #50 (plan), #51 (code), #52 (logical id fix).

## Overview

```mermaid
flowchart LR
  V[viewer] --> CF["CloudFront dtic.…<br/>Pro plan (P4)"]
  CF -->|"WAF ACL pdf-rag-site (P3)<br/>3 geo rules"| W{geo}
  W -->|blocked| B["403 + roman's text<br/>+ security headers"]
  W -->|allowed| BEH[behaviors]
  BEH -->|"/, /map/*, /pages/*"| S3[(site bucket)]
  BEH -->|"/api/* (P1)<br/>CachingDisabled + AllViewerExceptHostHeader"| API[HTTP API + Lambda]
  BEH -->|"viewer response (P1)<br/>Function pdf-rag-site-headers"| V
  E0["stack 0 edge policy (P2)<br/>WafAclPdfRag, WafList"] -.rights.-> CF
```

## What changed, and the effect

| Phase | Change | Effect on users and data |
|---|---|---|
| P2 | stack 0 `pdf-rag-cdk-exec`: policy `pdf-rag-cfn-exec-edge` gets `WafAclPdfRag` (wafv2 on `global/webacl/pdf-rag-*/*` only) and `WafList` | none (rights of the CloudFormation role only) |
| P1 | the security headers move from a response headers policy to a viewer-response CloudFront Function; `/api/*` uses `Managed-CachingDisabled` + `Managed-AllViewerExceptHostHeader`; the 3 custom policies are deleted | the same 6 headers on 2xx/3xx; **no security headers on 4xx/5xx** (CloudFront does not run viewer-response functions then); `/api/*` is not cached (before: at most 1 s) and not compressed by CloudFront |
| P3 | WAF ACL `pdf-rag-site` (CLOUDFRONT scope) on the distribution | requests from CN HK MO CU IR KP RU VE BY and from the regions UA-43, UA-40, UA-14, UA-09, UA-23, UA-65 get 403 "This service is not available in your region." |
| P4 | the user subscribed the dtic distribution to CloudFront Pro (console) | $15/month flat for CloudFront + WAF; the ACL cannot be detached while the plan is active |

No change to the bucket, the API stack, the job table or the query log.

## Steps

| Time (UTC) | Step | Command (values that identify the account are not shown) | Result |
|---|---|---|---|
| 04:13 | P2 change set | `aws cloudformation create-change-set --stack-name pdf-rag-cdk-exec … --parameters ParameterKey=ProtectedDistributionArns,UsePreviousValue=true ParameterKey=ProtectedApiArns,UsePreviousValue=true --capabilities CAPABILITY_NAMED_IAM` | 1 change: `CfnExecEdge` Modify `PolicyDocument`, Replacement False |
| 04:15 | P2 execute (user: "execute") | `aws cloudformation execute-change-set …` | UPDATE_COMPLETE; edge policy v8 |
| — | Site diff | `cdk diff Site --exclusively` | template-only diff (`MissingParameters: OriginSecret`: diff does not reuse a NoEcho value). It showed the fault of PR #51: the new Function had the logical id of the removed response headers policy. Fixed in PR #52 before any deploy. |
| 04:2x | Site change set | `cdk deploy Site --exclusively --no-execute --change-set-name pdf-rag-waf-site-p1p3` (previous parameters) | Distribution Modify, Replacement False; Function + WebACL Add; 3 custom policies Remove; CDKMetadata Modify |
| 04:28:49 | Site execute (user: "execute") | `aws cloudformation execute-change-set --stack-name pdf-rag-site --change-set-name pdf-rag-waf-site-p1p3` | UPDATE_COMPLETE, 0 failed events; distribution Deployed |
| 04:32 | P4 (user, console) | CloudFront → distribution → pricing plan Pro | `aws pricing-plan-manager list-subscriptions`: `PRO`, `ACTIVE`, resources = the dtic distribution + `pdf-rag-site` |

## Checks

| Id | Check | Result |
|---|---|---|
| T1-1 | `curl -sI` on `/`, `/index.html`, `/api/health`, `/map/current.json`, before and after (order ignored) | the 6 headers are equal |
| T1-2 | browser: sign in, owner search (the user, reported through the coordinator) | "signed in and ran searches, works". A console / CSP check was not reported. |
| T1-3 | `/map/does-not-exist` (403 from S3) | 6 headers before, 0 after (expected) |
| T1-4 | `/api/health` with `Authorization: Bearer not.a.token` | 401 `unauthorized`: the header reaches the Lambda (an anonymous 200 would mean it does not) |
| T1-4b | anonymous `/api/health` | 200, tier anonymous |
| T1-5 | `/api/health` with a false viewer `X-Origin-Verify` | 200: CloudFront replaces it with the origin custom header |
| T1-6 | the anonymous key uses `CloudFront-Viewer-Address` | document proof only: the header is a "viewer location header" (AWS, adding-cloudfront-headers), and the policy includes "all device type and viewer location headers". A live test (about 5 anonymous searches over IPv4 + 5 over IPv6, expect exactly 2 anonymous keys) runs only on the user's word. |
| T3-0 | `aws wafv2 check-capacity` of the 3 rules | 8 WCU |
| T3-1 | the live rules against roman's CLOUDFRONT ACL (names, metric names, body key and the added headers ignored) | all 3 equal; body text equal |
| T3-2 | `get-sampled-requests` for the ACL default action | 10 requests (the T1 calls), all ALLOW |
| T3-3 | geo self-test (a temporary US Count rule) | not run: 2 more Site deploys; roman's identical rules block live traffic |
| T4 | T1-1, T1-4, T1-5 again on the Pro plan | all as above |

## Rollback (now that the plan is active)

1. Fast: set the 2 Block rules to Count (one Site deploy). The ACL stays.
2. Full: cancel the Pro plan (it ends at the end of the billing period), then a Site deploy
   from `52a3879` (the old policies, no ACL).

## Open

- The plan charge and the cost tag `project` (plan §5): check in Cost Explorer 1–2 days after
  04:32 UTC. If it shows as "No tag key", add a budget by the service CloudFront (new go).
- The Cognito ACL (decision D2): later.
- Roman's unfiltered budgets now see $15/month of fixed pdf-rag cost (decision D6: accepted).
