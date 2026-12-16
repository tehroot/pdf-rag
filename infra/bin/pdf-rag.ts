#!/usr/bin/env node
import { App, Environment, Stack, Tags } from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import { BudgetStack } from '../lib/budget-stack';
import { BOUNDARY_POLICY_NAME, PREFIX, PROJECT_TAG, REGION } from '../lib/config';
import { GithubDeployStack } from '../lib/github-deploy-stack';
import { OwnerAuthStack } from '../lib/owner-auth-stack';
import { QueryLogStack } from '../lib/query-log-stack';

const app = new App();

// The account comes from the CLI profile (AWS_PROFILE=pdf-rag). Never hard-code it:
// the repository is public.
const env: Environment = { account: process.env.CDK_DEFAULT_ACCOUNT, region: REGION };

function ctx(key: string): string | undefined {
  const v = app.node.tryGetContext(key);
  return v === undefined || v === '' ? undefined : String(v);
}

Tags.of(app).add(PROJECT_TAG.key, PROJECT_TAG.value);

new GithubDeployStack(app, 'GithubDeploy', {
  stackName: `${PREFIX}-github`,
  env,
  githubEnvironment: ctx('githubEnvironment'),
});

new QueryLogStack(app, 'QueryLog', { stackName: `${PREFIX}-query-log`, env });

// Owner sign-in lands on the query page (the web/ root). The dev server is always
// allowed. Add the production page when its subdomain exists (not chosen yet):
//   cdk deploy OwnerAuth -c appUrls=https://<subdomain>/
// The same list is used for the callback and the logout URLs.
const devAppUrl = 'http://localhost:5173/';
const prodAppUrls = (ctx('appUrls') ?? '').split(',').map((u) => u.trim()).filter((u) => u !== '');
for (const u of prodAppUrls) {
  if (!u.startsWith('https://')) throw new Error(`appUrls entries must be https URLs, got '${u}'`);
}
const appUrls = [...prodAppUrls, devAppUrl];
new OwnerAuthStack(app, 'OwnerAuth', {
  stackName: `${PREFIX}-owner-auth`,
  env,
  callbackUrls: appUrls,
  logoutUrls: appUrls,
});

// The budget stack exists only when both values are given on the command line:
//   cdk deploy pdf-rag-budget -c budgetUsd=NN -c budgetEmail=ADDRESS
const budgetUsd = ctx('budgetUsd');
const budgetEmail = ctx('budgetEmail');
if (budgetUsd !== undefined && budgetEmail !== undefined) {
  const monthlyUsd = Number(budgetUsd);
  if (!Number.isFinite(monthlyUsd) || monthlyUsd <= 0) {
    throw new Error(`budgetUsd must be a positive number, got '${budgetUsd}'`);
  }
  new BudgetStack(app, 'Budget', { stackName: `${PREFIX}-budget`, env, monthlyUsd, email: budgetEmail });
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
