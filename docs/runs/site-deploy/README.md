# Run: public site deploy (S3 + CloudFront, Cognito domain, release workflows)

Branch `infra/site-deploy` (from `main` at 7d389c6). Started 2026-12-15 by worker C.
Decision D1 is closed: AWS edge (S3 + CloudFront), Cloudflare = DNS only. The model is
tehroot/roman_imagery_pipeline (`infra/README.md` §4a–§6, `skymap-release.yml`,
`cicd.yaml`), read only. Reference for the stacks: [infra/README.md](../../../infra/README.md).

## Overview

```mermaid
flowchart TD
  S1["S1 stack 0: exec policies + boundary"] --> S2["S2 bootstrap: 2 exec policy ARNs"]
  S2 --> S3["S3 pdf-rag-cert + 2 validation CNAMEs → ISSUED"]
  S3 --> S4["S4 pdf-rag-site + CNAME dtic"]
  S4 --> S5["S5 OwnerAuth: auth.dtic domain + CNAME auth.dtic"]
  S4 --> S6["S6 pdf-rag-github: change-set role + site deploy role"]
  S6 --> S7["S7 GitHub: environment secrets + repository variables"]
  S5 --> S8["S8 owner sign-in test (user)"]
  S7 --> S9["S9 first web-v* release (later, with the user)"]
```

## Decisions (2026-12-15, through the coordinator)

| # | Decision |
|---|---|
| Q1 | Security headers: a CloudFront response headers policy (roman's header set). CSP `connect-src` adds the Cognito issuer and `auth.dtic.…`. The web/ session tests the CSP with the built app |
| Q2 | PriceClass_100 |
| Q3 | Cognito custom domain only, no prefix domain |
| Q4 | `X-Robots-Tag: noindex, nofollow` until launch |
| Q5 | `pdf-rag-github-deploy` creates change sets only; the user executes them with SSO |
| Q6 | web/ scripts: `lint`, `format:check`, `test`, `build` (`build` = `tsc -b && vite build`) |
| Map | The operator uploads the map publish set with SSO; `map/current.json` last, no-cache; `.bin` files gzipped with `Content-Encoding: gzip` (infra/README.md "Map publish") |

## Findings during the build of the code

1. **Managed policy size.** The extended execution policy was 7,400 characters;
   the limit is 6,144. It is now two policies: `pdf-rag-cfn-exec` (4,620) and
   `pdf-rag-cfn-exec-edge` (2,875, ACM + CloudFront). The bootstrap must run again
   with both ARNs (S2).
2. **Cross-stack references use `Fn::GetStackOutput`** (this CDK version), which
   CloudFormation resolves with the execution role. Added
   `cloudformation:DescribeStacks` on `stack/pdf-rag-*` to the execution policy.
3. **`UserPoolDomain.cloudFrontEndpoint` adds a custom resource** (a Lambda function
   and a role). The stack uses the CloudFormation attribute `CloudFrontDistribution`
   (as roman), so no Lambda is needed.
4. **The web/ dev server port is 5175** (`web/vite.config.ts`), not 5173. The Cognito
   callback and logout URLs change to `http://localhost:5175/` in S5.
5. **zizmor: no dependency cache in a release workflow** (cache poisoning).
   `web-release.yml` and `infra-release.yml` set `package-manager-cache: false`.
6. **CloudFront OAC and response headers policies have no tags and no name in their
   ARN.** The execution policy cannot limit these actions to pdf-rag. Accepted: only
   a change set that the user reviews and executes runs them.
7. **CDK change sets without the deploy role.** `pdf-rag-github-deploy` cannot
   assume `cdk-pdfrag-deploy-role` (that role can execute change sets). The CDK CLI
   then uses the job's own credentials. This path is not tested yet: the first
   `infra-v*` tag tests it, and it can only create change sets.
8. **gzip and HTTP Range requests.** A pre-gzipped `.bin` file read with Range
   requests gives ranges of the compressed bytes. Worker A must confirm that no
   reader uses Range requests before the first map publish.

9. **(S1) An IAM managed policy `Description` is immutable.** A change forces a
   replacement, which fails on the fixed name. The boundary keeps its original text.
10. **(S3) CloudFormation requests an ACM certificate without tags**, describes it,
    then tags it. `RequestCertificate` is now limited by `acm:DomainNames` (the two
    site names); describe and list-tags have no tag condition.
11. **(S4) CloudFormation reads the tags of a CloudFront function** for its ARN:
    `cloudfront:ListTagsForResource` (+ Tag/Untag) on `function/pdf-rag-*`. A failed
    create leaves a `RETAIN` bucket behind (DELETE_SKIPPED); it was empty (0
    versions) and was deleted before the retry.
12. **(S5) A Cognito custom domain needs `cloudfront:UpdateDistribution`** on a
    distribution ARN of the account (CloudTrail: "CloudFront UpdateDistribution
    permission is required to create a custom domain"); the service authorization
    reference does not list it. **roman's distribution has no tags at all**, so the
    stack-name deny did not protect it, and the tag-on-create allows could have tagged
    roman's distribution, or replace the `project=roman-sky` tag of roman's certificate
    (correction from the coordinator, checked: only the distribution has no tags).
    CloudTrail (24 h, coordinator): no such call on roman's resources. Now: UpdateDistribution allowed on `*`;
    an explicit deny of UpdateDistribution on the ARNs in the stack 0 parameter
    `ProtectedDistributionArns` (roman's, given at deploy time, not committed);
    Delete/Tag/Untag denied on every distribution without `project=pdf-rag`; no
    tag-on-create allow for ACM or CloudFront (a NEW certificate or distribution
    needs a short-lived one). IAM simulator on the live role: `distribution/*`
    allowed, roman's distribution explicit deny.

## Validation (local, 2026-12-15)

| Check | Result |
|---|---|
| `jest` | 17 passed (new: change-set role, site deploy role, certificate, bucket policy, distribution, headers, SPA function run on sample paths, Cognito domain) |
| `cdk synth` (all stacks, auth domain on and off) | pass |
| `cfn-lint` 1.63.0: 6 synthesized templates + `exec-policy.yaml` | 0 findings |
| IAM Access Analyzer `validate-policy`: `pdf-rag-boundary`, `pdf-rag-cfn-exec`, `pdf-rag-cfn-exec-edge` | 0 findings |
| policy sizes (6,144 limit) | 1,703 / 4,620 / 2,875 |
| actionlint 1.7.12 (all workflows) | 0 findings |
| zizmor 1.33.1 (all workflows) | 0 findings |
| shellcheck (`web-scan-dist.sh`) | 0 findings |
| `web-scan-dist.sh` on a real `web/` build | pass; on a sample with `map/`, a `.bin`, `10.40.0.167` and `vector-store`: fails (as it must) |
| `cf dns records list` (zone, `dtic`) | works; no `dtic` record yet |

## Steps that need the user's go

`export AWS_PROFILE=pdf-rag AWS_REGION=us-east-1`. `<ACCOUNT>` = the account id.

| Step | Effect | Command | Status |
|---|---|---|---|
| S1 | stack 0 (since S5 with `--parameter-overrides ProtectedDistributionArns=<roman's distribution ARN>`): new policy `pdf-rag-cfn-exec-edge`; `pdf-rag-cfn-exec` and `pdf-rag-boundary` change (the boundary now allows change sets + site deploy, no longer the deploy role) | `aws cloudformation deploy --stack-name pdf-rag-cdk-exec --template-file infra/bootstrap/exec-policy.yaml --capabilities CAPABILITY_NAMED_IAM --tags project=pdf-rag` | **done 2026-12-15**: first run rolled back (finding 9), second UPDATE_COMPLETE |
| S2 | the execution role gets both policies | `npx cdk bootstrap aws://<ACCOUNT>/us-east-1 --template bootstrap/bootstrap-template.yaml --qualifier pdfrag --toolkit-stack-name CDKToolkit-pdfrag --cloudformation-execution-policies arn:aws:iam::<ACCOUNT>:policy/pdf-rag-cfn-exec,arn:aws:iam::<ACCOUNT>:policy/pdf-rag-cfn-exec-edge --termination-protection --tags project=pdf-rag` | **done**: execution role has `pdf-rag-cfn-exec` + `pdf-rag-cfn-exec-edge` |
| S3 | certificate request; the deploy waits for DNS. Cloudflare: 2 validation CNAMEs from `aws acm describe-certificate` | `npx cdk deploy Cert` (in the background), then `cf dns records create` × 2 | **done**: 2 tries rolled back (finding 10); third: 2 validation CNAMEs (DNS only), ISSUED, CREATE_COMPLETE |
| S4 | bucket, OAC, distribution, headers policy, SPA function. Cloudflare: CNAME `dtic` → `CloudFrontDomain` | `npx cdk diff --method template Site`, `npx cdk deploy Site`, `cf dns records create` | **done**: first try rolled back (finding 11; the RETAIN bucket stayed, empty, deleted); second CREATE_COMPLETE. `dtic` → `d199qqqqsrm7un.cloudfront.net`. Check: TLS ok, http → https 301, 6 security headers with worker B's CSP, 403 (site/ empty) |
| S5 | Cognito domain `auth.dtic.…`; callback/logout `http://localhost:5173/` → `5175`. Cloudflare: CNAME `auth.dtic` → `AuthCnameTarget` | set `pdf-rag:enableAuthDomain` to true in `cdk.json`; `npx cdk diff --method template OwnerAuth`, `npx cdk deploy OwnerAuth`, `cf dns records create` | **done**: 3 tries rolled back (finding 12); fourth OK. `auth.dtic` → `d21dgdgk6es07x.cloudfront.net`. Domain ACTIVE; login page 200; an unknown redirect_uri → `/error?error=redirect_mismatch` |
| S6 | `pdf-rag-github-deploy` → change sets only; new role `pdf-rag-site-deploy` | `npx cdk diff --method template GithubDeploy`, `npx cdk deploy GithubDeploy` | **done**. Live simulation: site role put `site/` allowed, put/delete `map/` explicit deny, query log implicit deny; plan role CreateChangeSet allowed, ExecuteChangeSet explicit deny, deploy role and `roman-sky` implicit deny |
| S7 | GitHub environment secrets (4) and repository variables (`VITE_AUTH_*`; `WEB_DEPLOY`, `INFRA_PLAN` stay off until the first release) | `gh secret set <NAME> --env aws-production --repo tehroot/pdf-rag`, `gh variable set <NAME> --repo tehroot/pdf-rag` | **done**: 4 secrets (values never printed), `VITE_AUTH_ISSUER`, `VITE_AUTH_CLIENT_ID`, `VITE_AUTH_LOGIN_URL`; `WEB_DEPLOY`, `INFRA_PLAN` not set (off) |
| S8 | owner sign-in: temporary password (e-mail) → new password → TOTP enrollment at `https://auth.dtic.…` | the user, in a browser | after S5 |

## Cost

The ledger ("Cluster Build Ledger") has no AWS line. CloudFront pay-as-you-go has an
always-free tier per month: 1 TB out, 10 M requests, 2 M function invocations. ACM
public certificates and the Cognito custom domain cost \$0. S3: the site is under
1 GB; the map set costs \$0.023 per GB-month (size from P1). Expected: under \$1 a month
at low traffic. The \$10 budget stays.
