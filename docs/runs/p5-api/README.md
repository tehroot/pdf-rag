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
| A7b | 2026-12-16, from main 47e6875 (PR #8). `cdk diff`: one change, the Lambda code. `cdk deploy Api --exclusively` 21 s, UPDATE_COMPLETE; the NoEcho secrets kept their previous values. Lambda CodeSha256 `Bcu3IodtG+l4YLOkSVuoJv+Eer1hv/bmwA5oB3DDumI=`. Through dtic: health 200 "offline"; anonymous search with top_k 100 → 503 `home_offline` (the draft 6 schema accepts 100); top_k 101 → 400 `top_k_out_of_range`; `/map/current.json` 200 |
| A7 | 2026-12-16. Step 0: DynamoDB 200, S3 answers, `/healthz` ready (worker D's container, split on, map g1), Python 3.13.5, no earlier install. Wheel `pdfrag_cloud-0.1.0` from 47e6875 (sha256 `7f525ffc…`) + 7 hash-pinned wheels, `pip --no-index --require-hashes`; `systemd-analyze verify` clean. One access key (id ends `N37Z`), env file root:root 600 in a 700 directory; the temporary copies removed (Mac) and shredded (C240). Service active, `systemd-analyze security` 1.5 OK, MemoryPeak 49 MB, 3 tasks. Heartbeat `ready=true`; health "online". First public search through dtic: 200 in 2.85 s, fusion, confidence high, `visual_depth` 10, 5 hits, server-search 883 ms (visual embed 482 ms); the job item holds `result_gz` only; query log `log/anonymous/…` 15 KB |
| A8 | 2026-12-16, gate PASSED (G1–G7 and S8, details below). No deploy; the only write was one test user (G6), created and deleted with the user's go |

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

Findings of the A7 preparation (2026-12-16, code only):

9. **The heartbeat did not check server-search.** With the worker up and server-search down (the
   5b cutover, a Qdrant restart), the broker said "online" and took jobs; each job went back to
   the queue every 2 s until it expired after 120 s (`deadline_expired`), and the caller's quota
   was used. Now each heartbeat (30 s) reads `GET /healthz` (timeout 5 s) and writes `ready`; the
   Lambda counts a worker as online only when `ready` is not false. Any contract answer (200, or
   503 with ready=false) counts as "server-search runs": a 503 means the sidecar or the
   collection check failed, and search still works with `text_only_fallback` (coordinator
   review). Only 2 failed checks in a row (no connection, timeout, cut body, another status)
   give ready=false, so one slow check under load does not take the site offline; one good
   check resets it. Effect: server-search stopped → 503 `home_offline` after 30–60 s. The
   Lambda part needs an Api deploy (A7b).
10. **An answer that stopped in the body ended the job with `internal`.** `http.client.IncompleteRead`
    is not an `OSError`, so the worker treated it as a failed job. Now it is "unavailable": the job
    goes back to the queue with no attempt penalty, as for a 503 or a timeout.
11. **A 100-hit result (depth 5b) can be about 330 KB of JSON; the DynamoDB item limit is 400 KB.**
    User decision 2026-12-16 (option A): the worker writes the result gzip-compressed into the Binary
    attribute `result_gz` (no base64); the Lambda and `jobs.view()` decompress it and still read the
    old text attribute `result`. The worker writes the JSON as UTF-8 (`ensure_ascii=False`):
    non-ASCII text costs 2–3 bytes a character before gzip, not 6 (`\uXXXX`). Caps in the worker,
    over either one the job ends with `internal`:

    | Cap | Value | Reason |
    |---|---|---|
    | packed (`result_gz`) | 300,000 bytes | under the DynamoDB item limit of 400 KB, with room for the other attributes |
    | text | 4,000,000 bytes | under the Lambda response limit of 6 MB, with room for the headers |

    CloudFront already compresses `/api/*` answers to the browser. No IAM or infra change. The
    compression ratio on real 100-hit answers is measured after 5b (50 benchmark queries, its own go).
    **Deploy order (hard rule):** a Lambda without `result_text` reads only `result` and cannot read
    a `result_gz` item. Deploy A7b (the Lambda that reads both) before A7 (the worker that writes
    `result_gz`).

### A8 gate (2026-12-16)

| Check | Result |
|---|---|
| G1 top_k 100 | 200 in 2.65 s, 100 hits, `visual_depth` 200. The stored result is 81 KB of JSON and 28 KB packed (2.95×); the answer is byte-equal to the stored result |
| G2 page and overlay | 302 → `/pages/…/512.png` 200 (PNG 512 × 660, `immutable` cache); the second request gives 302 in 0.07 s; overlay 200 (a 40 × 31 grid) |
| G3 quota floor | 429 at 250 searches and at 10,000 pages, with `limit`, `reset_at` and `Retry-After`; the counters were set back to exactly 5 and 86 |
| G4 home offline | worker stopped: offline after 67 s, 503 `home_offline` with `Retry-After` 30; online again at once after the restart |
| G5 owner | access token in group `owner` (client `pdf-rag-web`); `/api/health` tier `owner`, limits 2,500 / 50,000; search 200 in 2.45 s (5 hits, fusion, confidence high); one query log under `log/account/` |
| S8 TOTP | the classic hosted UI (ManagedLoginVersion 1) showed the TOTP setup (QR code) at the first owner sign-in. A switch to managed login v2 is not necessary |
| G6 member | test user in group `members`: `/api/health` tier `member`, limits 500 / 20,000; search 200 in 2.61 s. The test user was deleted: `members` 0, `owner` 1, pool users 1 |
| G7 dashboard | all widgets have data (last hour): API 4xx 0, 5xx 0, latency p50 2.1 s / p95 5.6 s; jobs owner 2, member 1, anonymous 6; claim-to-done p50 368 ms / p95 1,447 ms; queue depth 0; heartbeat age ≤ 19.4 s; CloudFront 5xx 0 %; Lambda errors and throttles 0. Refused (24 h): quota 2, offline 6, unauthorized 1 |

Findings of A8:

12. **The owner's temporary password had expired.** The pool keeps a temporary password for 1 day
    (`TemporaryPasswordValidityDays`). The fix is `admin-create-user --message-action RESEND`
    (a new e-mail, status stays `FORCE_CHANGE_PASSWORD`). A new user must sign in within 1 day.
13. **Open item: the user record does not show the TOTP setup.** After the setup, `admin-get-user`
    gives `UserMFASettingList` null and `PreferredMfaSetting` null for both users. MFA is `ON`
    (required) for the pool. Confirm at the next owner sign-in that the login asks for the TOTP code.
14. **A role test must use a private window.** In a normal window, the hosted UI session cookie
    signed in the owner with no login page, and the G6 listener got an owner token. That token was
    deleted. The one test search with it counted as an owner search, so the owner counter of
    2026-12-16 is 2. The second try, in a private window, gave the member token.
15. **`queue_full` is not tested.** The queue never filled, so `Refused[queue_full]` has no data.
16. **Parallel page loads give 5xx (worker B's release check, 09:36–09:41 UTC).** A browser that
    loads many pages at the same time received 127 × 5xx from API Gateway (478 requests). Two causes:

    | Cause | Count | Kind |
    |---|---|---|
    | Lambda throttling: the account limit `ConcurrentExecutions` is **10** (Service Quotas `L-B99A9384`; the AWS default is 1,000). A page request holds one execution while it waits for the page copy, for up to `WAIT_S` = 12 s (`api.py:26`, wait at `api.py:255`) | 105 throttles | account limit |
    | `TransactionConflict`: parallel requests of one caller change the same quota counter and the shared queue counter. `Cloud.submit()` and `count_only()` re-raise the conflict, and the handler answers 500 `internal` | 17 | defect |
    | contract 503 `busy`, `Retry-After` 2 (the page wait ran out) | 2 | expected |

    Log text: `ERROR TransactionCanceledException: ... TransactWriteItems ... [TransactionConflict, TransactionConflict, None, None]`
    and `ERROR TransactionConflictException: ... UpdateItem operation: Transaction is ongoing for the item`.
    A conflict cannot become a 429: only `ConditionalCheckFailed` gives `quota_exceeded`.

    - The 10 executions are shared with roman's Lambdas, the breaker function included. No roman
      Lambda had throttles in this window, but one burst at the same time as a roman run can throttle it.
    - Reserved concurrency is not possible at an account limit of 10 (AWS keeps 10 unreserved).
    - The A8 checks G1–G4 ran at the same time and from the same home IP (one anonymous key). The 2 ×
      429 at 09:37:24 are the G3 checks. The `home_offline` answer at 09:38:42 is the G4 check. G4
      stopped the worker from 09:37:33 to 09:38:45, so B's page jobs in that time stayed in the queue.
    - CloudFront standard logs and API Gateway access logs are off, so the status of each URL is not known.

    Proposed, each one after the user's go: (a) a Lambda concurrency quota increase (AWS decides the
    value and the time); (b) route throttles on the three routes that wait: `POST /api/search`
    (`api.py:218`), `GET /api/page/{doc_id}/{page}` (`:255`) and `GET /api/overlay/...` (`:276`).
    A page-only throttle does not limit search (stage rate 10/s × up to 12 s). Rule until the quota
    increase: the most executions that the three routes can hold must stay at or below about 7, so 3
    stay free for roman:

    ```math
    \sum_{r \in \{\text{search},\,\text{page},\,\text{overlay}\}} \left(B_r + R_r \cdot W_r\right) \le 7
    ```

    $B_r$ is the route burst, $R_r$ the route rate (requests/s) and $W_r$ the longest wait (s). The
    exact values come with the `cdk diff`. API Gateway's own 429 body is
    `{"message":"Too Many Requests"}` without the contract error shape, so the web app must retry it
    and must not show it as "daily limit used"; (c) `PAGE_WAIT_S` 3 s for page and overlay (page wait
    p95 2.3 s), then 503 `busy`; (d) a retry with jitter on `TransactionConflict`, then 503 `busy`
    with `Retry-After` 1, never 500; (e) in the web app, at most about 4 parallel page requests.

## Steps that need the user's go (A1–A8 done, see above)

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
| A7 | worker user, venv, env file, service on the C240 | "Step A7 procedure" below |
| A7b | Api: the readiness check (finding 9) and the limit-0 fix in the live Lambda | `npx cdk diff --method template Api`, then `npx cdk deploy Api --exclusively` (the NoEcho parameters keep their previous values) |
| A8 | gate (plan §6, 5c) | owner and anonymous searches on dtic.…; 429 and 503 paths; worker stopped → 503 `home_offline` |

## Step A7 procedure (prepared 2026-12-16; runs after 5b, each block with the user's go)

```mermaid
flowchart LR
  subgraph Mac["Mac (operator, SSO profile pdf-rag)"]
    K["create-access-key<br/>→ mode-600 file"] --> E[env file]
    WH["uv build --wheel cloud<br/>pip download (hash-pinned)"]
  end
  subgraph C240["C240 10.40.0.167"]
    ENV["/etc/pdf-rag/search-worker.env<br/>root:root 0600"]
    V["/opt/pdf-rag-search-worker/.venv<br/>root-owned"]
    U["pdf-rag-search-worker.service<br/>User=pdf-rag-worker, sandbox"]
    SS["server-search 127.0.0.1:8085<br/>(worker D, 5b)"]
  end
  E -- scp, then install, shred --> ENV
  WH -- scp --> V
  ENV -- "read by systemd only" --> U
  V --> U
  U -- "/healthz each 30 s,<br/>/v1/search, page, overlay" --> SS
  U -- "HTTPS: DynamoDB, S3 us-east-1<br/>(roman's LAB egress rules)" --> AWS[(pdf-rag-jobs, site bucket)]
```

| Part | Value | Why |
|---|---|---|
| Unix user | `pdf-rag-worker` (system, no login, no home files) | as roman's `roman-worker`: no access to the user's or roman's files |
| code | `/opt/pdf-rag-search-worker/.venv`, root-owned | the worker cannot change its own code |
| dependencies | `deploy/search-worker/requirements.txt` (boto3 1.45.1 and 6 more, `--require-hashes`) | the exact reviewed versions; no build backend on the host (the wheel is built on the Mac) |
| env file | `/etc/pdf-rag/search-worker.env`, root:root 0600 | systemd reads it before it drops to `User=`; `InaccessiblePaths` hides it from the process |
| unit | `deploy/search-worker/pdf-rag-search-worker.service` | `MemoryHigh` 256M, `MemoryMax` 384M (roman's worker peaks at 122 MB), `TasksMax` 64, `Restart=on-failure` 30 s, roman's sandbox; `/srv`, `/tank`, roman's files hidden |
| egress | exists: DynamoDB us-east-1 (from the C240), S3 us-east-1 (from LAB) | roman's rules, read 2026-12-16; no firewall change |
| idle cost (estimate) | 3 index queries per poll, about 1 poll/s: about 7.8 M queries/month, $0.5–1/month on-demand | the empty queue is the normal state |

`J=root@10.30.0.1`, `H=markcardish@10.40.0.167`, `PW=~/.config/cisco-utils/c240.pw`. Values in
angle brackets are read at run time and never committed.

**0. Checks, read only.**

```bash
ssh -J $J $H 'curl -4 -s -o /dev/null -w "ddb %{http_code}\n" https://dynamodb.us-east-1.amazonaws.com/;
  curl -4 -s -o /dev/null -w "s3 %{http_code}\n" https://s3.amazonaws.com/;
  curl -s 127.0.0.1:8085/healthz; echo; python3 --version'
# expect: ddb 200, s3 any code but 000, healthz ready=true split_query=on (D's service, not the dev unit), Python >= 3.11
```

**1. On the Mac: the wheel and the hash-pinned wheels.**

```bash
W=$(mktemp -d) && uv build --wheel --out-dir $W cloud
python3 -m pip download --require-hashes --only-binary :all: --platform manylinux2014_x86_64 \
  --python-version 3.13 -r deploy/search-worker/requirements.txt -d $W/wheels
shasum -a 256 $W/*.whl            # record it in the results
scp -r -J $J $W $H:/home/markcardish/pdf-rag-search-worker-dist
scp -J $J deploy/search-worker/requirements.txt deploy/search-worker/pdf-rag-search-worker.service \
  $H:/home/markcardish/pdf-rag-search-worker-dist/
```

**2. On the C240 (root): user, venv, unit file.** Write the commands to a script file first
(c240 skill: no script on sudo's stdin), then `sudo -S -p "" sh <file>`.

```sh
set -eu
D=/home/markcardish/pdf-rag-search-worker-dist
id pdf-rag-worker 2>/dev/null || useradd --system --user-group --home-dir /var/lib/pdf-rag-search-worker \
  --no-create-home --shell /usr/sbin/nologin pdf-rag-worker
install -d -m 755 -o root -g root /opt/pdf-rag-search-worker
python3 -m venv /opt/pdf-rag-search-worker/.venv
/opt/pdf-rag-search-worker/.venv/bin/pip install --no-index --require-hashes --only-binary :all: \
  --find-links $D/wheels -r $D/requirements.txt
/opt/pdf-rag-search-worker/.venv/bin/pip install --no-index --no-deps $D/pdfrag_cloud-0.1.0-py3-none-any.whl
install -m 644 -o root -g root $D/pdf-rag-search-worker.service /etc/systemd/system/
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/pdf-rag-search-worker.service
```

**3. The access key and the env file.** The secret never goes to the terminal, the transcript or
the repository.

```bash
# Mac (SSO). umask 077: the files are mode 600.
umask 077; S=$(mktemp -d)
aws iam create-access-key --user-name pdf-rag-search-worker --profile pdf-rag \
  --query 'AccessKey.[AccessKeyId,SecretAccessKey]' --output text > $S/k
A=$(aws sts get-caller-identity --profile pdf-rag --query Account --output text)
{ read -r id sec < $S/k
  printf 'PDF_RAG_JOBS_TABLE=pdf-rag-jobs\nPDF_RAG_SITE_BUCKET=pdf-rag-site-%s-us-east-1\nAWS_REGION=us-east-1\n' "$A"
  printf 'AWS_ACCESS_KEY_ID=%s\nAWS_SECRET_ACCESS_KEY=%s\n' "$id" "$sec"; } > $S/search-worker.env
scp -J $J $S/search-worker.env $H:/home/markcardish/search-worker.env
rm -P $S/k $S/search-worker.env && rmdir $S
# C240 (root):
#   install -d -m 700 -o root -g root /etc/pdf-rag
#   install -m 600 -o root -g root /home/markcardish/search-worker.env /etc/pdf-rag/search-worker.env
#   shred -u /home/markcardish/search-worker.env
```

`shred` on an SSD does not guarantee that the old blocks are gone. The copy exists for less
than a minute, in a home that only the operator can read.

**4. Start and check.**

```bash
sudo systemctl enable --now pdf-rag-search-worker
journalctl -u pdf-rag-search-worker -n 20          # "waiting for jobs", no "not ready"
systemd-analyze security pdf-rag-search-worker     # record the score
aws dynamodb get-item --table-name pdf-rag-jobs --key '{"id":{"S":"workers"}}' --profile pdf-rag
#   w.c240: ready true, seen within 30 s
curl -s https://dtic.vampirevampirevampire.com/api/health    # status "online"
```

**Order:** A7b must be live first. The worker writes `result_gz`, which only the A7b Lambda
reads (finding 11). Before step 4, check that the live Lambda is the A7b version
(`aws lambda get-function --function-name pdf-rag-api --query Configuration.CodeSha256` equals the
CodeSha256 of the A7b deploy).

Then A8 (gate). After some searches: `systemctl show pdf-rag-search-worker -p MemoryPeak -p TasksCurrent`.

**Rollback.** A Lambda rollback to a version without `result_text` (before A7b) needs the worker
stopped first: the old Lambda cannot read `result_gz` items. Worker rollback:
`systemctl disable --now pdf-rag-search-worker` (the broker answers 503
`home_offline` within 90 s); `aws iam update-access-key --status Inactive` then
`delete-access-key` for the key; remove `/etc/pdf-rag/search-worker.env`,
`/opt/pdf-rag-search-worker`, the unit file (`daemon-reload`), and `userdel pdf-rag-worker`.

**Key rotation** (as roman): create the second key (an IAM user has at most 2), write the new
env file (step 3), `systemctl restart`, check the heartbeat, then delete the old key.

### Tests for A7 (local)

`cloud/tests/test_worker_stub.py`: the worker against a stub of server-search that checks each
request of the worker and each body of the stub against `openapi/search-v1.yaml`
(`SearchRequest`, `SearchResponseInternal`, `Overlay`, `Error`, `Health`).

| Case | Expected | Result |
|---|---|---|
| 200 search, page, overlay | done; the stored result validates as `SearchResponse` / `Overlay`; no contract break | pass |
| 503 `busy`, 503 `backend_unavailable` | back to the queue, attempts 0, slot kept, worker waits 2 s | pass |
| 504 `deadline_expired`, 400 `query_too_many_rows` | job ends with that code, slot released | pass |
| no answer, half a body then nothing, half a body then close (× search, page, overlay) | back to the queue before the stub answers; no `pages/` object | pass (the "close" case failed before finding 10) |
| `/healthz` 200 ready, 503 ready=false, 200 ready=false | an answer: heartbeat ready=true | pass |
| `/healthz` no answer, another status (404), nothing on the port | a failed check; ready=false only at the 2nd in a row; one good check resets | pass |
| Lambda: fresh heartbeat with ready=false | 503 `home_offline`, health "offline"; ready=true → "online" | pass |

`cloud` pytest: 106 passed (77 before). Result storage (finding 11): a result over the 400 KB item limit is stored packed (under a third of its size) and read back whole; over the packed cap or the text cap the job ends with `internal`; a job view from `result_gz` is byte-equal to one from `result`.
