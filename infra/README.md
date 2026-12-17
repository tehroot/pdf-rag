# infra/: AWS for pdf-rag (CDK, TypeScript)

This folder holds the AWS resources of pdf-rag: the public site (S3 + CloudFront at
`dtic.vampirevampirevampire.com`), the owner sign-in (Cognito, login domain
`auth.dtic.vampirevampirevampire.com`), the query log bucket, the budget, and the
GitHub Actions access. DNS is at Cloudflare (DNS only, grey cloud); CloudFront is the
CDN (decision D1, 2026-12-15). The broker (`/api/*`) and page images come in P5.

Execution logs (what ran, when, and the results):
[docs/runs/ci-aws-prep/README.md](../docs/runs/ci-aws-prep/README.md) (baseline),
[docs/runs/site-deploy/README.md](../docs/runs/site-deploy/README.md) (site).

## Rules (shared account)

The account is SHARED with the roman project. It is also the Organizations
management account.

- Every resource has the name prefix `pdf-rag-` and the tag `project=pdf-rag`.
  Exception: the CDK bootstrap fixes its own names (`cdk-pdfrag-*`,
  `CDKToolkit-pdfrag`). They carry the tag.
- Never change or delete a resource that a pdf-rag stack did not create. The roman
  stacks (`roman-*`), their roles, Lambdas, budgets, SNS topics, distribution and the
  GitHub OIDC provider are read only.
- The repository is PUBLIC. Do not commit the account id, an e-mail address or an
  ARN that contains the account id. The CLI profile gives the account at deploy
  time. Public names (domains) are in `cdk.json` context (`pdf-rag:*`).
- No bootstrap, deploy, DNS, GitHub setting or account setting change without the
  user's go. Show `cdk diff` (or the exact command) first.

## Architecture

```mermaid
flowchart LR
  U[browser] -- "https dtic.…" --> CF["CloudFront pdf-rag-site<br/>cert pdf-rag-cert · PriceClass_All (Pro)<br/>headers function pdf-rag-site-headers<br/>WAF ACL pdf-rag-site (region lock)"]
  CF -- "default: viewer-request pdf-rag-site-spa<br/>(no extension → /index.html)" --> S["S3 pdf-rag-site-…: site/"]
  CF -- "/map/*: no fallback" --> M["S3 pdf-rag-site-…: map/&lt;gen&gt;/, map/current.json"]
  U -- "https auth.dtic.… (hosted login, TOTP)" --> CG["Cognito pdf-rag-owner<br/>custom domain"]
  DNS["Cloudflare zone (DNS only)"] -. "CNAME dtic, auth.dtic,<br/>2 × ACM validation" .-> CF
  WR["web-release.yml<br/>tag web-v*"] -- "pdf-rag-site-deploy:<br/>site/ only, invalidate" --> S
  IR["infra-release.yml<br/>tag infra-v*"] -- "pdf-rag-github-deploy:<br/>change sets only" --> CFN[CloudFormation]
  OP["operator (SSO)"] -- "execute change sets" --> CFN
  OP -- "map publish (SSO)" --> M
```

## Permission chain

```mermaid
flowchart LR
  GH["GitHub Actions job<br/>environment aws-production<br/>(reviewer tehroot; tags infra-v*, web-v*)"]
  OIDC["OIDC provider<br/>(roman-sky-cicd owns it: import only)"]
  CSR["pdf-rag-github-deploy<br/>change sets only · boundary"]
  SDR["pdf-rag-site-deploy<br/>site/ only · boundary"]
  FPR["cdk-pdfrag-file-publishing-role<br/>staging bucket only"]
  CFN[CloudFormation]
  EXR["cdk-pdfrag-cfn-exec-role<br/>pdf-rag-cfn-exec + pdf-rag-cfn-exec-edge"]
  OP["operator SSO"]
  R["pdf-rag resources"]
  ROMAN["roman resources"]

  GH -- "id token (aud, immutable sub)" --> OIDC
  OIDC --> CSR
  OIDC --> SDR
  CSR -- "assume" --> FPR
  CSR -- "CreateChangeSet (PassRole exec role)" --> CFN
  OP -- "ExecuteChangeSet" --> CFN
  CFN --> EXR --> R
  EXR -. "denied: name, tag, or stack-name tag of another stack" .-> ROMAN
  CSR -. "denied: ExecuteChangeSet, Create/Update/DeleteStack" .-> CFN
```

Tap points (where each control attaches):

| Control | Attaches to | Defined in |
|---|---|---|
| `sub` = `repo:tehroot@1651982/pdf-rag@1245363012:environment:aws-production` | trust of both GitHub roles | `lib/github-deploy-stack.ts`, `lib/config.ts` |
| required reviewer `tehroot`; only tags `infra-v*`, `web-v*` | GitHub environment `aws-production` | repository settings |
| plan only: explicit deny of `ExecuteChangeSet`, `Create/Update/DeleteStack`; no `deploy` or `lookup` bootstrap role | `pdf-rag-github-deploy` | `lib/github-deploy-stack.ts` |
| write `site/*` only; explicit deny on `map/*`; invalidate one distribution | `pdf-rag-site-deploy` | `lib/github-deploy-stack.ts` |
| the most any pdf-rag role can do | `pdf-rag-boundary` | `bootstrap/exec-policy.yaml` |
| CloudFormation writes only on `stack/pdf-rag-*`; deny on `stack/pdf-rag-cdk-exec` | `cdk-pdfrag-deploy-role` (used by the operator's `cdk deploy`) | `bootstrap/bootstrap-template.yaml` |
| resource scope: S3 names, Cognito/ACM/CloudFront tags, function and budget names, IAM roles + boundary | `cdk-pdfrag-cfn-exec-role` | `bootstrap/exec-policy.yaml` |
| resources of other stacks (`roman-sky-users`, roman's distribution, certificates) | explicit deny on the `aws:cloudformation:stack-name` tag | `bootstrap/exec-policy.yaml` |
| CloudFront reads `site/*` and `map/*` of this distribution only | bucket policy | `lib/site-stack.ts` |

Known limits (2026-12-15):

- CloudFront origin access controls and response headers policies have no tags and
  no name in their ARN. The execution policy cannot limit those actions to pdf-rag.
  Only a change set that the user reviews and executes runs them.
- A Cognito custom domain needs `cloudfront:UpdateDistribution` on a distribution ARN
  of the account, so that action is allowed on `*`. roman's distribution has NO tags,
  so it is protected by ARN: stack 0 takes the parameter `ProtectedDistributionArns`
  (comma list, given at every stack 0 deploy, never committed):
  `aws cloudformation deploy ... --parameter-overrides ProtectedDistributionArns=<arn>[,<arn>]`.
  Add the ARN of every new distribution of another project. Delete, Tag and Untag are
  denied on every distribution without `project=pdf-rag`.
- No tag-on-create allow for ACM or CloudFront: such an allow could set
  `project=pdf-rag` on roman's distribution (no tags) or certificate (`project=roman-sky`;
  an add-tags call replaces the value of an existing key). A NEW pdf-rag
  certificate or distribution needs a short-lived allow
  (`acm:AddTagsToCertificate` / `cloudfront:TagResource` with
  `aws:RequestTag/project`) for its create, removed again afterwards.
- An IAM managed policy `Description` is immutable (a change forces a replacement,
  which fails on the fixed name). Do not edit the three descriptions.
- A failed create of a stack with a `RETAIN` bucket leaves the bucket behind
  (DELETE_SKIPPED). Check that it is empty, delete it, then deploy again.

## Stacks

| Order | Stack (construct id) | Tool | Resources |
|---|---|---|---|
| 0 | `pdf-rag-cdk-exec` | `aws cloudformation deploy` (parameters `ProtectedDistributionArns`, `ProtectedApiArns`) | managed policies `pdf-rag-cfn-exec`, `pdf-rag-cfn-exec-edge`, `pdf-rag-cfn-exec-api`, `pdf-rag-boundary` |
| 1 | `CDKToolkit-pdfrag` | `cdk bootstrap --template bootstrap/bootstrap-template.yaml` | staging bucket, ECR repo (empty), 5 roles, SSM version parameter |
| 2 | `pdf-rag-query-log` (`QueryLog`) | `cdk deploy` | bucket `pdf-rag-query-log-<account>-us-east-1` |
| 3 | `pdf-rag-cert` (`Cert`) | `cdk deploy` | ACM certificate `dtic.…` + `auth.dtic.…` |
| 4 | `pdf-rag-owner-auth` (`OwnerAuth`) | `cdk deploy` | user pool `pdf-rag-owner`, client `pdf-rag-web`, groups `owner`, `members`, custom domain `auth.dtic.…` (when `pdf-rag:enableAuthDomain` is true) |
| 5 | `pdf-rag-api` (`Api`) | `cdk deploy Api --exclusively --parameters OriginSecret=… --parameters AnonKeySecret=…` | table `pdf-rag-jobs`, Lambda `pdf-rag-api` + role `pdf-rag-api-lambda`, HTTP API `pdf-rag-api`, IAM user `pdf-rag-search-worker` |
| 6 | `pdf-rag-site` (`Site`) | `cdk deploy Site --exclusively --parameters OriginSecret=…` (the same value as Api) | bucket `pdf-rag-site-<account>-us-east-1`, OAC, distribution (`/map/*`, `/pages/*`, `/api/*`), headers function, SPA function, WAF web ACL `pdf-rag-site` (region lock) |
| 7 | `pdf-rag-dashboard` (`Dashboard`) | `cdk deploy` | dashboard `pdf-rag-api` (traffic view) |
| 8 | `pdf-rag-github` (`GithubDeploy`) | `cdk deploy` | roles `pdf-rag-github-deploy`, `pdf-rag-site-deploy` |
| 9 | `pdf-rag-budget` (`Budget`) | `cdk deploy Budget --exclusively -c budgetUsd=N -c budgetEmail=ADDRESS` (reads the distribution id from `pdf-rag-site`) | budget `pdf-rag-monthly`; SNS topic `pdf-rag-alarms` (e-mail, confirm once); alarms `pdf-rag-api-invocations`, `pdf-rag-cdn-requests`, `pdf-rag-api-concurrency` (L0, `docs/plans/api-limits-v2.md`) |

Dependencies: `Api` → `OwnerAuth` (pool ids); `Site` → `Api` (the `/api/*` origin), `Cert`;
`Dashboard` → `Api`, `Site`. `Api` names the site bucket by its formula
(`pdf-rag-site-<account>-<region>`), not by a reference, because `Site` depends on `Api`.

Cross-stack values (certificate ARN, bucket name, distribution id) use
`Fn::GetStackOutput`: a weak reference that CloudFormation reads at deploy time. If
a producer output changes (for example a new certificate), deploy its consumers again.

### Resource settings

| Resource | Settings | Reason |
|---|---|---|
| site bucket | block public access, BucketOwnerEnforced, SSE-S3, TLS ≥ 1.2 only, versioning, old versions of `site/`, `map/`, `pages/` expire after 30 days (`log/` keeps them), RETAIN | rollback of a bad deploy |
| distribution | alias `dtic.…`, TLSv1.2_2021, http2and3, IPv6, redirect to https, compression on, CachingOptimized, PriceClass_All (the Pro plan sets it; was PriceClass_100, decision Q2), WAF web ACL `pdf-rag-site`, no logging, no custom error pages. CloudFront flat-rate plan Pro: the user subscribes in the console (not in CDK); on a plan the ACL cannot be detached | custom error pages would also hide missing map files; no custom cache, origin request or response headers policies (Business-tier features; `docs/plans/waf-region-lock-v1.md`) |
| `pdf-rag-site-headers` | a CloudFront Function on viewer response of every behavior (`lib/config.ts securityHeaders`): HSTS 1 year + includeSubDomains, nosniff, frame DENY, referrer strict-origin-when-cross-origin, CSP (`siteCsp`), X-Robots-Tag noindex (until launch, Q4) | roman's set and roman's method. Was a response headers policy (Q1) until the region lock. CloudFront does not run it when the origin returns 400 or more, so 4xx/5xx responses have no security headers |
| `pdf-rag-site` (WAF) | CLOUDFRONT scope, default Allow; roman's 3 geo rules (`lib/config.ts REGION_LOCK`): 10 block CN HK MO CU IR KP RU VE BY, 11 count UA (labels), 12 block the regions UA-43, UA-40, UA-14, UA-09, UA-23, UA-65; 403 with the body `pdf-rag-region` and the security headers (CSP `default-src 'none'`) | a copy, not a link: compare with roman's ACL after a change (plan T3-1) |
| `pdf-rag-site-spa` | viewer-request on the default behavior only: a path whose last segment has no `.` → `/index.html`; never for `/api/`, `/map/`, `/pages/` | client routes |
| `/api/*` behavior | HTTPS-only origin = the execute-api host, header `X-Origin-Verify` (NoEcho parameter `OriginSecret`), cache policy `Managed-CachingDisabled` (so `Authorization` goes to the origin), origin-request policy `Managed-AllViewerExceptHostHeader` (all viewer headers incl. `CloudFront-Viewer-Address`, cookies and query strings; never the viewer Host), all methods, headers function, no SPA function. Not roman's `Amplify-DefaultNoCookies`: it sends the viewer Host, which works for roman only because roman's API has a custom domain | public-search-v2 §3; the Lambda refuses a request without the header (403) |
| `/pages/*` behavior | the bucket (no origin path), CachingOptimized, no SPA function; objects carry `immutable` | page images made by the worker |
| query log in the site bucket | `log/account/` and `log/anonymous/` kept without a time limit, old versions too (the user, 2026-12-17; was 90 days for anonymous, Q5); never served. Old versions expire after 30 days only under `site/`, `map/`, `pages/` | public-search-v1 §4.6 |
| `pdf-rag-jobs` | on demand, PK `id`, TTL `ttl`, deletion protection, RETAIN; GSI `dispatch-lease` (`dispatch`, `lease_until`, KEYS_ONLY, sparse) | roman's JobsTable |
| `pdf-rag-api` Lambda | Python 3.13, arm64, 256 MB, 15 s; code `cloud/src/pdfrag_cloud` (no `worker.py`); log group 30 days | the 12 s wait + margin |
| `pdf-rag-api` HTTP API | 5 routes, no authorizer (the Lambda checks tokens), stage 10 rps / burst 20, `GET /api/health` 2 / 5; no access log (it needs account-wide log-delivery rights on the shared account) | roman's throttles |
| `pdf-rag-search-worker` | IAM user, inline policy: `GetItem`/`UpdateItem` on the table, `Query` on `dispatch-lease`, `PutObject` on `pages/*` and `log/*`; no access key in the template; boundary | roman's WorkerUser |
| `pdf-rag-owner` pool | Essentials, no self sign-up, TOTP MFA required (no SMS), password ≥ 14, deletion protection, RETAIN; login domain `auth.dtic.…` only (no prefix domain, Q3) | corpus-map-heatmap-v1 §5.2 (A1) |
| `pdf-rag-web` client | public, code grant + PKCE, access + ID token 15 min, refresh 12 h; callback = logout = `https://dtic.…/` and `http://localhost:5175/` (web/ dev server) | sign-in lands on the query page |
| query log bucket | as the site bucket, no expiry | public-search-v1 §4.6; D7 |
| `pdf-rag-monthly` | \$10, filter `user:project$pdf-rag`, e-mail at 80 % actual and 100 % forecast | |

## Public search API (`pdf-rag-api`, public-search-v2)

```mermaid
flowchart LR
  B[browser] -- "/api/*" --> CF[CloudFront] -- "X-Origin-Verify,<br/>CloudFront-Viewer-Address" --> API["HTTP API → Lambda pdf-rag-api"]
  API -- "TransactWriteItems:<br/>quota + queue slot + job" --> T[("pdf-rag-jobs")]
  W["pdf-rag-search-worker (C240)"] -- "poll 1 s, claim, renew, finish" --> T
  W -- "127.0.0.1:8085" --> SS[server-search]
  W -- "PutObject pages/, log/" --> S3[(site bucket)]
  CF -- "/pages/*" --> S3
```

| Concept | Where | Notes |
|---|---|---|
| tiers: owner 2,500 / 50,000, member 500 / 20,000, anonymous 250 / 10,000 per day (searches / pages + overlays) | `cloud/src/pdfrag_cloud/jobs.py`, Lambda env `LIMIT_<TIER>_<SEARCHES|PAGES>` to override | anonymous key = HMAC(`AnonKeySecret`, UTC day + IPv6 /64 or IPv4 address) |
| queue caps: members + anonymous share 20, the owner has a reserve of 10 | counters `a#queue`, `a#owner` | the worker's heartbeat reconciles a counter that leaks |
| owner first | index classes `o`, `m`, `a`, polled in that order | roman's dispatch classes |
| token check | `cloud/src/pdfrag_cloud/jwt.py` | RS256 only, kid from the JWKS, exact PKCS#1 v1.5, iss, `token_use=access`, `client_id`, exp/iat/nbf; a bad token is 401, never anonymous |
| request checks | `cloud/src/pdfrag_cloud/schema.py` + `request_schemas.json` | copied from `openapi/search-v1.yaml` by `cloud/tools/build_schemas.py`; a test fails on drift |
| home offline | heartbeat item `workers` older than 90 s | 503 `home_offline`, nothing queued |

Secrets (NoEcho parameters, roman's model): `OriginSecret` of `pdf-rag-api` = `OriginSecret`
of `pdf-rag-site`, and `AnonKeySecret`, each from `openssl rand -hex 32`, given at the first
deploy only; later deploys and change sets keep the previous values. A `--parameters`
prefix must be the STACK NAME (`pdf-rag-api:OriginSecret=…`), not the construct id; with one
stack per deploy (`--exclusively`) use no prefix. To rotate the origin secret, deploy `Api`
and `Site` with the new value in the same session (requests fail with 403 between the two).

### Search worker on the C240 (each step needs the user's go)

The procedure is in [docs/runs/p5-api/README.md](../docs/runs/p5-api/README.md) "Step A7
procedure": system user `pdf-rag-worker`, a root-owned venv in `/opt/pdf-rag-search-worker`
with hash-pinned dependencies (`deploy/search-worker/requirements.txt`), the env file
`/etc/pdf-rag/search-worker.env` (root:root 0600, read by systemd only), and the sandboxed unit
`deploy/search-worker/pdf-rag-search-worker.service` (the model is roman's `roman-cloud-worker`).

The worker needs outbound HTTPS to DynamoDB and S3 us-east-1 only (roman's LAB egress
rules for both exist) and `server-search` on `127.0.0.1:8085`.
Each heartbeat reports whether `server-search` answers `/healthz`; the broker counts only a
ready worker as online. Rotate the key as roman does (create the new key, update the env file,
restart, delete the old key).

## Site deploy (GitHub Actions)

`.github/workflows/web-release.yml` (from roman's `skymap-release.yml`), on a tag
`web-v<semver>`: lint, format check, unit tests, build, dist scan
(`.github/scripts/web-scan-dist.sh`: no map data, no private address, no internal
host name), archives + GitHub Release; then, when the repository variable
`WEB_DEPLOY` is `true`, a deploy job in the environment `aws-production`:

```bash
aws s3 sync site/assets s3://<bucket>/site/assets --cache-control "public,max-age=31536000,immutable"
aws s3 sync site s3://<bucket>/site --delete --exclude "assets/*" --cache-control no-cache
aws cloudfront create-invalidation --distribution-id <id> --paths "/*"
```

The `--delete` works inside `site/` only. The role cannot write `map/`.

`.github/workflows/infra-release.yml`, on a tag `infra-v<semver>`: tsc, jest, synth,
cfn-lint; then, when the repository variable `INFRA_PLAN` is `true`, CDK change sets
named `infra-<version>` for every `pdf-rag-*` stack. It never executes them. Review
and execute each one with SSO:

```bash
aws cloudformation describe-change-set --stack-name <stack> --change-set-name infra-<version> --profile pdf-rag
aws cloudformation execute-change-set  --stack-name <stack> --change-set-name infra-<version> --profile pdf-rag
```

GitHub settings for these jobs (environment `aws-production`):

| Name | Kind | Value |
|---|---|---|
| `AWS_SITE_DEPLOY_ROLE_ARN` | environment secret | output `SiteDeployRoleArn` of `pdf-rag-github` |
| `AWS_SITE_BUCKET` | environment secret | output `SiteBucketName` of `pdf-rag-site` |
| `AWS_DISTRIBUTION_ID` | environment secret | output `DistributionId` of `pdf-rag-site` |
| `AWS_STACK_CHANGESET_ROLE_ARN` | environment secret | output `ChangeSetRoleArn` of `pdf-rag-github` |
| `WEB_DEPLOY`, `INFRA_PLAN` | repository variables | `true` to turn on the deploy / plan jobs |
| `VITE_AUTH_ISSUER`, `VITE_AUTH_CLIENT_ID`, `VITE_AUTH_LOGIN_URL` | repository variables | outputs `Issuer`, `WebClientId`, `LoginUrl` of `pdf-rag-owner-auth` (public in the built app) |

The ARNs, the bucket name and the distribution id are secrets, not variables: they
hold the account id, and secrets are masked in the public logs.

## Map publish (operator, SSO; each publish needs the user's go)

The map build (P1) writes a generation to `/tank/map/<gen>/` on the C240: `meta.json`,
`docs.bin`, `tiles/`, `pages/`, and next to them `lookup.bin` and `build_report.*`. Only the
publish set goes to S3: `meta.json`, `docs.bin`, `tiles/`, `pages/`. Never `lookup.bin`
(server side only) or `build_report.*`. The staging copy therefore uses an INCLUDE filter
(a new file in the generation stays out until it is added here). `index.json` and
`meta.json` are the only JSON files of a generation; everything else is `.bin`. No GitHub
role can write `map/`.

First publish: g1 on 2026-12-16 by the coordinator (user's go) with this filter: 3,773
objects, 45 MB; `lookup.bin` gives 403 at CloudFront; `map/current.json` last.

Rules:

- Everything under `map/<gen>/` is immutable: `Cache-Control: public, max-age=31536000, immutable`.
  A changed map is a new generation, never an overwrite.
- `map/current.json` (for example `{"generation":"g1"}`) goes LAST, with
  `Cache-Control: no-cache`. The browser reads it before the first search. Server
  side, the matching pointer is `/tank/map/current` (plan §4.2).
- CloudFront does not compress `application/octet-stream`. The `.bin` files are
  therefore gzipped before the upload and stored with `Content-Encoding: gzip`.
  **Caution:** a client that reads a `.bin` file with HTTP Range requests gets
  ranges of the compressed bytes. If any reader uses Range requests on a file,
  upload that file raw (no gzip) instead.
- JSON files go up raw with `Content-Type: application/json`; CloudFront compresses them.
- Never `s3 sync --delete` under `map/`.

```bash
export AWS_PROFILE=pdf-rag AWS_REGION=us-east-1
GEN=g1
SRC=/tank/map/$GEN                      # the generation folder of the map build (P1 §4.1)
BUCKET=$(aws cloudformation describe-stacks --stack-name pdf-rag-site \
  --query "Stacks[0].Outputs[?OutputKey=='SiteBucketName'].OutputValue" --output text)
DIST=$(aws cloudformation describe-stacks --stack-name pdf-rag-site \
  --query "Stacks[0].Outputs[?OutputKey=='DistributionId'].OutputValue" --output text)

# 1. Stage a copy: the publish set only (include filter), .bin files gzipped
#    (gzip -n: no name or time in the header).
STAGE=$(mktemp -d)
rsync -a --include 'meta.json' --include 'docs.bin' --include 'tiles/***' --include 'pages/***' \
  --exclude '*' "$SRC/" "$STAGE/$GEN/"
test -z "$(find "$STAGE" -name 'lookup.bin' -o -name 'build_report*')"   # must print nothing and pass
# only .bin and .json files may go up (index.json and meta.json are the only JSON files)
test -z "$(find "$STAGE/$GEN" -type f ! -name '*.bin' ! -name '*.json')"
find "$STAGE/$GEN" -name '*.bin' -print0 | while IFS= read -r -d '' f; do
  gzip -9 -n -c "$f" > "$f.gz" && mv "$f.gz" "$f"
done

# 2. Upload: .bin (gzip) and the JSON files, both immutable. No --delete.
aws s3 sync "$STAGE/$GEN" "s3://$BUCKET/map/$GEN/" --exclude '*' --include '*.bin' \
  --content-type application/octet-stream --content-encoding gzip \
  --cache-control 'public, max-age=31536000, immutable' --no-progress
aws s3 sync "$STAGE/$GEN" "s3://$BUCKET/map/$GEN/" --exclude '*' --include '*.json' \
  --content-type application/json \
  --cache-control 'public, max-age=31536000, immutable' --no-progress

# 3. Check: object count and size; no lookup.bin.
aws s3 ls "s3://$BUCKET/map/$GEN/" --recursive --summarize | tail -2
aws s3 ls "s3://$BUCKET/map/$GEN/" --recursive | grep -c 'lookup.bin\|build_report' || true   # expect 0

# 4. Go live LAST: the pointer, no-cache, then invalidate only it.
printf '{"generation":"%s"}\n' "$GEN" > "$STAGE/current.json"
aws s3 cp "$STAGE/current.json" "s3://$BUCKET/map/current.json" \
  --content-type application/json --cache-control no-cache
aws cloudfront create-invalidation --distribution-id "$DIST" --paths /map/current.json
```

Roll back: upload `current.json` again with the previous generation. The old
generation stays in `map/<old>/`; remove it only after no client uses it.

## DNS at Cloudflare (`cf` CLI, zone `vampirevampirevampire.com`)

All records are CNAMEs with `proxied: false` (grey cloud). The zone apex has no CAA
record (checked 2026-12-15), so any CA may issue, ACM included. A CAA record added
later must allow `amazon.com`.

| Record | Target | When |
|---|---|---|
| 2 × `_<hash>.dtic…`, `_<hash>.auth.dtic…` | ACM validation values (`aws acm describe-certificate`) | after `pdf-rag-cert` starts; the stack completes when ACM reports ISSUED |
| `dtic` | output `CloudFrontDomain` of `pdf-rag-site` | after `pdf-rag-site` |
| `auth.dtic` | output `AuthCnameTarget` of `pdf-rag-owner-auth` | after `dtic` resolves and `pdf-rag:enableAuthDomain` is true (Cognito checks the parent) |

```bash
Z=vampirevampirevampire.com
BODY='{"type":"CNAME","name":"<name>","content":"<target>","proxied":false,"ttl":1,"comment":"pdf-rag"}'
cf dns records create -z $Z --body "$BODY" --dry-run     # show first
cf dns records create -z $Z --body "$BODY"               # with the go
cf dns records list -z $Z --name <full name>             # check
```

## Commands

```bash
cd infra
npm ci
npx tsc && npx jest                     # no AWS
CDK_DEFAULT_ACCOUNT=111111111111 npx cdk synth --quiet   # no AWS

# Read-only against the account (profile pdf-rag). --method template: no change set.
AWS_PROFILE=pdf-rag npx cdk diff --method template
```

## Update the bootstrap template after a CDK upgrade

```bash
npx cdk bootstrap --show-template > /tmp/bootstrap-new.yaml
diff /tmp/bootstrap-new.yaml bootstrap/bootstrap-template.yaml
```

Apply the 3 changes listed at the top of `bootstrap/bootstrap-template.yaml` to the
new template. Then show the diff to the user before `cdk bootstrap`.

## Extend the execution policy

`bootstrap/exec-policy.yaml` permits only the resource types of the stacks above, in
two managed policies (one managed policy holds at most 6,144 characters):
`pdf-rag-cfn-exec` (CloudFormation reads, SSM, S3, Cognito, budgets, IAM roles),
`pdf-rag-cfn-exec-edge` (ACM, CloudFront) and `pdf-rag-cfn-exec-api` (DynamoDB, Lambda,
API Gateway, logs, dashboard, alarms and SNS topics named `pdf-rag-*`, the worker IAM user). roman's HTTP API has no `project` tag:
it is protected by ARN (stack 0 parameter `ProtectedApiArns`: the API and `<api>/*`), like
roman's distribution (`ProtectedDistributionArns`). When a new resource type joins a pdf-rag
stack (P5: EC2, SSM, CloudWatch Logs), add its actions with a name or tag scope, run
IAM Access Analyzer `validate-policy`, check the size, and update stack 0 (with a
go). A new policy ARN also needs `cdk bootstrap` again with the full
`--cloudformation-execution-policies` list. Extend `pdf-rag-boundary` if a new
pdf-rag role needs the permission.
