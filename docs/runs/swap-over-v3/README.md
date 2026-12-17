# Runbook: the swap-over to limits v3 (prepared and run 2026-12-17)

**Results: [results.md](results.md).** S1–S4, S6, S7 and the A6 heartbeat schedule are live; S5 and S8 are open.

The user: "just do everything up and to deploy, let me know when it's ready, then we can just swap
over". Worker C prepared the code; **every step below runs only on the user's word in worker C's
window**, in an off-peak window that the user chooses (the site is public; the freeze stays until
the user lifts it).

Plans: [waf-rate-limit-v1](../../plans/waf-rate-limit-v1.md),
[api-limits-v3](../../plans/api-limits-v3.md) (rev 4). Run docs of the earlier steps:
[api-limits-v2](../api-limits-v2/README.md), [waf-region-lock](../waf-region-lock/README.md).

## Order

```mermaid
stateDiagram-v2
  [*] --> S1: Site: WAF rate rules (Count) + price class
  S1 --> S2: C240: sidecar E1 (query thread pool)
  S2 --> S3: M1 measurement (5 min)
  S3 --> S4: C240: worker (40 slots, poll, logs)
  S4 --> S5: precondition: roman breaker $200
  S5 --> S6: Api: v3 route throttles + queue cap
  S6 --> S7: Budget: alarms A1-A6 + 50 % alert
  S7 --> S8: v3 tests
  S8 --> [*]
  S8 --> L: later (48 h): WAF Count → Block, after B's rate_limited UI
```

| Step | Safe without the roman breaker at \$200 (V6)? | Search impact while it runs |
|---|---|---|
| S1 WAF Count + price class | yes (no cost change; the rules only count) | none (a distribution update, 3–10 min, the site stays up) |
| S2 sidecar E1 | yes | about 35–60 s: the model loads (about 32 s measured); searches fall back to **text only** (server-search soft-degrades, with a warning), they do not fail |
| S3 M1 | yes | the live search service is under test load for about 5 min |
| S4 worker | yes | jobs that run during the restart go back to the queue after their 60 s lease |
| S5 roman breaker | — | none |
| S6 v3 throttles | **no**: the worst case rises to about \$1,490 a month | none (a stage + Lambda update) |
| S7 alarms | yes, but run it right after S6 (the A1–A3 values match v3) | none |
| S8 tests | after S6 | test load |

## Commits (merged before the window; merging deploys nothing)

| # | Branch | Content | Deploy step |
|---|---|---|---|
| 1 | `docs/plans-waf-rate-v3` | the 2 plans + this runbook | — |
| 2 | `infra/waf-rate-count` | `infra/lib/rate-rules.ts`, the ACL rules (Count), the price class `PriceClass_All`, tests | S1 |
| 3 | `sidecar/embed-query-pool` | `/embed_query` in a bounded thread pool, the tokenizer lock, `COLPALI_QUERY_CONCURRENCY`, `COLPALI_TORCH_THREADS`, compose + `.env.example`, tests | S2 |
| 4 | `cloud/worker-v3` | queue cap 128, `POLL_LIMIT` 50 + quick re-poll, conflict log lines, the unit `--slots 40` + `TasksMax=128`, tests | S4 (worker), S6 (Lambda code) |
| 5 | `infra/limits-v3` (on top of #2) | route throttles v3, `MAX_HELD_LAMBDAS` 750, alarms A1–A6, the 50 % budget alert, tests | S6, S7 |

## S1: WAF rate rules (Count) and the price class

**Run 1 (2026-12-17 07:38 UTC): FAILED, rolled back, no change.** WAF: "one or more WAF features that
are not included in the CloudFront Pricing Plan": the Pro plan accepts only the 300 s window. Fix:
the windows 300 s with the same average rates (plan rev 2), then S1 again.

Why the price class: the Pro plan set the live distribution to `PriceClass_All` (roman's Pro
distribution has it too); the template had `PriceClass_100` (CloudFormation drift: MODIFIED). Any
distribution update from the old code would push 100 back.

```
cd infra && AWS_PROFILE=pdf-rag npx cdk deploy Site --exclusively --no-execute \
  --change-set-name pdf-rag-rate-count --require-approval never
aws cloudformation describe-change-set --stack-name pdf-rag-site --change-set-name pdf-rag-rate-count
```

Expected: `AWS::WAFv2::WebACL` Modify (`Rules`, `CustomResponseBodies`); `Distribution` Modify
(`PriceClass` 100 → All; live is already All), Replacement False; nothing else. The user: "execute".

Checks: `get-web-acl`: 6 rules, the 3 rate rules with action Count; `check-capacity` 24 WCU (read
2026-12-17); the distribution `Deployed`, `PriceClass_All`; drift `IN_SYNC`; `curl -sI` on `/` and
`/api/health` as in T1-1.
Rollback: a Site deploy from the commit before #2 (the ACL stays: the Pro plan requires it).

## S2: the sidecar E1 on the C240

Facts (read 2026-12-17; worker D's read-only check and worker C's):

| Fact | Effect |
|---|---|
| `/srv/pdf-rag` is the **production clone**: main at `c069a9f`, no local changes; untracked `.env.bak-*` and `scripts/first` do not block a fast-forward. The host has no GitHub access: updates come by `git bundle`. | update with a bundle + `git merge --ff-only` |
| `git diff c069a9f origin/main` changes nothing in `docker-compose*.yml`, `.env.example` or `sidecar/` except PR #73 (2 variables for the sidecar, old-behaviour defaults) | the fast-forward is safe for the other services |
| compose project `pdf-rag`; `.env`: `COMPOSE_FILE=docker-compose.yml:docker-compose.auth.yml:docker-compose.public.yml`, `COMPOSE_PROFILES=pooled`. The containers were created with **different file sets** (colpali + llama: `docker-compose.yml` only; qdrant + qdrant-pooled: + auth; server-search + http: + auth + public). | a plain `docker compose up` would see drift and recreate them: use **service-scoped** commands only |
| compose service `colpali-server`, container `pdf-rag-colpali` | the service name in the commands |
| the running image `pdf-rag-colpali-server` (id `sha256:51921636…`, built 2026-09-18 from `Dockerfile.cuda`, as `.env` says): torch `2.8.0+cu128`, run on CPU, **48 torch threads** | keep the total at 48 threads |
| the package is installed editable (`pip install -e`), the source in `/app/src` (Dockerfile: `COPY src/ ./src/` after the ML layers) | a thin image that copies only the new `src/` needs no network and no ML rebuild |

Start values (not measured: the freeze forbids a test instance; a second 4B instance needs about
8 GB more memory): `COLPALI_QUERY_CONCURRENCY=2`, `COLPALI_TORCH_THREADS=24` (2 × 24 = 48, the CPU
share of today). M1 (S3) decides the final values.

Steps (the user's word; worker D informed):

```
# 0. record the rollback image
sudo docker image inspect pdf-rag-colpali-server --format '{{.Id}}'          # expect sha256:51921636…
sudo docker tag pdf-rag-colpali-server:latest pdf-rag-colpali-server:pre-e1
sudo docker compose -f docker-compose.yml config colpali-server > /tmp/colpali-before.yml

# 1. the repo to main (bundle from the Mac: git bundle create pdf-rag.bundle origin/main)
git -C /srv/pdf-rag fetch ~/pdf-rag.bundle main:refs/remotes/bundle/main
git -C /srv/pdf-rag merge --ff-only bundle/main

# 2. a thin image: the current image + the new sidecar source (no network, no ML rebuild)
printf 'FROM pdf-rag-colpali-server:pre-e1\nCOPY src/ ./src/\n' > /tmp/Dockerfile.e1
sudo docker build -f /tmp/Dockerfile.e1 -t pdf-rag-colpali-server:latest /srv/pdf-rag/sidecar

# 3. the 2 variables in /srv/pdf-rag/.env, then recreate ONLY the sidecar, with the same file set
#    as its container (docker-compose.yml only)
#    COLPALI_QUERY_CONCURRENCY=2
#    COLPALI_TORCH_THREADS=24
sudo docker compose -f docker-compose.yml config colpali-server > /tmp/colpali-after.yml
diff /tmp/colpali-before.yml /tmp/colpali-after.yml     # expect: only the 2 new variables
sudo docker compose -f docker-compose.yml up -d --no-deps --no-build colpali-server
```

Search during the restart: about 35–60 s (the model load took about 32 s); server-search falls back
to **text-only** results with a warning, it does not fail.

Checks: the log shows "query concurrency 2, torch threads 24" and "model loaded; ready";
`/healthz` ready; `docker compose ps` shows only `colpali-server` recreated; one search through the
site (200, no text-only warning after the load).
Rollback: `sudo docker tag pdf-rag-colpali-server:pre-e1 pdf-rag-colpali-server:latest`, remove the
2 variables, `up -d --no-deps --no-build colpali-server`. (Or keep the new image with
`COLPALI_QUERY_CONCURRENCY=1`: one query at a time, as before, but off the event loop.)

## S3: M1, the search throughput

Script (Python standard library, on the C240): the scratchpad copy
`scratchpad/swap/m1.py` of worker C, copied to the C240 home. 1, 2, 4, 8, 16 searches at once
against `127.0.0.1:8085/v1/search`, top_k 100, 60 s per level; it stops at p95 > 5 s. Record
searches/s, p50/p95, `embed_visual_ms`, text-only fallbacks; sample the C240 CPU as in the slots
tests.
Result → the search rate of S6: at most half of the M1 searches/s (plan §2); 2/s needs M1 ≥ 4/s,
otherwise S6 uses M1 / 2.

## S4: the worker on the C240

As the earlier worker updates (the run doc api-limits-v2): build the `pdfrag_cloud` wheel from main,
copy, check sha256, `pip install --no-deps --force-reinstall` in `/opt/pdf-rag-search-worker/.venv`,
install the unit from main (`--slots 40`, `TasksMax=128`), `daemon-reload`, restart.
Checks: active; `ExecStart` has `--slots 40`; `TasksMax` 128; "waiting for jobs"; `/api/health`
online.
Rollback: the wheel and the unit from the commit before #4 (`--slots 20`, `TasksMax=64`).

## S5: precondition, roman's breaker at \$200 (decision V6)

The user: "just up the breaker to \$200" (from \$80), the last precondition before S6. Who changes
it is the user's choice at that time. First (read only): does roman's repo deploy the budget
`roman-sky-breaker` through CloudFormation? If yes, the change belongs in roman's repo (a console
change would be overwritten); if not, worker C may change only the limit, on the user's word, with
the diff shown first.
Check: `aws budgets describe-budget --budget-name roman-sky-breaker` → `BudgetLimit` 200 USD.

## S6: the Api stack (v3 route throttles, queue cap, log lines)

```
cd infra && AWS_PROFILE=pdf-rag npx cdk deploy Api --exclusively --no-execute \
  --change-set-name pdf-rag-limits-v3 --require-approval never
```

Expected: Lambda `Code` (queue cap 128, the conflict log lines) and the stage `RouteSettings`
(search 100/2, page 200/16, overlay 40/4, jobs 200/40, health 20/5); the permission and integration
rows "Dynamic"; no replacement. If M1 gave less than 4 searches/s, set the search rate to M1 / 2 in
`ROUTE_LIMITS` first (a commit). The user: "execute".
Checks: `get-stages` RouteSettings; `/api/health` `queue.cap` 128; one search 200.
Rollback: the Api stack from the commit before #5 (v2 throttles; the Lambda code of #4 is
compatible with v2).

## S7: the Budget stack (alarms A1–A6, the 50 % alert)

```
cd infra && AWS_PROFILE=pdf-rag npx cdk deploy Budget --exclusively -c budgetUsd=25 \
  -c budgetEmail=<the live budget subscriber; never committed>
```

Expected: A1 50,000/h, A2 30,000/h, A3 680, A4 (new) 28,800 s/h, A5 (new) Errors > 0, A6 (new)
HeartbeatAgeS > 90; the budget gets an actual 50 % notification. Checks: `describe-alarms` 6 alarms.
Rollback: the Budget stack from the commit before #5.

## S8: the v3 tests (in the same window)

The v2 tests T2–T9 at the v3 rates (`t_v2_terms.py` of worker C) plus a burst: 30 searches at once
(3 × the v2 burst, 0.3 × the v3 burst). Pass: 0 × 5xx except 503 `busy` at the queue cap; the
conflict log lines (`filter conflict = "tx"`) with 0 `"final":true`; Lambda concurrency within Σ;
alarms OK; C240 CPU and `md127` as in the slots tests.

## Later

- WAF Count → Block: after about 48 h of public traffic in Count (read the counts; no IP addresses
  stored). Right before it: B's web tag with the `rate_limited` handling (PR #70, merged; it pauses
  all `/api/` calls of the tab for `Retry-After`) must be live. Then `RATE_ACTION = 'block'` (a
  commit) and a Site deploy, on the user's word.
- Note: PR #70 also regenerated `cloud/src/pdfrag_cloud/request_schemas.json` (the version string
  only), so the S6 change set shows that in the Lambda `Code` asset too (no behaviour change).
- The GPU query embedding: done on 2026-12-17 on the big-dumb RTX A4500, not the BC-250 (results.md, G1–G4).

## Proposals from the read-only security review (not built; the user decides)

| # | Proposal | Note |
|---|---|---|
| P1 | Point-in-time recovery on `pdf-rag-jobs` | the `terms#…` acceptance records have no TTL; PITR costs little at this size |
| P2 | Stage `DetailedMetrics` on; an API 5xx alarm without 503 `busy` (a metric filter on the route log) | A5 covers unhandled Lambda errors only |
| P3 | Cognito: refresh-token rotation on; remove `http://localhost:5175/` from the production client callbacks | a separate OwnerAuth change |
| P4 | The default `execute-api` endpoint | stays on: `ORIGIN_CHECK` covers it; turning it off needs a custom API domain for the CloudFront origin (roman has one) |
