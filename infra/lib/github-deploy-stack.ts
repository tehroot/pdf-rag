import { Duration, Stack, StackProps } from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import { Construct } from 'constructs';
import {
  BOOTSTRAP_QUALIFIER,
  GITHUB_DEPLOY_ENVIRONMENT,
  GITHUB_REPO,
  GITHUB_SUB_PREFIX,
  PREFIX,
} from './config';

export interface GithubDeployStackProps extends StackProps {
  /** GitHub environment that may assume the role. Default: aws-production. */
  readonly githubEnvironment?: string;
}

/**
 * The role that a GitHub Actions deploy job assumes through OIDC.
 *
 * - Trust: only a job in the GitHub environment `aws-production` of this
 *   repository (immutable subject with owner and repository ids). The
 *   environment has a required reviewer (tehroot) and accepts only the tags
 *   `infra-v*` and `web-v*` (repository settings; docs/runs/ci-aws-prep).
 *   Same pattern as tehroot/roman_imagery_pipeline (decision D-a).
 * - The OIDC provider already exists in the account (owned by the roman stack
 *   `roman-sky-cicd`). This stack imports it by ARN and never changes it.
 * - The role can only assume the CDK bootstrap roles of qualifier `pdfrag`.
 *   The real limit on what a deploy can create is the CloudFormation execution
 *   policy `pdf-rag-cfn-exec` (bootstrap/exec-policy.yaml).
 */
export class GithubDeployStack extends Stack {
  public readonly role: iam.Role;

  constructor(scope: Construct, id: string, props: GithubDeployStackProps = {}) {
    super(scope, id, props);

    const provider = iam.OpenIdConnectProvider.fromOpenIdConnectProviderArn(
      this,
      'GithubOidc',
      this.formatArn({
        service: 'iam',
        region: '',
        resource: 'oidc-provider',
        resourceName: 'token.actions.githubusercontent.com',
      }),
    );

    const environment = props.githubEnvironment ?? GITHUB_DEPLOY_ENVIRONMENT;
    const subject = `${GITHUB_SUB_PREFIX}:environment:${environment}`;

    this.role = new iam.Role(this, 'DeployRole', {
      roleName: `${PREFIX}-github-deploy`,
      description: `GitHub Actions OIDC deploy role for ${GITHUB_REPO}, environment ${environment}`,
      maxSessionDuration: Duration.hours(1),
      assumedBy: new iam.WebIdentityPrincipal(provider.openIdConnectProviderArn, {
        StringEquals: {
          'token.actions.githubusercontent.com:aud': 'sts.amazonaws.com',
          'token.actions.githubusercontent.com:sub': subject,
        },
      }),
    });

    // deploy + file-publishing only. Not `lookup`: it has ReadOnlyAccess on the
    // whole SHARED account (S3 objects included) and this app does no context
    // lookups. Not `image-publishing`: this app has no Docker assets.
    const bootstrapRoles = ['deploy', 'file-publishing'].map((kind) =>
      this.formatArn({
        service: 'iam',
        region: '',
        resource: 'role',
        resourceName: `cdk-${BOOTSTRAP_QUALIFIER}-${kind}-role-${this.account}-${this.region}`,
      }),
    );
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'AssumePdfRagBootstrapRolesOnly',
        actions: ['sts:AssumeRole', 'sts:TagSession'],
        resources: bootstrapRoles,
      }),
    );
  }
}
