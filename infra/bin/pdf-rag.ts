#!/usr/bin/env node
import { App, Environment, Stack, Tags } from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import { ApiStack } from '../lib/api-stack';
import { BudgetStack } from '../lib/budget-stack';
import { CertStack } from '../lib/cert-stack';
import { DashboardStack } from '../lib/dashboard-stack';
import { BOUNDARY_POLICY_NAME, PREFIX, PROJECT_TAG, REGION, siteCsp } from '../lib/config';
import { GithubDeployStack } from '../lib/github-deploy-stack';
import { OwnerAuthStack } from '../lib/owner-auth-stack';
import { QueryLogStack } from '../lib/query-log-stack';
import { SiteStack } from '../lib/site-stack';

const app = new App();

// The account comes from the CLI profile (AWS_PROFILE=pdf-rag). Never hard-code it:
// the repository is public.
const env: Environment = { account: process.env.CDK_DEFAULT_ACCOUNT, region: REGION };

function ctx(key: string): string | undefined {
  const v = app.node.tryGetContext(key);
  return v === undefined || v === '' ? undefined : String(v);
}
function required(key: string): string {
  const v = ctx(key);
  if (v === undefined) throw new Error(`cdk.json context '${key}' is missing`);
  return v;
}

Tags.of(app).add(PROJECT_TAG.key, PROJECT_TAG.value);

// Public names (cdk.json context, decided 2026-12-15).
const siteDomain = required('pdf-rag:siteDomain');
const authDomain = required('pdf-rag:authDomain');
const enableAuthDomain = ctx('pdf-rag:enableAuthDomain') === 'true';
const noindex = ctx('pdf-rag:noindex') !== 'false';

new QueryLogStack(app, 'QueryLog', { stackName: `${PREFIX}-query-log`, env });

const cert = new CertStack(app, 'Cert', { stackName: `${PREFIX}-cert`, env, siteDomain, authDomain });

// Owner sign-in lands on the query page (the web/ root): the production page and
// the Vite dev server. More https pages: -c appUrls=https://a/,https://b/
const devAppUrl = 'http://localhost:5175/'; // web/vite.config.ts DEV_PORT
const extraAppUrls = (ctx('appUrls') ?? '').split(',').map((u) => u.trim()).filter((u) => u !== '');
for (const u of extraAppUrls) {
  if (!u.startsWith('https://')) throw new Error(`appUrls entries must be https URLs, got '${u}'`);
}
const appUrls = [...new Set([`https://${siteDomain}/`, ...extraAppUrls, devAppUrl])];
const ownerAuth = new OwnerAuthStack(app, 'OwnerAuth', {
  stackName: `${PREFIX}-owner-auth`,
  env,
  callbackUrls: appUrls,
  logoutUrls: appUrls,
  // Only after siteDomain resolves (Cognito checks the parent): set
  // pdf-rag:enableAuthDomain to true in cdk.json (deploy order step 4).
  authDomain: enableAuthDomain ? { domainName: authDomain, certificate: cert.certificate } : undefined,
});

const api = new ApiStack(app, 'Api', {
  stackName: `${PREFIX}-api`,
  env,
  userPoolId: ownerAuth.userPool.userPoolId,
  userPoolClientId: ownerAuth.client.userPoolClientId,
});

const site = new SiteStack(app, 'Site', {
  stackName: `${PREFIX}-site`,
  env,
  siteDomain,
  certificate: cert.certificate,
  contentSecurityPolicy: siteCsp(REGION, authDomain),
  noindex,
  apiDomain: api.apiDomain,
});

new DashboardStack(app, 'Dashboard', {
  stackName: `${PREFIX}-dashboard`,
  env,
  apiId: api.api.apiId,
  functionName: api.fn.functionName,
  distributionId: site.distribution.distributionId,
});

new GithubDeployStack(app, 'GithubDeploy', {
  stackName: `${PREFIX}-github`,
  env,
  githubEnvironment: ctx('githubEnvironment'),
  site: { bucketName: site.bucket.bucketName, distributionId: site.distribution.distributionId },
});

// The budget stack exists only when both values are given on the command line:
//   cdk deploy Budget -c budgetUsd=NN -c budgetEmail=ADDRESS
const budgetUsd = ctx('budgetUsd');
const budgetEmail = ctx('budgetEmail');
if (budgetUsd !== undefined && budgetEmail !== undefined) {
  const monthlyUsd = Number(budgetUsd);
  if (!Number.isFinite(monthlyUsd) || monthlyUsd <= 0) {
    throw new Error(`budgetUsd must be a positive number, got '${budgetUsd}'`);
  }
  // The alarms (L0) read the site distribution id from pdf-rag-site (an existing export). Deploy this
  // stack alone: `cdk deploy Budget --exclusively ...`, or CDK deploys its dependencies too.
  new BudgetStack(app, 'Budget', {
    stackName: `${PREFIX}-budget`,
    env,
    monthlyUsd,
    email: budgetEmail,
    distributionId: site.distribution.distributionId,
    // functionName: the default `${PREFIX}-api` (the fixed name in ApiStack); no import from pdf-rag-api.
  });
}

// Every role that a pdf-rag stack creates gets the permissions boundary.
// The CloudFormation execution policy (bootstrap/exec-policy.yaml) refuses a role without it.
for (const child of app.node.children) {
  if (child instanceof Stack) {
    iam.PermissionsBoundary.of(child).apply(
      iam.ManagedPolicy.fromManagedPolicyName(child, 'Boundary', BOUNDARY_POLICY_NAME),
    );
  }
}
