# infra/: AWS baseline for pdf-rag (CDK, TypeScript)

This folder holds the AWS resources of pdf-rag that do not depend on decision D1
(edge and hosting): the GitHub deploy role, the query log bucket, the owner sign-in
pool and the pdf-rag budget. The broker, the edge, CloudFront and EC2 wait for D1.

The execution log (what ran, when, and the results) is
[docs/runs/ci-aws-prep/README.md](../docs/runs/ci-aws-prep/README.md).

## Rules (shared account)

The account is SHARED with the roman project. It is also the Organizations
management account.

- Every resource has the name prefix `pdf-rag-` and the tag `project=pdf-rag`.
  Exception: the CDK bootstrap fixes its own names (`cdk-pdfrag-*`,
  `CDKToolkit-pdfrag`). They carry the tag.
- Never change or delete a resource that a pdf-rag stack did not create. The roman
  stacks (`roman-*`), their roles, Lambdas, budgets, SNS topics and the GitHub OIDC
  provider are read only.
- The repository is PUBLIC. Do not commit the account id, an e-mail address or an
  ARN that contains the account id. The CLI profile gives the account at deploy
  time; per-deploy values come from `-c key=value`.
- No bootstrap, deploy or account setting change without the user's go. Show
  `cdk diff` (or the exact command) first.

## Permission chain

```mermaid
flowchart LR
  GH["GitHub Actions job<br/>environment aws-production<br/>(reviewer tehroot; tags infra-v*, web-v*)"]
  OIDC["OIDC provider<br/>token.actions.githubusercontent.com<br/>(roman-sky-cicd owns it: import only)"]
  GDR["pdf-rag-github-deploy<br/>boundary pdf-rag-boundary"]
  DR["cdk-pdfrag-deploy-role<br/>CFN writes: stack/pdf-rag-* only<br/>deny: stack/pdf-rag-cdk-exec"]
  FPR["cdk-pdfrag-file-publishing-role<br/>staging bucket only"]
  CFN[CloudFormation]
  EXR["cdk-pdfrag-cfn-exec-role<br/>policy pdf-rag-cfn-exec"]
  R["pdf-rag resources<br/>S3 pdf-rag-*, Cognito tag project=pdf-rag,<br/>budget pdf-rag-*, IAM role pdf-rag-* + boundary"]
  ROMAN["roman resources"]

  GH -- "id token (aud sts.amazonaws.com, sub)" --> OIDC --> GDR
  GDR -- "sts:AssumeRole" --> DR
  GDR -- "sts:AssumeRole" --> FPR
  DR -- "iam:PassRole" --> CFN --> EXR --> R
  EXR -. "denied: name, tag, or stack-name tag of another stack" .-> ROMAN
  DR -. "denied: not stack/pdf-rag-*" .-> ROMAN
```

Tap points (where each control attaches):

| Control | Attaches to | Defined in |
|---|---|---|
| `sub` = `repo:tehroot@1651982/pdf-rag@1245363012:environment:aws-production` (immutable form: owner and repository ids) | trust of `pdf-rag-github-deploy` | `lib/github-deploy-stack.ts`, `lib/config.ts` |
| required reviewer `tehroot`; only tags `infra-v*`, `web-v*` may deploy | GitHub environment `aws-production` | repository settings (run doc, step G7) |
| assume only `deploy` + `file-publishing` (no `lookup`: it has ReadOnlyAccess on the whole account) | `pdf-rag-github-deploy` policy and `pdf-rag-boundary` | `lib/github-deploy-stack.ts`, `bootstrap/exec-policy.yaml` |
| CloudFormation writes only on `stack/pdf-rag-*`; deny on `stack/pdf-rag-cdk-exec` | `cdk-pdfrag-deploy-role` | `bootstrap/bootstrap-template.yaml` (customized) |
| resource scope (S3 names, Cognito tags, budget names, IAM role names + boundary) | `cdk-pdfrag-cfn-exec-role` | `bootstrap/exec-policy.yaml` |
| Cognito pools of other stacks (for example `roman-sky-users`) | explicit deny on the `aws:cloudformation:stack-name` tag | `bootstrap/exec-policy.yaml` |

## Stacks

| Order | Stack | Tool | Resources | Waits on |
|---|---|---|---|---|
| 0 | `pdf-rag-cdk-exec` | `aws cloudformation deploy` | managed policies `pdf-rag-cfn-exec`, `pdf-rag-boundary` | go |
| 1 | `CDKToolkit-pdfrag` | `cdk bootstrap --template bootstrap/bootstrap-template.yaml` | staging bucket, ECR repo (empty), 5 roles, SSM version parameter | go, stack 0 |
| 2 | `pdf-rag-github` (`GithubDeploy`) | `cdk deploy` | role `pdf-rag-github-deploy` | go, GitHub settings (G7) |
| 3 | `pdf-rag-query-log` (`QueryLog`) | `cdk deploy` | bucket `pdf-rag-query-log-<account>-us-east-1` | go |
| 4 | `pdf-rag-owner-auth` (`OwnerAuth`) | `cdk deploy [-c appUrls=https://<subdomain>/]` | user pool `pdf-rag-owner`, client `pdf-rag-web`, group `owner` | go |
| 5 | `pdf-rag-budget` (`Budget`) | `cdk deploy -c budgetUsd=N -c budgetEmail=ADDRESS` | budget `pdf-rag-monthly` | go, D-b, D-e |

`cdk` commands select a stack by its construct id (the name in brackets).

### Resource settings

| Resource | Settings | Reason |
|---|---|---|
| `pdf-rag-github-deploy` | OIDC trust, `aud` + `sub` StringEquals on the environment `aws-production` (immutable sub), 1 h sessions, boundary | least privilege; the pattern of `roman_imagery_pipeline` (D-a); no deploy workflow yet. A deploy job needs `environment: aws-production` and `permissions: id-token: write` |
| query log bucket | block public access, BucketOwnerEnforced, SSE-S3, TLS ≥ 1.2 only, versioning, RETAIN; lifecycle: abort incomplete multipart uploads after 7 days only | public-search-v1 §4.6; no expiry until D7 |
| `pdf-rag-owner` pool | Essentials plan (same tier as `roman-sky-users`), no self sign-up, TOTP MFA required (no SMS), password ≥ 14, recovery by e-mail, deletion protection, RETAIN | corpus-map-heatmap-v1 §5.2 (A1) |
| `pdf-rag-web` client | public (no secret), authorization code grant (PKCE), scopes openid/email/profile, access + ID token 15 min, refresh 12 h, revocation on, user-existence errors hidden; callback = logout = the query page: `http://localhost:5173/` always, plus the `-c appUrls` https pages (production subdomain not chosen yet); no domain until D1 | `oidc-client-ts` in `web/`; sign-in lands on the query page (user, 2026-12-15) |
| group `owner` | the one owner user | the broker checks the group |
| `pdf-rag-monthly` | COST, MONTHLY, filter `user:project$pdf-rag`, e-mail at 80 % actual and 100 % forecast | sees cost only after the `project` cost allocation tag is active |

## Commands

```bash
cd infra
npm ci
npx tsc && npx jest                     # 9 tests, no AWS
CDK_DEFAULT_ACCOUNT=111111111111 npx cdk synth --quiet   # no AWS

# Read-only against the account (profile pdf-rag). --method template: no change set.
AWS_PROFILE=pdf-rag npx cdk diff --method template
```

Deploy commands (each needs the user's go) are in the execution doc.

## Update the bootstrap template after a CDK upgrade

```bash
npx cdk bootstrap --show-template > /tmp/bootstrap-new.yaml
diff /tmp/bootstrap-new.yaml bootstrap/bootstrap-template.yaml
```

Apply the 3 changes listed at the top of `bootstrap/bootstrap-template.yaml` to the
new template. Then show the diff to the user before `cdk bootstrap`.

## Extend the execution policy

`bootstrap/exec-policy.yaml` permits only the resource types of the stacks above.
When a new resource type joins a pdf-rag stack (P5: EC2, SSM, CloudWatch Logs), add
its actions with a name or tag scope, run IAM Access Analyzer `validate-policy`, and
update stack 0 (with a go). Also extend `pdf-rag-boundary` if a new pdf-rag role
needs the permission.
