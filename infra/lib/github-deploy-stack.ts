import { CfnOutput, Duration, Stack, StackProps } from 'aws-cdk-lib';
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
  /** GitHub environment that may assume the roles. Default: aws-production. */
  readonly githubEnvironment?: string;
  /**
   * The site bucket name and distribution id (outputs of pdf-rag-site). When set,
   * the stack also has the site deploy role. Plain strings: this stack holds the
   * deploy access, outside the app stacks (roman's cicd split).
   */
  readonly site?: { bucketName: string; distributionId: string };
}

/**
 * GitHub Actions access to AWS (roman's roman-sky-cicd model, decision Q5).
 *
 * Both roles trust only jobs in the GitHub environment `aws-production` of this
 * repository (immutable subject with owner and repository ids). The environment
 * has a required reviewer (tehroot) and accepts only the tags `infra-v*` and
 * `web-v*`. The OIDC provider is imported (owned by roman-sky-cicd).
 *
 * - pdf-rag-github-deploy: CDK change sets for pdf-rag-* stacks, NEVER executes.
 *   The user reviews and executes each change set with SSO.
 * - pdf-rag-site-deploy: writes the web/ build under site/ and invalidates the
 *   distribution. It can never write map/ (the operator publishes map/ with SSO).
 */
export class GithubDeployStack extends Stack {
  public readonly changeSetRole: iam.Role;
  public readonly siteDeployRole?: iam.Role;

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
    const trust = () =>
      new iam.WebIdentityPrincipal(provider.openIdConnectProviderArn, {
        StringEquals: {
          'token.actions.githubusercontent.com:aud': 'sts.amazonaws.com',
          'token.actions.githubusercontent.com:sub': subject,
        },
      });
    const bootstrapRole = (kind: string) =>
      this.formatArn({
        service: 'iam',
        region: '',
        resource: 'role',
        resourceName: `cdk-${BOOTSTRAP_QUALIFIER}-${kind}-role-${this.account}-${this.region}`,
      });

    // ---- change sets only ----
    this.changeSetRole = new iam.Role(this, 'DeployRole', {
      roleName: `${PREFIX}-github-deploy`,
      description: `GitHub Actions (${GITHUB_REPO}, environment ${environment}): CDK change sets for pdf-rag-* stacks; never executes`,
      maxSessionDuration: Duration.hours(1),
      assumedBy: trust(),
    });
    const pdfRagStacks = this.formatArn({ service: 'cloudformation', resource: 'stack', resourceName: `${PREFIX}-*/*` });
    this.changeSetRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'PlanPdfRagStacks',
        actions: [
          'cloudformation:CreateChangeSet',
          'cloudformation:DescribeChangeSet',
          'cloudformation:DeleteChangeSet',
          'cloudformation:ListChangeSets',
          'cloudformation:DescribeStacks',
          'cloudformation:DescribeStackEvents',
          'cloudformation:DescribeEvents',
          'cloudformation:GetTemplate',
          'cloudformation:GetTemplateSummary',
        ],
        resources: [pdfRagStacks],
      }),
    );
    this.changeSetRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'PublishTemplates',
        actions: ['sts:AssumeRole', 'sts:TagSession'],
        resources: [bootstrapRole('file-publishing')],
      }),
    );
    this.changeSetRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'ReadStagedTemplates', // CloudFormation reads the TemplateURL with the caller's rights
        actions: ['s3:GetObject'],
        resources: [`arn:${this.partition}:s3:::cdk-${BOOTSTRAP_QUALIFIER}-assets-${this.account}-${this.region}/*`],
      }),
    );
    this.changeSetRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'ReadBootstrapVersion',
        actions: ['ssm:GetParameter', 'ssm:GetParameters'],
        resources: [
          this.formatArn({
            service: 'ssm',
            resource: 'parameter',
            resourceName: `cdk-bootstrap/${BOOTSTRAP_QUALIFIER}/version`,
          }),
        ],
      }),
    );
    this.changeSetRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'PassExecRoleToCloudFormation', // the change set runs with pdf-rag-cfn-exec when executed
        actions: ['iam:PassRole'],
        resources: [bootstrapRole('cfn-exec')],
        conditions: { StringEquals: { 'iam:PassedToService': 'cloudformation.amazonaws.com' } },
      }),
    );
    this.changeSetRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'NeverExecute',
        effect: iam.Effect.DENY,
        actions: [
          'cloudformation:ExecuteChangeSet',
          'cloudformation:CreateStack',
          'cloudformation:UpdateStack',
          'cloudformation:DeleteStack',
          'cloudformation:RollbackStack',
          'cloudformation:ContinueUpdateRollback',
          'cloudformation:CreateStackRefactor',
          'cloudformation:ExecuteStackRefactor',
        ],
        resources: ['*'],
      }),
    );
    new CfnOutput(this, 'ChangeSetRoleArn', { value: this.changeSetRole.roleArn });

    // ---- site deploy ----
    if (props.site) {
      const bucketArn = `arn:${this.partition}:s3:::${props.site.bucketName}`;
      this.siteDeployRole = new iam.Role(this, 'SiteDeployRole', {
        roleName: `${PREFIX}-site-deploy`,
        description: `GitHub Actions (${GITHUB_REPO}, environment ${environment}): publish web/ to site/, invalidate the distribution`,
        maxSessionDuration: Duration.hours(1),
        assumedBy: trust(),
      });
      this.siteDeployRole.addToPolicy(
        new iam.PolicyStatement({
          sid: 'ListSiteOnly',
          actions: ['s3:ListBucket'],
          resources: [bucketArn],
          conditions: { StringLike: { 's3:prefix': ['site/*', 'site'] } },
        }),
      );
      this.siteDeployRole.addToPolicy(
        new iam.PolicyStatement({
          sid: 'WriteSite',
          actions: ['s3:PutObject', 's3:DeleteObject'],
          resources: [`${bucketArn}/site/*`],
        }),
      );
      this.siteDeployRole.addToPolicy(
        new iam.PolicyStatement({
          sid: 'NeverWriteMap', // the map publish set: operator with SSO only
          effect: iam.Effect.DENY,
          actions: ['s3:PutObject', 's3:DeleteObject'],
          resources: [`${bucketArn}/map/*`],
        }),
      );
      this.siteDeployRole.addToPolicy(
        new iam.PolicyStatement({
          sid: 'InvalidateThisDistribution',
          actions: ['cloudfront:CreateInvalidation', 'cloudfront:GetInvalidation'],
          resources: [
            this.formatArn({
              service: 'cloudfront',
              region: '',
              resource: 'distribution',
              resourceName: props.site.distributionId,
            }),
          ],
        }),
      );
      new CfnOutput(this, 'SiteDeployRoleArn', { value: this.siteDeployRole.roleArn });
    }
  }
}
