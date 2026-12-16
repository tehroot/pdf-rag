# Run: P5 step 5c, public search API, search worker and tiers (code)

Branch `infra/p5-api` (from `main` at a5e2cb0). Started 2026-12-16 by worker C.
Plan: `docs/plans/public-search-v2.md` (on `design/corpus-map-heatmap` at 2bc588a) §2, §3, §4.
Model: tehroot/roman_imagery_pipeline (`docs/cloud-design.md`, `infra/README.md` §3,
`src/roman_pipeline/cloud/{jobs,aws,api,worker}.py`, `infra/template.yaml`), read only.
**Code only: no AWS, DNS, GitHub or host write in this step. Deploy after 5b, each step with
the user's go.** Reference: [infra/README.md](../../../infra/README.md) "Public search API".

## Overview

```mermaid
flowchart LR
  B[browser] --> CF["CloudFront dtic.…"]
  CF -- "/api/*" --> L["Lambda pdf-rag-api<br/>origin check → token → tier → checks<br/>→ heartbeat → one transaction → wait 12 s"]
  L --> T[("pdf-rag-jobs<br/>jobs · quota · queue · heartbeat")]
  W["search-worker (C240)"] -- "poll o → m → a, claim (fenced)" --> T
  W --> SS["server-search 127.0.0.1:8085"]
  W -- "pages/, log/" --> S3[(site bucket)]
  CF -- "/pages/*" --> S3
```

## What is new

| Part | Files | From roman |
|---|---|---|
| job format, tiers, codes, anonymous key, UUIDv7 job ids | `cloud/src/pdfrag_cloud/jobs.py` | `cloud/jobs.py` |
| table = queue: submit transaction, poll, claim, fenced renew / requeue / finish, heartbeat, counter reconcile | `cloud/src/pdfrag_cloud/aws.py` | `cloud/aws.py` |
| Lambda: routes, tiers, quota, queue cap, 12 s wait, 200 / 202 / 302 | `cloud/src/pdfrag_cloud/api.py` | `cloud/api.py` |
| RS256 token check in the standard library | `cloud/src/pdfrag_cloud/jwt.py` | new (roman uses the HTTP API JWT authorizer) |
| request checks from the contract | `cloud/src/pdfrag_cloud/schema.py`, `request_schemas.json`, `cloud/tools/build_schemas.py` | new |
| home worker | `cloud/src/pdfrag_cloud/worker.py`, `deploy/search-worker/` | `cloud/worker.py`, `deploy/cloud-worker/` |
| stacks | `infra/lib/api-stack.ts` (new), `dashboard-stack.ts` (new), `site-stack.ts`, `owner-auth-stack.ts` | `infra/template.yaml` |
| execution policy part 3, boundary | `infra/bootstrap/exec-policy.yaml` | roman's WorkerPolicy, ApiPolicy |
| contract: codes `unauthorized`, `quota_exceeded` (`limit`, `reset_at`), `home_offline`; broker statuses | `openapi/search-v1.yaml` (draft 4), `ContractTest.java` (`x-broker-only`) | — |
| CI | `ci.yml`: `cloud` in the Python matrix | — |

## Decisions (coordinator, 2026-12-16)

| # | Decision |
|---|---|
| Q-a | The contract's GET paths for page and overlay; POST only for search. `/api/page`: 302 to `/pages/{doc}/{page}/{w}.png` when it exists; else a page job, wait up to 12 s, then 302, or 503 + Retry-After 2 |
| Q-b | Codes `unauthorized` (401), `quota_exceeded` (429, `limit`, `reset_at`), `home_offline` (503) in the contract, owned by worker C; `busy` stays for the queue cap |
| Q-c | Members + anonymous share 20 queued or running jobs; the owner has a reserve of 10 above that |
| Q-d | `OriginSecret`, `AnonKeySecret`: NoEcho parameters (roman) |
| review 1 | Strict RS256 (alg, kid with one refresh, exact PKCS#1 v1.5, iss, token_use, client_id, exp/nbf/iat with skew); tests with tokens signed by `cryptography` |
| review 2 | The queue slot is released on every final state (done, error, max attempts, expired); the worker's heartbeat reconciles a leaked counter |
| review 4 | The origin header is checked on every route, `/api/health` included |

## Changes against the plan text

1. **Dashboard in its own stack `pdf-rag-dashboard`.** It needs the distribution id, and
   `pdf-rag-site` already depends on `pdf-rag-api` (the `/api/*` origin): a dashboard in
   `pdf-rag-api` would be a dependency cycle.
2. **No HTTP API access log.** It needs account-wide CloudWatch Logs delivery and
   resource-policy rights (`logs:PutResourcePolicy` on `*`), which could change roman's
   settings on the shared account. The Lambda log and the metrics cover the traffic view.
3. **The worker drops a job older than 120 s** (`deadline_expired`) without running it:
   the caller has gone, and a long outage must not run a backlog of stale searches.
4. **`server-search` 503 or no answer → the job goes back to the queue** after 2 s, with no
   attempt penalty; any other error code ends the job with that code.
5. **The overlay route returns 202 `{job_id}`** when the overlay is not ready within 12 s
   (web/ then polls `GET /api/jobs/{id}`), as search does.

## Findings

1. **roman's HTTP API has no `project` tag** (only the CloudFormation tags of `roman-sky`), as
   roman's distribution. The execution policy protects it by ARN: stack 0 parameter
   `ProtectedApiArns` (the API and `<api>/*`), given at deploy time, not committed.
2. **The S3 object deny of the execution policy covered every bucket** (`Resource: "*"`). A
   Lambda deploy reads its code from the CDK staging bucket with the execution role, so the
   deny now covers `pdf-rag-*` buckets only, and `ReadCdkAssets` allows the staging bucket.
3. **`apigateway:TagResource` does not exist** (Access Analyzer): API Gateway tags go through
   `PUT`/`DELETE` on `/tags/*`.
4. **The contract test required the Java `ErrorCode` enum to equal the contract enum.** The
   three broker codes are never sent by `server-search`, so the contract marks them
   `x-broker-only` and the test removes that list before it compares.

## Validation (local, 2026-12-16)

| Check | Result |
|---|---|
| `cloud` pytest (moto DynamoDB + S3, fake server-search) | 67 passed: JWT 21, schema 16, API 16, worker 14 |
| full `mvn test` (all Java modules) | pass |
| actionlint, zizmor (all workflows) | 0 findings |
| `infra` jest | 25 passed (new: job table, Lambda, routes and throttles, worker user, Lambda role, `/api/*` origin and policies, `/pages/*`, SPA exclusions, query-log lifecycle, members group, dashboard) |
| `cdk synth` (7 stacks) | pass; Lambda bundle = `pdfrag_cloud` without `worker.py`, plus `request_schemas.json`; no custom resource |
| `server-search` `ContractTest` | pass |
| `cfn-lint` `exec-policy.yaml` | 0 findings |
| IAM Access Analyzer: boundary, `pdf-rag-cfn-exec`, `-edge`, `-api` | 0 findings |
| policy sizes (6,144 limit) | 2,325 / 4,833 / 3,505 / 2,870 |

## Deploy A1–A6 (user's go 2026-12-16, before 5b: find the IAM gaps early)

| Step | Result |
|---|---|
| A1 | stack 0 UPDATE_COMPLETE: 4 policies, parameters `ProtectedDistributionArns`, `ProtectedApiArns` (roman's, read at run time) |
| A2 | bootstrap: the execution role has `pdf-rag-cfn-exec`, `-edge`, `-api` |
| A3 | OwnerAuth: groups `owner`, `members`; the owner user still in `owner` |
| A4 | 3 tries (findings 5–7); then `pdf-rag-api` CREATE_COMPLETE: HTTP API `pdf-rag-api`, table `pdf-rag-jobs`, Lambda `pdf-rag-api`, user `pdf-rag-search-worker`. Direct `execute-api` calls without the origin header: 403; with it: health 200 "offline", search 503 `home_offline`, nothing queued |
| A5 | Site UPDATE_COMPLETE. Through `dtic.…`: `/api/health` 200 (offline, tier anonymous: the viewer address arrives), search 503 `home_offline`, unknown `/api/` route JSON 404 (no SPA), bad token 401, missing `/pages/` 403, `/map/current.json` 200, security headers on API answers |
| A6 | dashboard `pdf-rag-api` |

Findings of the deploy:

5. **CDK `--parameters` takes the STACK NAME as the prefix** (`pdf-rag-api:OriginSecret`), not
   the construct id (`Api:`): the first A4 run stopped before CloudFormation ("parameters are
   missing a value"). With `--exclusively`, no prefix.
6. **CloudFormation checks `apigateway:TagResource` on the HTTP API stage**, an action that
   IAM Access Analyzer reports as not existing. The API statement is now `apigateway:*` on
   `/apis`, `/apis/*`, `/tags/*`; roman's API keeps an explicit deny of everything except GET
   (`NotAction: apigateway:GET`).
7. **The stage's RouteSettings need the routes first**: the stage now depends on the 5 routes.
   Each failed create left the RETAIN table `pdf-rag-jobs` (DELETE_SKIPPED, empty, deletion
   protection on): checked empty (0 items) and deleted before each retry.
8. The two secrets were generated into a mode-600 scratch file for A4/A5 and deleted after A5;
   CloudFormation keeps them (NoEcho) for later deploys.

## Steps that need the user's go (A7, A8 after 5b)

`export AWS_PROFILE=pdf-rag AWS_REGION=us-east-1`. Values in angle brackets are read at run
time and never committed.

| Step | Effect | Command |
|---|---|---|
| A1 | stack 0: new policy `pdf-rag-cfn-exec-api`; edge policy + cache/origin-request policies; boundary + Lambda/worker rights; S3 deny scope | `aws cloudformation deploy --stack-name pdf-rag-cdk-exec --template-file infra/bootstrap/exec-policy.yaml --capabilities CAPABILITY_NAMED_IAM --tags project=pdf-rag --parameter-overrides ProtectedDistributionArns=<roman distribution ARN> ProtectedApiArns=<roman API ARN>,<roman API ARN>/*` |
| A2 | the execution role gets 3 policies | `npx cdk bootstrap ... --cloudformation-execution-policies <cfn-exec>,<cfn-exec-edge>,<cfn-exec-api> ...` (as before, 3 ARNs) |
| A3 | Cognito group `members` | `npx cdk diff --method template OwnerAuth`, `npx cdk deploy OwnerAuth --exclusively` |
| A4 | table, Lambda, HTTP API, worker user | `npx cdk deploy Api --exclusively --parameters OriginSecret=<hex> --parameters AnonKeySecret=<hex>` (done) |
| A5 | `/api/*`, `/pages/*`, policies, lifecycle, SPA exclusions | `npx cdk deploy Site --exclusively --parameters OriginSecret=<the same hex>` (done) |
| A6 | dashboard | `npx cdk deploy Dashboard --exclusively` |
| A7 | worker key + env file + service on the C240 | infra/README.md "Search worker on the C240" |
| A8 | gate (plan §6, 5c) | owner and anonymous searches on dtic.…; 429 and 503 paths; worker stopped → 503 `home_offline` |
