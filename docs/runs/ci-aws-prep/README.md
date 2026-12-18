# Run: CI and AWS baseline preparation (worker C)

Branch `infra/ci-aws-prep` (from `design/corpus-map-heatmap` at ecbc2b3). Started
2026-12-15. Plan references: corpus-map-heatmap-v1 §5, §5.2, §6 (shared AWS
account rules); public-search-v1 §4.6, §7, §9, §12, §13.

This document records what ran, why, the effect on AWS, the commands and the
results. The reference for the CDK app is [infra/README.md](../../../infra/README.md).

## Overview

```mermaid
flowchart TD
  subgraph GH["GitHub (public repo tehroot/pdf-rag)"]
    PR["pull_request / push main"] --> CI["ci.yml: java, python matrix,<br/>infra, web (GitHub-hosted runners only)"]
    DJ["deploy workflow<br/>(not yet: role only)"]
  end
  subgraph AWS["AWS shared account, us-east-1"]
    S0["0 pdf-rag-cdk-exec<br/>(exec policy + boundary)"] --> S1["1 CDKToolkit-pdfrag<br/>(custom bootstrap)"]
    S1 --> S2["2 pdf-rag-github"]
    S1 --> S3["3 pdf-rag-query-log"]
    S1 --> S4["4 pdf-rag-owner-auth"]
    S1 --> S5["5 pdf-rag-budget"]
    TAG["cost allocation tag 'project'<br/>(account setting, D-e)"] --> S5
  end
  DJ -. "OIDC (later)" .-> S2
  CI -. "no AWS access, no secrets" .-> AWS
```

## Part 1: CI workflow

What: `.github/workflows/ci.yml`. Why: the repository has no CI; the corpus map
work adds `mapbuild/`, `web/` and `infra/`.

| Job | Steps | Starts when |
|---|---|---|
| `java` | Temurin 21, Maven cache, `mvn -B -ntp test` (WireMock, no live services) | always |
| `python` (matrix) | Python 3.11, `pip install -e ".[dev]"`, `pytest -q` | per entry, when `<dir>/pyproject.toml` exists; entries `sidecar`, `mapbuild` |
| `infra` | Node 22, `npm ci`, `tsc`, `jest`, `cdk synth` with a fake account | always |
| `web` | Node from `web/.nvmrc` (≥ 22.22), `npm ci`, `npm test`, Playwright chromium + `npm run e2e` (mocked API; never `e2e:live`) | when `web/package.json` exists (Playwright when `web/playwright.config.*` exists) |
| `docker` (matrix) | Docker Buildx build of each image, never pushed, GitHub Actions cache per image (`docker/setup-buildx-action` v4.4.1 `f87e5991`, `docker/build-push-action` v7.4.0 `c3c9e263`); entries `server-http`, `server-search` (added 2026-12-16 after worker D found `server-http/Dockerfile` broken since P2) | per entry, when its Dockerfile exists |

Security rules in the file:

- GitHub-hosted runners only (`ubuntu-24.04`). Never a self-hosted runner: a fork
  PR could run code on the home LAN.
- `permissions: contents: read` at the top. Event `pull_request`, never
  `pull_request_target`. No secrets. `persist-credentials: false` on checkout.
- Each action is pinned by its full commit SHA, with the version in a comment.

| Action | Version | SHA |
|---|---|---|
| `actions/checkout` | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| `actions/setup-java` | v6.3.0 | `d1374f8ac74474200d16ef8ecee22c7ae7a51880` |
| `actions/setup-python` | v7.1.0 | `6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` |
| `actions/setup-node` | v7.2.0 | `8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` |

To add a Python project: add its folder to `jobs.python.strategy.matrix.project`.
The project must put its test dependencies in a `[dev]` extra. `web/` e2e tests in
CI must use a mocked API: GitHub runners cannot reach the LAN stack.

### Results (2026-12-15, local)

| Check | Result |
|---|---|
| `actionlint` 1.7.12 (container `rhysd/actionlint`, with shellcheck) | 0 findings |
| `zizmor` 1.33.1 (container, `--offline`) | 0 findings |
| `mvn -B test` (repo root, all modules) | pass: 326 tests in 31 classes; no live service |
| sidecar `pytest -q`, Python 3.11, `[dev]` extra only | 67 passed |
| infra job (local copy: `npm ci`, `tsc`, `jest`, `cdk synth`) | pass |
| SHA of each action against its tag | match (also checked by the coordinator) |

The workflow runs on GitHub only after the user pushes and opens a PR.

## Part 2: AWS baseline

### Read-only checks (2026-12-15, profile `pdf-rag`)

| Item | Result |
|---|---|
| caller | `AWSReservedSSO_AdministratorAccess_*/claude-agent` |
| CloudFormation stacks | `roman-sky-cicd`, `roman-sky` only; no `CDKToolkit*` |
| GitHub OIDC provider | exists (`token.actions.githubusercontent.com`) |
| cost allocation tag `project` | `UserDefined`, **Inactive**, last used 2026-12-01 |
| name collisions (`pdf-rag-*`, `cdk-pdfrag-*` roles, policies, buckets; pools; budgets) | none; pools: `roman-sky-users`; budgets: `roman-sky-breaker`, `roman-sky-monthly` |
| SSM `/cdk-bootstrap/pdfrag/version` | not found (not bootstrapped) |
| tags of `roman-sky-users` | `aws:cloudformation:*` only (no `project` tag) |

### Findings that changed the design

1. **The default CDK bootstrap gives the CloudFormation execution role
   AdministratorAccess.** A deploy through the GitHub role would then have admin
   on the shared account. Fix: stack 0 `pdf-rag-cdk-exec` holds a scoped execution
   policy, given to `cdk bootstrap --cloudformation-execution-policies`.
2. **The default bootstrap deploy role can update, delete and refactor every
   stack** (`Resource: "*"`), `roman-sky` and `roman-sky-cicd` included. Fix: a
   customized bootstrap template (`infra/bootstrap/bootstrap-template.yaml`) limits
   these actions to `stack/pdf-rag-*` and denies all actions on
   `stack/pdf-rag-cdk-exec`. The AWS service authorization reference lists
   `stack*` as the required resource for each changed action.
3. **The bootstrap lookup role has ReadOnlyAccess** (all S3 objects in the
   account, roman data included). The app does no context lookups, so neither the
   GitHub role nor `pdf-rag-boundary` can assume it. The image-publishing role is
   also excluded (no Docker assets).
4. **The roman user pool has no `project` tag.** A tag-on-create permission could
   add `project=pdf-rag` to it and make it manageable. Fix: an explicit deny on
   every pool whose `aws:cloudformation:stack-name` tag exists and is not
   `pdf-rag-*`.
5. **IAM Access Analyzer**: `cognito-idp:*` with an `aws:ResourceTag` condition
   does not grant (in an Allow) or deny (in a Deny) the actions that lack the key.
   Fix: explicit action lists in both statements.

6. **(found in the first G3 run)** Every CDK template has the parameter
   `BootstrapVersion` of type `AWS::SSM::Parameter::Value<String>`. CloudFormation
   resolves it with the EXECUTION role, so the first deploy failed with
   `AccessDeniedException` on `ssm:GetParameters`. Fix: statement
   `ReadPdfRagBootstrapVersion` (`ssm:GetParameter(s)` on
   `/cdk-bootstrap/pdfrag/version` only). The failed run left no stack and no
   resource.

### Validation results

| Check | Result |
|---|---|
| `jest` (9 tests: trust conditions, no OIDC provider created, only 2 bootstrap roles, bucket settings, TLS deny, pool MFA/sign-up, client flows/tokens, budget filter + tags) | pass |
| `cfn-lint` on `exec-policy.yaml` and the 4 synthesized templates | 0 findings |
| `cfn-lint` on `bootstrap-template.yaml` | 2 warnings, both in unchanged CDK parts (W2001 unused `BootstrapVariant`, W3045 legacy `AccessControl`) |
| Access Analyzer `validate-policy`: `pdf-rag-boundary`, `pdf-rag-cfn-exec`, GitHub role policy | 0 findings (after fixes 4 and 5) |
| `cdk diff --method template` (no change set) | 3 new stacks (GithubDeploy, QueryLog, OwnerAuth); no change to an existing resource |

### Steps that needed the user's go (all done 2026-12-15)

Each step is a write to the shared account. None ran. Set the profile first:
`export AWS_PROFILE=pdf-rag AWS_REGION=us-east-1`. `<ACCOUNT>` is the account id
(`aws sts get-caller-identity --query Account --output text`).

| Step | Effect on AWS | Command | Status |
|---|---|---|---|
| G1 stack 0 | creates 2 managed policies (`pdf-rag-cfn-exec`, `pdf-rag-boundary`); termination protection on | `aws cloudformation deploy --stack-name pdf-rag-cdk-exec --template-file infra/bootstrap/exec-policy.yaml --capabilities CAPABILITY_NAMED_IAM --tags project=pdf-rag` then `aws cloudformation update-termination-protection --enable-termination-protection --stack-name pdf-rag-cdk-exec` | **done 2026-12-15**: CREATE_COMPLETE, protection on. Updated the same day (fix 6): UPDATE_COMPLETE |
| G2 bootstrap | creates `CDKToolkit-pdfrag`: staging bucket `cdk-pdfrag-assets-<ACCOUNT>-us-east-1`, empty ECR repo, 5 roles, SSM parameter | `cd infra && npx cdk bootstrap aws://<ACCOUNT>/us-east-1 --template bootstrap/bootstrap-template.yaml --qualifier pdfrag --toolkit-stack-name CDKToolkit-pdfrag --cloudformation-execution-policies arn:aws:iam::<ACCOUNT>:policy/pdf-rag-cfn-exec --termination-protection --tags project=pdf-rag` | **done 2026-12-15**: CREATE_COMPLETE, protection on, bootstrap version 34; the execution role has only `pdf-rag-cfn-exec` attached |
| G3 deploy | creates the role, the bucket, the pool + client + group; deploy runs through the scoped roles (a real test of the execution policy) | `npx cdk diff --method template GithubDeploy QueryLog OwnerAuth`, then `npx cdk deploy GithubDeploy QueryLog OwnerAuth`. QueryLog and OwnerAuth can go first; GithubDeploy needs D-a. Ran with `-c appUrls=https://dtic.vampirevampirevampire.com/` (the subdomain the user chose; no DNS, certificate or Cognito domain yet) | **done 2026-12-15**: first run failed (fix 6), no resource left; second run: QueryLog + OwnerAuth deployed (pool `us-east-1_kbJ0G36Ya`, client `3ahc9m2aku40brfg1m273c2p7r`); GithubDeploy deployed after G7. Live check: bucket public access block 4 × true, versioning Enabled, AES256, tag; pool MFA ON, ESSENTIALS, deletion protection, admin-only sign-up; client callback = logout = localhost + dtic, flow `code`, access token 15 min; role boundary `pdf-rag-boundary`, 1 h sessions |
| G7 GitHub settings (before the GithubDeploy part of G3) | repository `tehroot/pdf-rag`: OIDC sub in the immutable form (no workflow uses OIDC yet); new environment `aws-production` (reviewer tehroot, custom deployment policies); tag policies `infra-v*`, `web-v*` | see "G7 commands" below | **done 2026-12-15**: `sub_claim_prefix` = `repo:tehroot@1651982/pdf-rag@1245363012` (matches `infra/lib/config.ts`); environment with reviewer tehroot, `prevent_self_review` false, tag policies `infra-v*`, `web-v*` |
| G4 owner user | creates 1 user in group `owner`; Cognito e-mails a temporary password (the address the user approved; not recorded here) | `aws cognito-idp admin-create-user --user-pool-id <POOL> --username owner --user-attributes Name=email,Value=<EMAIL> Name=email_verified,Value=true --desired-delivery-mediums EMAIL` then `aws cognito-idp admin-add-user-to-group --user-pool-id <POOL> --username owner --group-name owner` | **done 2026-12-15**: user `owner`, FORCE_CHANGE_PASSWORD, enabled, group `owner`. Sign-in and TOTP enrollment need the Cognito domain (D1/P5) |
| G5 cost tag | account-level billing setting: tag key `project` becomes a cost allocation tag (also for roman's `project` values); not retroactive; up to 24 h to show | `aws ce update-cost-allocation-tags-status --cost-allocation-tags-status TagKey=project,Status=Active` | **done 2026-12-15**: `project` Active |
| G6 budget | creates budget `pdf-rag-monthly` (\$10) with 2 e-mail alerts to the roman budgets' address | `npx cdk deploy Budget -c budgetUsd=10 -c budgetEmail=<roman budget address>` | **done 2026-12-15**: limit 10.0, filter `user:project$pdf-rag`, ACTUAL 80, FORECASTED 100. Cost \$0 (budgets without actions are free; 0 budget actions in the account). Roman budgets unchanged |

### G7 commands (GitHub repository settings)

Roman (read only, 2026-12-15): OIDC customization `use_immutable_subject: true`;
environment `aws-production` with `required_reviewers` = tehroot
(`prevent_self_review: false`) and custom tag policies `backend-v*`, `skymap-v*`.
pdf-rag before G7: `use_immutable_subject: false`, no environment.

```bash
# 1. OIDC sub in the immutable form: repo:tehroot@1651982/pdf-rag@1245363012:...
gh api -X PUT repos/tehroot/pdf-rag/actions/oidc/customization/sub \
  -F use_default=true -F use_immutable_subject=true

# 2. Environment aws-production: reviewer tehroot (user id 1651982), custom policies.
gh api -X PUT repos/tehroot/pdf-rag/environments/aws-production --input - <<'EOF'
{"reviewers":[{"type":"User","id":1651982}],"prevent_self_review":false,
 "deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}
EOF

# 3. Only these tags may deploy through the environment.
gh api -X POST repos/tehroot/pdf-rag/environments/aws-production/deployment-branch-policies -f name='infra-v*' -f type=tag
gh api -X POST repos/tehroot/pdf-rag/environments/aws-production/deployment-branch-policies -f name='web-v*' -f type=tag

# Check
gh api repos/tehroot/pdf-rag/actions/oidc/customization/sub
gh api repos/tehroot/pdf-rag/environments/aws-production
```

Tag names (proposal): `infra-v*` deploys `infra/` (CDK); `web-v*` deploys the
static `web/` build (P5). Any person with write access can push a tag; the
required reviewer is the gate. Optional later: a tag ruleset that limits who can
create `infra-v*` and `web-v*` tags.

Notes:

- G4: before D1 the pool has no domain, so the owner cannot sign in or enroll TOTP
  yet. The user can exist before that.
- G6: give `-c budgetUsd` and `-c budgetEmail` on each later deploy of `Budget`.
  Without them the app does not contain the stack (CDK does not delete it).
- Budget (D-b, accepted 2026-12-15): \$10/month now; proposal \$65/month before
  P5 carries traffic (public-search-v1 §12.2: design C \$39–59, ALB variant
  \$63–67). The Cluster Build Ledger has no AWS line.
- Risk before P5 (plan §6): `roman-sky-monthly` (\$60) and `roman-sky-breaker`
  (\$80) are account-wide. pdf-rag P5 spend plus roman spend can pass \$80 and
  start roman's `BreakerFunction`. That is a roman change and the user's decision.

### Open decisions (relayed through the coordinator)

| # | Decision | Recommendation |
|---|---|---|
| D-a | deploy role trust | **closed 2026-12-15:** environment-gated as `tehroot/roman_imagery_pipeline`: environment `aws-production`, reviewer `tehroot`, tag policies `infra-v*` and `web-v*` (proposed names), immutable OIDC sub. GitHub settings: step G7 |
| D-b | budget amount and alert address | **closed 2026-12-15:** \$10/month; alert address = the roman budgets' address, given at deploy time, not committed |
| D-c | Cognito plan | **closed 2026-12-15:** Essentials (the tier of `roman-sky-users`) |
| D-d | callback URL | **closed 2026-12-15:** sign-in lands on the query page (`web/` root). Now `http://localhost:5173/` (callback = logout); the production https page joins with `-c appUrls=` when the subdomain is chosen (roman pattern: custom Cognito domain + CloudFront + ACM in us-east-1, DNS at Cloudflare) |
| D-e | activate cost allocation tag `project` | yes; needed by the budget filter. Open |
