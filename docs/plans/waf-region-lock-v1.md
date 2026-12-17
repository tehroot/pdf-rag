# Plan: region lock for dtic (roman's geo rules) and the CloudFront Pro plan

Status: PLAN, rev 4 (2026-12-17; rev 4 = 2 changes found in the build: the `/api/*` cache policy
and the CSP of the 403; rev 2 = the coordinator's 5 review items: sources, header
insertion, function cost, D6 roman's breaker, D4 budget check; rev 3 = the user's decisions,
§10). The region lock comes before the limits v2 code (the user, 2026-12-17). Nothing is built or deployed. Each build, commit and deploy
step needs the user's go.

The user's decisions:

- "I want the same region locking rules that roman has applied here."
- Option B: the dtic distribution goes on the CloudFront flat-rate **Pro** plan, as roman's
  distribution does. The WAF web ACL is then part of the plan price.

## 1. Components

```mermaid
graph LR
  V[viewer] --> CF[CloudFront dtic distribution<br/>Pro plan]
  CF -->|"tap 1: WAF ACL pdf-rag-site<br/>(new, CLOUDFRONT scope)"| W{geo rules}
  W -->|blocked| B403[403 + pdf-rag-region body]
  W -->|allowed| BEH[behaviors]
  BEH -->|default, /map/*, /pages/*| S3[(S3 site bucket, OAC)]
  BEH -->|/api/*| APIGW[HTTP API + Lambda]
  BEH -->|"tap 2: viewer-response function<br/>pdf-rag-site-headers (new)"| V
  V2[viewer] --> COG[Cognito hosted UI<br/>auth.dtic]
  COG -->|"tap 3 (decision D2): REGIONAL ACL<br/>pdf-rag-cognito"| W2{geo rules}
  PLAN[Pro subscription] -.covers.-> CF
  PLAN -.covers.-> W
```

All dtic traffic, `/api/*` included, goes through the dtic distribution. API Gateway refuses a
request without `X-Origin-Verify`. One CLOUDFRONT ACL therefore covers the site and the API.
The Cognito hosted UI (`auth.dtic…`) is a separate CloudFront that Cognito owns. Only a REGIONAL
ACL on the user pool covers it (tap 3).

## 2. What changes, and why

| Item | Today | New | Phase |
|---|---|---|---|
| Security headers (HSTS, nosniff, frame DENY, referrer, CSP, noindex) | custom response headers policy `pdf-rag-site-headers` | viewer-response CloudFront Function `pdf-rag-site-headers` on all 4 behaviors (roman's method) | P1 |
| `/api/*` cache policy | custom `pdf-rag-api` (Authorization in the key, TTL 0–1 s) | managed `Managed-CachingDisabled` (rev 4; see below) | P1 |
| `/api/*` origin request policy | custom `pdf-rag-api` (CloudFront-Viewer-Address, Content-Type, Accept; no Host) | managed `Managed-AllViewerExceptHostHeader` (roman's `/api/*`) | P1 |

Rev 4 (found in the build, 2026-12-17): roman's `/api/*` cache policy `Managed-Amplify-DefaultNoCookies`
has `Host` in its cache key, and a cache policy sends its key headers to the origin. Roman's HTTP
API has a custom domain with roman's name, so the viewer Host works there. The dtic API has no
custom domain: execute-api needs its own Host. dtic therefore uses `Managed-CachingDisabled` +
`Managed-AllViewerExceptHostHeader`, the pair that AWS documents for API Gateway origins ("If
caching is turned off, then you can use AllViewer and AllViewerExceptHostHeader origin request
policies to forward an authorization header";
https://repost.aws/knowledge-center/cloudfront-authorization-header). Nothing is cached on
`/api/*` (before: at most 1 s).
| exec role (stack 0) | no WAF rights | wafv2 rights on `pdf-rag-*` ACLs only | P2 |
| WAF ACL | none | `pdf-rag-site`, CLOUDFRONT scope, roman's 3 geo rules | P3 |
| Pricing | pay-as-you-go | Pro plan (the user subscribes and approves) | P4 |
| Cognito ACL | none | decision D2 | P5 |

Why P1 is necessary: the AWS tier table puts custom cache policies, custom origin request
policies and custom response headers policies in the Business tier and above. Roman's
distribution uses none of them (read 2026-12-16: managed policies only, headers from two
viewer-response functions). dtic uses all three today.

Sources (read 2026-12-16):

- the feature table and the usage allowances:
  https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html
  ("Custom caching rules", "Custom origin request rules" and "Custom response header rules" are
  Business and Premium only);
- the prices: https://aws.amazon.com/cloudfront/pricing/ and https://aws.amazon.com/waf/pricing/;
- edge functions and error codes:
  https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/edge-function-restrictions-all.html
  ("CloudFront doesn't invoke edge functions for viewer response events when the origin returns
  HTTP status code 400 or higher").

### 2.1 "Header insertion" (a Pro feature) is not a replacement for the headers function

The feature table describes it as "Add custom HTTP headers to requests that pass WAF inspection".
It is the WAF custom request handling of an Allow or Count action
(https://docs.aws.amazon.com/waf/latest/developerguide/customizing-the-incoming-request.html):

| Property | Header insertion | What dtic needs |
|---|---|---|
| Direction | request, to the origin | response, to the viewer |
| Header names | WAF adds the prefix `x-amzn-waf-` to each name | `strict-transport-security`, `content-security-policy`, … |
| Result | the origin sees `x-amzn-waf-<name>` | the browser must see the standard names |

It cannot set the 6 security headers. The viewer-response function stays. The 4xx/5xx gap (T1-3)
stays too, with one part closed: a WAF Block action with a custom response can add response
headers (any name except `content-type`;
https://docs.aws.amazon.com/waf/latest/developerguide/customizing-the-response-for-blocked-requests.html).
P3 therefore puts the 6 security headers on the custom 403 of the 2 Block rules. Rev 4: a WAF
custom header value is at most 255 characters (the CloudFormation schema of `CustomHTTPHeaderValue`)
and the site CSP is 295, so the 403 gets a stricter CSP for a plain-text page:
`default-src 'none'; frame-ancestors 'none'` (`BLOCK_PAGE_CSP`). The quota is 10 headers per custom
response. CheckCapacity of the 3 rules: 8 WCU (2026-12-17). The 4xx
and 5xx from S3 and from the API still have no security headers.

### 2.2 The cost of the CloudFront Functions

The feature table, row "Serverless edge compute": "unlike CloudFront Functions, Lambda@Edge
invocations are billed on a pay-as-you-go basis". On Pro, the function invocations are part of
the plan price. Before P4 (P1 to P3 run on pay-as-you-go), an invocation costs $0.10 per million.
Each request runs at most 2 functions (the SPA function on viewer request of the default
behavior, the headers function on viewer response):

```math
C_{\text{fn}} \le 2 \times \frac{N_{\text{req}}}{10^{6}} \times \$0.10
```

At 1 M requests per month that is at most $0.20; today's traffic is far below 1 M.

## 3. The rules (a copy of roman's, read 2026-12-16)

| Priority | Name | Statement | Action |
|---|---|---|---|
| 10 | `pdf-rag-block-countries` | GeoMatch CN HK MO CU IR KP RU VE BY | Block, 403, body `pdf-rag-region` |
| 11 | `pdf-rag-label-ukraine` | GeoMatch UA | Count |
| 12 | `pdf-rag-block-regions` | OR of LabelMatch `awswaf:clientip:geo:region:` UA-43, UA-40, UA-14, UA-09, UA-23, UA-65 | Block, 403, body `pdf-rag-region` |

- Body `pdf-rag-region`: TEXT_PLAIN "This service is not available in your region." (roman's text).
- Default action Allow. Each rule and the ACL: CloudWatch metrics on, sampled requests on,
  metric names `pdf-rag-*`.
- Rule 11 is not strictly necessary: a geo match rule adds the country and region labels to
  every request that it inspects, also when it does not match. Rule 10 therefore labels all
  requests. The plan keeps rule 11 for parity with roman. Under the Pro plan a rule has no
  separate price (Pro allows 25 rules).
- The country and region lists are one exported constant in `infra/lib/config.ts`. A test
  compares the ACL with it. A later change to roman's lists does not copy itself: the T-check
  in §7 compares the two live ACLs.
- Roman's other rules are NOT in this plan. They are options for later:
  3 AWS managed groups in Count, `rp-site-rate` (6,000 / 5 min / IP), `rp-api-rate`
  (300 / 5 min / IP on `/api/`), `rp-public-rate`, `rp-anonymizers`
  (AWSManagedRulesAnonymousIpList on `/api/` and `/members/`), 2 emergency Count rules.

## 4. Phases

```mermaid
stateDiagram-v2
  [*] --> L0: alarms (already planned, stack 0 + Budget)
  L0 --> P1: Site deploy (function + managed policies)
  P1 --> T1: header and API checks
  T1 --> P2: stack 0 deploy (wafv2 rights)
  P2 --> P3: Site deploy (ACL attached, pay-as-you-go for hours)
  P3 --> T3: WAF checks
  T3 --> D6: user decision on roman's breaker
  D6 --> P4: user subscribes dtic to Pro and approves
  P4 --> T4: plan check
  T4 --> P5: Cognito ACL (only if D2 = yes)
  T1 --> R1: fail: redeploy Site from the previous commit
  T3 --> R3: fail: remove webAclId, redeploy Site
```

Rev 4, deploy order: the build puts P1 and P3 in the same SiteStack change. The order is
therefore P2 (stack 0) first, then ONE Site deploy (P1 + P3), then T1 and T3. Before P4 a rollback
of that deploy is one Site deploy from the previous commit (no plan, so the ACL can go).

### P1: the site without custom policies (code: SiteStack)

1. A new CloudFront Function `pdf-rag-site-headers` (JS 2.0, viewer response). It sets
   `strict-transport-security` (max-age 31536000; includeSubDomains), `x-content-type-options`
   nosniff, `x-frame-options` DENY, `referrer-policy` strict-origin-when-cross-origin,
   `content-security-policy` = `siteCsp(REGION, authDomain)` (built at synth time) and,
   if `noindex`, `x-robots-tag` "noindex, nofollow". The values are the same as the policy now.
2. Attach it as viewer response on the default behavior, `/map/*`, `/pages/*` and `/api/*`.
   The SPA function stays the viewer-request function of the default behavior.
3. `/api/*`: `CachePolicy.fromCachePolicyId(..., <Managed-Amplify-DefaultNoCookies id>)` and
   `OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER`.
4. Remove the 3 custom policies from the stack. CloudFormation deletes them after the
   distribution stops using them (the same update).

Known differences (check them in T1):

| Difference | Effect | Check |
|---|---|---|
| A viewer-response function does not run when the origin returns 400 or more (CloudFront rule for edge functions). A response headers policy adds headers to those responses too. | 403/404 from S3 and 4xx/5xx from the API get no security headers. The bodies are JSON or plain text, not pages. Roman has the same behavior. | T1-3 |
| `AllViewerExceptHostHeader` sends all viewer headers and cookies to the API (now: 3 headers). | The Lambda ignores cookies. `X-Origin-Verify` comes from the origin custom header; a viewer header with the same name is replaced by CloudFront (verify in T1-5). | T1-4, T1-5 |
| `Amplify-DefaultNoCookies` cache key and TTL differ from the custom policy. | The API answers `no-store`; check that two users never get the same cached answer. | T1-6 |

### P2: stack 0, the wafv2 rights

New statements in the policy `pdf-rag-cfn-exec-edge` (CloudFront is the edge). **The Description of
the managed policy stays the same** (PR #47: IAM cannot update it; CloudFormation would replace the
policy, and the replacement fails on the fixed name). If the policy grows past 6,144 characters, a
new 4th managed policy `pdf-rag-cfn-exec-waf` gets the statements instead.

| Sid | Actions (from the CloudFormation handler schemas, read 2026-12-16) | Resource |
|---|---|---|
| `WafAclPdfRag` | wafv2:CreateWebACL, GetWebACL, UpdateWebACL, DeleteWebACL, TagResource, UntagResource, ListTagsForResource | `arn:${Partition}:wafv2:us-east-1:${Account}:global/webacl/pdf-rag-*/*` and `.../regional/webacl/pdf-rag-*/*` |
| `WafList` | wafv2:ListWebACLs, payments:GetConnectedAccount | `*` (no resource-level control) |
| `WafCognitoAssoc` (only if D2 = yes) | wafv2:AssociateWebACL, DisassociateWebACL, GetWebACLForResource; cognito-idp:AssociateWebACL, DisassociateWebACL, GetWebACLForResource | the pdf-rag ACL ARN pattern; the user pool ARN by the `project=pdf-rag` tag condition |

No right on roman's ACLs: the `pdf-rag-*` name pattern excludes `CreatedByCloudFront-*` and
`roman-sky-*`. Access Analyzer validate-policy and cfn-lint 1.63.0 run before the commit.

### P3: the ACL (code: SiteStack)

- `wafv2.CfnWebACL` `pdf-rag-site`, Scope CLOUDFRONT (the stack is in us-east-1, as required),
  the 3 rules of §3, the custom body, tag `project=pdf-rag`.
- The custom 403 of the 2 Block rules also has `ResponseHeaders`: the same 6 security headers
  as the headers function (§2.1). One constant in `infra/lib/config.ts` feeds both.
- `Distribution.webAclId` = the ACL ARN.
- From this deploy until P4, the ACL is pay-as-you-go: $5/month + $1/rule/month, prorated by
  the hour, + $0.60 per million requests. For 1 day that is about $0.27.

### P4: the Pro plan (the user)

The plan requires a WAF ACL on the distribution (P3 first). The user subscribes the dtic
distribution to Pro in the CloudFront console (or with `AWS::PricingPlanManager::Subscription`;
a paid tier then waits in `PENDING_APPROVAL` until `ApprovePaidSubscription`). Recommendation:
the console, by the user, because it is a billing commitment. The CDK code does not manage the
subscription. A note in `infra/README.md` records it.

Checks before the subscription: 1 apex domain per plan (`vampirevampirevampire.com` is also
roman's apex; each plan is separate, so this is expected to be accepted, not verified), no
unsupported features (dtic has no real-time logs, no OAI, no legacy cache settings, no custom
rule groups after P1).

### P5: Cognito (decision D2)

A REGIONAL ACL `pdf-rag-cognito` with the same 3 rules, associated with the user pool
`pdf-rag-owner` (`CfnWebACLAssociation` in OwnerAuthStack). Roman has this
(`roman-sky-cognito`). It covers the hosted UI and the public Cognito API. A custom body shows
only on a page load; a form post gets a default 403. **The Pro plan does not cover it**: it is
pay-as-you-go.

## 5. Cost

| Item | Until 2027-01-31 | From 2027-02-01 |
|---|---|---|
| Pro plan (CloudFront + the site ACL + its rules and requests + log ingestion) | $15/month (AWS price page; confirm at the subscription) | $15/month |
| The site ACL on pay-as-you-go, for comparison | $8/month + $0.60/M requests | about $7.30/month + $0.60/M requests |
| Cognito ACL (D2, pay-as-you-go only) | $8/month + $0.60/M requests | about $7.30/month + $0.60/M requests |
| CloudFront usage today (pay-as-you-go) | cents per month | — |

At today's traffic, Pro costs more than a pay-as-you-go ACL ($15 against about $8). The gain is
the cap: with Pro there is no CloudFront or WAF overage, also in a request flood, and blocked
requests do not count toward the 10 M allowance. This is the reason roman moved to Pro.

Budget effects:

- `pdf-rag-monthly` is $10. Pro alone is $15. Raise it to $25 (or $35 with D2) in the Budget
  deploy: `-c budgetUsd=25` (D4).
- It is not verified that the tag filter (`user:project$pdf-rag`) sees the subscription charge.
  The subscription is not a tagged resource in the stack, and the charge can appear without the
  tag. Check after the first charge (P4 + 1 to 2 days, the billing data is up to 24 h late):
  1. Cost Explorer, the current month, service "CloudFront", group by tag `project`.
  2. If the plan charge is in `project$pdf-rag`, the budget sees it: no action.
  3. If the plan charge is in "No tag key", add a second budget `pdf-rag-cloudfront-plan` in
     the BudgetStack: COST, MONTHLY, filter by the service Amazon CloudFront, limit $20, the same
     e-mail notifications. The service filter also sees roman's CloudFront cost, so the limit
     must include roman's CloudFront share (read it in Cost Explorer before the deploy). This
     is a new go.
- Roman's budgets (`roman-sky-monthly` $60, `roman-sky-breaker` $80) have no filter. The Pro cost
  counts toward them. The breaker sets roman's WAF rule `rp-emergency-api` to Block at $80
  (roman's `/api/*` then answers 503). This is decision D6, before P4 (§10).

The fixed monthly pdf-rag cost that counts toward roman's breaker:

| Case | Fixed cost | Share of the $80 breaker |
|---|---|---|
| Pro only | $15 | 19 % |
| Pro + Cognito ACL (D2), until 2027-01-31 | $23 | 29 % |
| Pro + Cognito ACL (D2), from 2027-02-01 | about $22.30 | 28 % |

The variable pdf-rag cost (Lambda, DynamoDB, logs; plan api-limits-v2: expected about $1.40,
worst case $236 per month) comes on top.

## 6. Tests (cdk assertions, `infra/test/stacks.test.ts`)

- The Site template has no `AWS::CloudFront::ResponseHeadersPolicy`, no
  `AWS::CloudFront::CachePolicy` and no `AWS::CloudFront::OriginRequestPolicy`.
- `/api/*` uses the two managed policy ids.
- Each behavior has the headers function on viewer response; its code contains the CSP from
  `siteCsp()` and the 5 other headers; the default behavior keeps the SPA function.
- One `AWS::WAFv2::WebACL`: Name `pdf-rag-site`, Scope CLOUDFRONT, default Allow, 3 rules equal
  to the §3 constants (priority, codes, labels, action, body key), the custom body text,
  metrics on; the custom 403 of both Block rules has the 6 security headers, equal to the
  headers function values.
- The distribution `WebACLId` is the ACL ARN (`Fn::GetAtt`).
- Stack 0 (a YAML test or the existing render script): the new statements only name `pdf-rag-*`
  ACL ARNs; the Description of each managed policy equals the live text.
- D2 = yes: a REGIONAL ACL and one association with the user pool ARN.

## 7. Checks after each deploy

| Id | After | Check | Pass |
|---|---|---|---|
| T1-1 | P1 | `curl -sI` on `/`, `/index.html`, `/map/<file>`, `/pages/<file>`, `/api/health` before and after; compare the 6 headers | same values on 2xx/3xx |
| T1-2 | P1 | the site in a browser (B's check): 0 CSP and 0 console errors, sign-in works | as before |
| T1-3 | P1 | a 404 on `/map/x` and a 4xx on `/api/` | record which headers are absent (expected: the security headers) |
| T1-4 | P1 | owner search with a JWT; anonymous search; `/api/page` 302 | 200/202/302 as before |
| T1-5 | P1 | a request with a false `X-Origin-Verify` header from the viewer | refused (403 from the API), as before |
| T1-6 | P1 | two anonymous requests from 2 addresses; the route log line shows 2 viewer addresses | the anonymous key and the per-IP limits use the real viewer address |
| T3-0 | P3 | `aws wafv2 check-capacity` on the synthesized rules before the deploy; the synth accepts the 6 custom response headers | within the limits |
| T3-1 | P3 | `get-web-acl` on both ACLs: compare the 3 rules field by field with roman's | equal, except names and body key |
| T3-2 | P3 | `get-sampled-requests` for `pdf-rag-block-countries` after some traffic | own requests carry `awswaf:clientip:geo:country:US` and a `geo:region:US-…` label, action ALLOW |
| T3-3 | P3 | geo self-test: a temporary rule `pdf-rag-geo-selftest`, GeoMatch US, **Count**, 10 min, then removed (2 deploys) | its CloudWatch `CountedRequests` > 0 after a curl. This proves the geo match on this ACL without a block. |
| T3-4 | P3 | a real block from a blocked region | optional: only with a VPN exit in a listed country or region, by the user. Roman's live blocks use the same statements. |
| T4-1 | P4 | the CloudFront console shows Pro on dtic; T1-1 and T1-4 again | the plan is active, the site works |

A geo block cannot be tested from here: the test client is in the US. T3-3 tests the geo engine
with Count; T3-1 shows that the rule content equals roman's.

## 8. Rollback

| Phase | Rollback |
|---|---|
| P1 | redeploy the Site stack from the commit before P1 (the custom policies come back). |
| P3, before P4 | remove `webAclId` and the ACL from SiteStack and deploy. |
| P4 and later | the plan requires the ACL: it cannot be detached on the plan. Fast action: set the 2 Block rules to Count (one deploy) — the ACL stays. Full: cancel the plan (it ends at the end of the billing period), then remove the ACL. |
| P5 | remove the association and the ACL, deploy OwnerAuth. |

## 9. Rules for this work

- Read roman's resources only. Never attach to, change or delete roman's ACLs, functions,
  distribution or plan.
- No account id, ACL id, distribution id or e-mail in the repo. The ACL ARN comes from
  `Fn::GetAtt` at deploy time.
- Each Site deploy: `cdk diff` first, the user's go in worker C's window.

## 10. Decisions for the user

The user's answers (2026-12-17):

| Id | Decision |
|---|---|
| D1 | Keep rule 11 (parity with roman). |
| D2 | Later: the Cognito ACL (P5) is a separate step, not in this build. |
| D3 | The user subscribes in the console after T3. |
| D4 | $25, deployed 2026-12-17 with L0 (`pdf-rag-monthly` = $25). The §5 tag check stays. |
| D5 | Done: L0 is live (T0 passed 2026-12-17). Then the region lock, before the limits v2 code. |
| D6 | (b) Accept the smaller margin: P4 does not wait for a change to roman's budgets. |

The questions as asked:

| Id | Question | Recommendation |
|---|---|---|
| D1 | Keep rule 11 (UA Count) for parity? | Yes. Under Pro it costs nothing. |
| D2 | Cognito REGIONAL ACL (P5)? | Later, as a separate step. The pool has no self sign-up and requires MFA, and only invited users sign in. It is pay-as-you-go ($8/month until 2027-01-31, then about $7.30). Roman has it. |
| D3 | Pro subscription: console (user) or CloudFormation? | Console, by the user. |
| D4 | Budget `pdf-rag-monthly`: $25 (or $35 with D2)? And if the tag filter does not see the plan charge (§5 check), a second budget by the service CloudFront? | $25, in the L0 Budget deploy; the second budget only if the check fails. |
| D5 | Order: L0 alarms first, then P1? | Yes. L0 is ready and waits only for the go. |
| D6 | Roman's unfiltered $80 breaker sees the $15 (or $23) fixed pdf-rag cost. (a) First exclude `project=pdf-rag` from `roman-sky-breaker` and `roman-sky-monthly` (a change on roman's side: roman's repo and deploy, never by worker C), then P4. (b) Accept the smaller margin for roman and do P4 now. | (a), because a pdf-rag cost can then never trip roman's breaker. P1 to P3 do not depend on D6; only P4 waits for it. |
