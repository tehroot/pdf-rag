import { App, Stack } from 'aws-cdk-lib';
import { Match, Template } from 'aws-cdk-lib/assertions';
import * as iam from 'aws-cdk-lib/aws-iam';
import { BudgetStack } from '../lib/budget-stack';
import { BOUNDARY_POLICY_NAME } from '../lib/config';
import { GithubDeployStack } from '../lib/github-deploy-stack';
import { OwnerAuthStack } from '../lib/owner-auth-stack';
import { QueryLogStack } from '../lib/query-log-stack';

const env = { account: '111111111111', region: 'us-east-1' };

function withBoundary<T extends Stack>(stack: T): T {
  iam.PermissionsBoundary.of(stack).apply(
    iam.ManagedPolicy.fromManagedPolicyName(stack, 'Boundary', BOUNDARY_POLICY_NAME),
  );
  return stack;
}

describe('GithubDeployStack', () => {
  test('default: trusts the imported OIDC provider, aud + immutable environment sub', () => {
    const t = Template.fromStack(withBoundary(new GithubDeployStack(new App(), 'G', { env })));
    t.resourceCountIs('AWS::IAM::OIDCProvider', 0); // never create a provider
    t.resourceCountIs('Custom::AWSCDKOpenIdConnectProvider', 0);
    t.hasResourceProperties('AWS::IAM::Role', {
      RoleName: 'pdf-rag-github-deploy',
      MaxSessionDuration: 3600,
      AssumeRolePolicyDocument: {
        Statement: [
          {
            Action: 'sts:AssumeRoleWithWebIdentity',
            Effect: 'Allow',
            Principal: { Federated: Match.anyValue() },
            Condition: {
              StringEquals: {
                'token.actions.githubusercontent.com:aud': 'sts.amazonaws.com',
                'token.actions.githubusercontent.com:sub':
                  'repo:tehroot@1651982/pdf-rag@1245363012:environment:aws-production',
              },
            },
          },
        ],
      },
    });
  });

  test('boundary and provider ARN (partition token, so compared as JSON)', () => {
    const t = Template.fromStack(withBoundary(new GithubDeployStack(new App(), 'G', { env })));
    const role = Object.values(t.findResources('AWS::IAM::Role'))[0] as any;
    expect(JSON.stringify(role.Properties.PermissionsBoundary)).toMatch(/:iam::111111111111:policy\/pdf-rag-boundary"/);
    expect(JSON.stringify(role.Properties.AssumeRolePolicyDocument.Statement[0].Principal.Federated)).toMatch(
      /:iam::111111111111:oidc-provider\/token\.actions\.githubusercontent\.com"/,
    );
  });

  test('another environment name changes only the last sub segment', () => {
    const t = Template.fromStack(new GithubDeployStack(new App(), 'G', { env, githubEnvironment: 'aws' }));
    t.hasResourceProperties('AWS::IAM::Role', {
      AssumeRolePolicyDocument: {
        Statement: [
          Match.objectLike({
            Condition: {
              StringEquals: Match.objectLike({
                'token.actions.githubusercontent.com:sub': 'repo:tehroot@1651982/pdf-rag@1245363012:environment:aws',
              }),
            },
          }),
        ],
      },
    });
  });

  test('permissions: only sts on the cdk-pdfrag bootstrap roles', () => {
    const t = Template.fromStack(new GithubDeployStack(new App(), 'G', { env }));
    const policies = t.findResources('AWS::IAM::Policy');
    const statements = Object.values(policies).flatMap((p: any) => p.Properties.PolicyDocument.Statement);
    expect(statements).toHaveLength(1);
    expect(statements[0].Action).toEqual(['sts:AssumeRole', 'sts:TagSession']);
    expect(statements[0].Resource).toHaveLength(2);
    const joined = JSON.stringify(statements[0].Resource);
    expect(joined).toContain('cdk-pdfrag-deploy-role-');
    expect(joined).toContain('cdk-pdfrag-file-publishing-role-');
    expect(joined).not.toContain('lookup-role'); // ReadOnlyAccess on the shared account
    for (const arn of statements[0].Resource) {
      expect(JSON.stringify(arn)).toMatch(/:iam::111111111111:role\/cdk-pdfrag-[a-z-]+-role-111111111111-us-east-1"/);
    }
    t.resourceCountIs('AWS::IAM::ManagedPolicy', 0);
  });
});

describe('QueryLogStack', () => {
  const t = Template.fromStack(new QueryLogStack(new App(), 'Q', { env }));

  test('private, encrypted, versioned, no expiry, retained', () => {
    t.hasResource('AWS::S3::Bucket', {
      DeletionPolicy: 'Retain',
      UpdateReplacePolicy: 'Retain',
      Properties: {
        BucketName: 'pdf-rag-query-log-111111111111-us-east-1',
        PublicAccessBlockConfiguration: {
          BlockPublicAcls: true,
          BlockPublicPolicy: true,
          IgnorePublicAcls: true,
          RestrictPublicBuckets: true,
        },
        OwnershipControls: { Rules: [{ ObjectOwnership: 'BucketOwnerEnforced' }] },
        BucketEncryption: {
          ServerSideEncryptionConfiguration: [{ ServerSideEncryptionByDefault: { SSEAlgorithm: 'AES256' } }],
        },
        VersioningConfiguration: { Status: 'Enabled' },
      },
    });
    const rules = (Object.values(t.findResources('AWS::S3::Bucket'))[0] as any).Properties
      .LifecycleConfiguration.Rules;
    expect(rules).toHaveLength(1);
    expect(rules[0].ExpirationInDays).toBeUndefined();
    expect(rules[0].NoncurrentVersionExpiration).toBeUndefined();
    expect(rules[0].AbortIncompleteMultipartUpload).toEqual({ DaysAfterInitiation: 7 });
  });

  test('TLS only (deny without SecureTransport, deny below TLS 1.2)', () => {
    t.hasResourceProperties('AWS::S3::BucketPolicy', {
      PolicyDocument: {
        Statement: Match.arrayWith([
          Match.objectLike({ Effect: 'Deny', Condition: { Bool: { 'aws:SecureTransport': 'false' } } }),
          Match.objectLike({ Effect: 'Deny', Condition: { NumericLessThan: { 's3:TlsVersion': 1.2 } } }),
        ]),
      },
    });
  });
});

describe('OwnerAuthStack', () => {
  const t = Template.fromStack(
    new OwnerAuthStack(new App(), 'O', {
      env,
      callbackUrls: ['https://search.example.invalid/', 'http://localhost:5173/'],
      logoutUrls: ['https://search.example.invalid/', 'http://localhost:5173/'],
    }),
  );

  test('pool: admin-only sign-up, TOTP required, no SMS, protected', () => {
    t.hasResource('AWS::Cognito::UserPool', {
      DeletionPolicy: 'Retain',
      Properties: {
        UserPoolName: 'pdf-rag-owner',
        AdminCreateUserConfig: { AllowAdminCreateUserOnly: true },
        MfaConfiguration: 'ON',
        EnabledMfas: ['SOFTWARE_TOKEN_MFA'],
        DeletionProtection: 'ACTIVE',
      },
    });
    t.resourceCountIs('AWS::Cognito::UserPoolDomain', 0); // no domain until D1
    t.hasResourceProperties('AWS::Cognito::UserPoolGroup', { GroupName: 'owner' });
  });

  test('client: public, code grant only, 15 min tokens, revocation on', () => {
    t.hasResourceProperties('AWS::Cognito::UserPoolClient', {
      ClientName: 'pdf-rag-web',
      GenerateSecret: false,
      AllowedOAuthFlows: ['code'],
      AllowedOAuthFlowsUserPoolClient: true,
      ExplicitAuthFlows: ['ALLOW_REFRESH_TOKEN_AUTH'],
      AccessTokenValidity: 15,
      IdTokenValidity: 15,
      TokenValidityUnits: Match.objectLike({ AccessToken: 'minutes', IdToken: 'minutes' }),
      EnableTokenRevocation: true,
      PreventUserExistenceErrors: 'ENABLED',
      CallbackURLs: ['https://search.example.invalid/', 'http://localhost:5173/'],
      LogoutURLs: ['https://search.example.invalid/', 'http://localhost:5173/'],
    });
  });
});

describe('BudgetStack', () => {
  test('filtered by the project tag, two e-mail alerts', () => {
    const t = Template.fromStack(
      new BudgetStack(new App(), 'B', { env, monthlyUsd: 10, email: 'alerts@example.com' }),
    );
    t.hasResourceProperties('AWS::Budgets::Budget', {
      Budget: {
        BudgetName: 'pdf-rag-monthly',
        BudgetType: 'COST',
        TimeUnit: 'MONTHLY',
        BudgetLimit: { Amount: 10, Unit: 'USD' },
        CostFilters: { TagKeyValue: ['user:project$pdf-rag'] },
      },
      NotificationsWithSubscribers: Match.arrayWith([
        Match.objectLike({ Notification: Match.objectLike({ NotificationType: 'ACTUAL', Threshold: 80 }) }),
        Match.objectLike({ Notification: Match.objectLike({ NotificationType: 'FORECASTED', Threshold: 100 }) }),
      ]),
      ResourceTags: [{ Key: 'project', Value: 'pdf-rag' }],
    });
  });
});
