import { App, Stack } from 'aws-cdk-lib';
import { Match, Template } from 'aws-cdk-lib/assertions';
import * as iam from 'aws-cdk-lib/aws-iam';
import { ApiStack, MAX_HELD_LAMBDAS, ROUTE_LIMITS } from '../lib/api-stack';
import { ALARMS, BudgetStack } from '../lib/budget-stack';
import { CertStack } from '../lib/cert-stack';
import { DashboardStack } from '../lib/dashboard-stack';
import { BOUNDARY_POLICY_NAME, siteCsp } from '../lib/config';
import { GithubDeployStack } from '../lib/github-deploy-stack';
import { OwnerAuthStack } from '../lib/owner-auth-stack';
import { QueryLogStack } from '../lib/query-log-stack';
import { SiteStack } from '../lib/site-stack';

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

  function statementsOf(t: Template, roleName: string): any[] {
    const roles = t.findResources('AWS::IAM::Role', { Properties: { RoleName: roleName } });
    const roleId = Object.keys(roles)[0];
    const policies = Object.values(t.findResources('AWS::IAM::Policy')).filter((p: any) =>
      JSON.stringify(p.Properties.Roles).includes(roleId),
    );
    return policies.flatMap((p: any) => p.Properties.PolicyDocument.Statement);
  }

  test('change-set role: plans pdf-rag-* stacks, never executes, no deploy/lookup role', () => {
    const t = Template.fromStack(new GithubDeployStack(new App(), 'G', { env }));
    const st = statementsOf(t, 'pdf-rag-github-deploy');
    const bySid = Object.fromEntries(st.map((s) => [s.Sid, s]));
    expect(bySid.PlanPdfRagStacks.Action).toContain('cloudformation:CreateChangeSet');
    expect(bySid.PlanPdfRagStacks.Action).not.toContain('cloudformation:ExecuteChangeSet');
    expect(JSON.stringify(bySid.PlanPdfRagStacks.Resource)).toContain(':stack/pdf-rag-*/*');
    expect(bySid.NeverExecute.Effect).toBe('Deny');
    expect(bySid.NeverExecute.Action).toEqual(
      expect.arrayContaining([
        'cloudformation:ExecuteChangeSet',
        'cloudformation:CreateStack',
        'cloudformation:UpdateStack',
        'cloudformation:DeleteStack',
      ]),
    );
    expect(bySid.PassExecRoleToCloudFormation.Condition).toEqual({
      StringEquals: { 'iam:PassedToService': 'cloudformation.amazonaws.com' },
    });
    const all = JSON.stringify(st);
    expect(all).toContain('cdk-pdfrag-file-publishing-role-');
    expect(all).not.toContain('cdk-pdfrag-deploy-role-'); // it can execute change sets
    expect(all).not.toContain('lookup-role'); // ReadOnlyAccess on the shared account
    t.resourceCountIs('AWS::IAM::Role', 1); // no site: no site deploy role
  });

  test('site deploy role: site/ only, map/ denied, this distribution only', () => {
    const t = Template.fromStack(
      withBoundary(
        new GithubDeployStack(new App(), 'G', {
          env,
          site: { bucketName: 'pdf-rag-site-111111111111-us-east-1', distributionId: 'E2EXAMPLE' },
        }),
      ),
    );
    t.resourceCountIs('AWS::IAM::Role', 2);
    const st = statementsOf(t, 'pdf-rag-site-deploy');
    const bySid = Object.fromEntries(st.map((s) => [s.Sid, s]));
    expect(JSON.stringify(bySid.WriteSite.Resource)).toContain('pdf-rag-site-111111111111-us-east-1/site/*');
    expect(bySid.NeverWriteMap.Effect).toBe('Deny');
    expect(JSON.stringify(bySid.NeverWriteMap.Resource)).toContain('/map/*');
    expect(bySid.ListSiteOnly.Condition).toEqual({ StringLike: { 's3:prefix': ['site/*', 'site'] } });
    expect(JSON.stringify(bySid.InvalidateThisDistribution.Resource)).toContain('distribution/E2EXAMPLE');
    expect(JSON.stringify(st)).not.toMatch(/"s3:\*"|cloudfront:\*/);
    for (const role of Object.values(t.findResources('AWS::IAM::Role')) as any[]) {
      expect(JSON.stringify(role.Properties.PermissionsBoundary)).toContain('policy/pdf-rag-boundary');
    }
  });
});

describe('CertStack + SiteStack', () => {
  const app = new App();
  const cert = new CertStack(app, 'C', {
    env,
    siteDomain: 'dtic.example.com',
    authDomain: 'auth.dtic.example.com',
  });
  const site = new SiteStack(app, 'S', {
    env,
    siteDomain: 'dtic.example.com',
    certificate: cert.certificate,
    contentSecurityPolicy: siteCsp('us-east-1', 'auth.dtic.example.com'),
    noindex: true,
  });
  const tc = Template.fromStack(cert);
  const ts = Template.fromStack(site);

  test('certificate: site + login names, DNS validation', () => {
    tc.hasResourceProperties('AWS::CertificateManager::Certificate', {
      DomainName: 'dtic.example.com',
      SubjectAlternativeNames: ['auth.dtic.example.com'],
      ValidationMethod: 'DNS',
    });
  });

  test('bucket: private, TLS only, versioned with 30-day noncurrent expiry, retained', () => {
    ts.hasResource('AWS::S3::Bucket', {
      DeletionPolicy: 'Retain',
      Properties: Match.objectLike({
        BucketName: 'pdf-rag-site-111111111111-us-east-1',
        PublicAccessBlockConfiguration: {
          BlockPublicAcls: true,
          BlockPublicPolicy: true,
          IgnorePublicAcls: true,
          RestrictPublicBuckets: true,
        },
        VersioningConfiguration: { Status: 'Enabled' },
      }),
    });
  });

  test('bucket policy: CloudFront reads site/*, map/*, pages/* of this distribution only', () => {
    const pol = Object.values(ts.findResources('AWS::S3::BucketPolicy'))[0] as any;
    const st = pol.Properties.PolicyDocument.Statement;
    const read = st.find((s: any) => s.Sid === 'CloudFrontReadsSiteMapPagesOnly');
    expect(read.Action).toBe('s3:GetObject');
    expect(read.Principal).toEqual({ Service: 'cloudfront.amazonaws.com' });
    const res = JSON.stringify(read.Resource);
    expect(res).toContain('/site/*');
    expect(res).toContain('/map/*');
    expect(res).toContain('/pages/*');
    expect(res).not.toContain('/log/'); // the query log is never served
    expect(res).not.toMatch(/"\/\*"/); // never the whole bucket
    expect(read.Condition.StringEquals['AWS:SourceArn']).toBeDefined();
    // no other Allow (CDK's own OAC grant is suppressed by the imported view)
    expect(st.filter((s: any) => s.Effect === 'Allow')).toHaveLength(1);
  });

  test('distribution: alias, TLS 1.2_2021, PriceClass_100, site + map origins, SPA fallback on default only', () => {
    const d = (Object.values(ts.findResources('AWS::CloudFront::Distribution'))[0] as any).Properties
      .DistributionConfig;
    expect(d.Aliases).toEqual(['dtic.example.com']);
    expect(d.ViewerCertificate.MinimumProtocolVersion).toBe('TLSv1.2_2021');
    expect(d.PriceClass).toBe('PriceClass_100');
    expect(d.HttpVersion).toBe('http2and3');
    expect(d.CustomErrorResponses).toBeUndefined(); // would hide missing map files
    const originPaths = d.Origins.map((o: any) => o.OriginPath ?? '');
    expect(originPaths.sort()).toEqual(['', '/site']);
    expect(d.DefaultCacheBehavior.FunctionAssociations).toHaveLength(1);
    expect(d.DefaultCacheBehavior.ViewerProtocolPolicy).toBe('redirect-to-https');
    expect(d.CacheBehaviors.map((b: any) => b.PathPattern)).toEqual(['/map/*', '/pages/*']); // no API: no /api/*
    for (const b of d.CacheBehaviors) {
      expect(b.FunctionAssociations).toBeUndefined();
      expect(b.ResponseHeadersPolicyId).toEqual(d.DefaultCacheBehavior.ResponseHeadersPolicyId);
    }
  });

  test('headers: HSTS, nosniff, DENY, referrer policy, CSP with Cognito, noindex', () => {
    const p = (Object.values(ts.findResources('AWS::CloudFront::ResponseHeadersPolicy'))[0] as any).Properties
      .ResponseHeadersPolicyConfig;
    const sh = p.SecurityHeadersConfig;
    expect(sh.StrictTransportSecurity).toMatchObject({ AccessControlMaxAgeSec: 31536000, IncludeSubdomains: true });
    expect(sh.FrameOptions.FrameOption).toBe('DENY');
    expect(sh.ContentTypeOptions.Override).toBe(true);
    expect(sh.ReferrerPolicy.ReferrerPolicy).toBe('strict-origin-when-cross-origin');
    const csp = sh.ContentSecurityPolicy.ContentSecurityPolicy;
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).toContain('https://cognito-idp.us-east-1.amazonaws.com');
    expect(csp).toContain('https://auth.dtic.example.com');
    expect(p.CustomHeadersConfig.Items).toEqual([
      { Header: 'X-Robots-Tag', Value: 'noindex, nofollow', Override: true },
    ]);
  });

  test('SPA function: extensionless paths -> /index.html', () => {
    const f = (Object.values(ts.findResources('AWS::CloudFront::Function'))[0] as any).Properties;
    expect(f.Name).toBe('pdf-rag-site-spa');
    // run the function code on sample requests
    const handler = new Function(`${f.FunctionCode}; return handler;`)();
    const run = (uri: string) => handler({ request: { uri } }).uri;
    expect(run('/')).toBe('/index.html');
    expect(run('/search')).toBe('/index.html');
    expect(run('/page/abc/12')).toBe('/index.html');
    expect(run('/assets/index-abc123.js')).toBe('/assets/index-abc123.js');
    expect(run('/favicon.svg')).toBe('/favicon.svg');
    // never for the API or the bucket paths (today /api/search must not become index.html)
    expect(run('/api/search')).toBe('/api/search');
    expect(run('/api/page/abc/3')).toBe('/api/page/abc/3');
    expect(run('/map/g1/tiles/0/0/0')).toBe('/map/g1/tiles/0/0/0');
    expect(run('/pages/abc/3/512')).toBe('/pages/abc/3/512');
  });

  test('query log: anonymous records expire after 90 days, account records are kept', () => {
    const b = (Object.values(ts.findResources('AWS::S3::Bucket'))[0] as any).Properties;
    const rules = b.LifecycleConfiguration.Rules;
    const anon = rules.find((r: any) => r.Id === 'anonymous-query-log-90d');
    expect(anon).toMatchObject({ Prefix: 'log/anonymous/', ExpirationInDays: 90, Status: 'Enabled' });
    expect(rules.filter((r: any) => r.ExpirationInDays !== undefined)).toHaveLength(1);
  });
});

describe('ApiStack + Site /api/* + Dashboard', () => {
  const app = new App();
  const cert = new CertStack(app, 'C', { env, siteDomain: 'dtic.example.com', authDomain: 'auth.dtic.example.com' });
  const api = new ApiStack(app, 'A', { env, userPoolId: 'us-east-1_TEST', userPoolClientId: 'client' });
  const site = new SiteStack(app, 'S', {
    env,
    siteDomain: 'dtic.example.com',
    certificate: cert.certificate,
    contentSecurityPolicy: siteCsp('us-east-1', 'auth.dtic.example.com'),
    noindex: true,
    apiDomain: api.apiDomain,
  });
  const dash = new DashboardStack(app, 'D', {
    env,
    apiId: api.api.apiId,
    functionName: api.fn.functionName,
    distributionId: site.distribution.distributionId,
  });
  for (const st of [api, site]) {
    iam.PermissionsBoundary.of(st).apply(iam.ManagedPolicy.fromManagedPolicyName(st, 'Boundary', BOUNDARY_POLICY_NAME));
  }
  const ta = Template.fromStack(api);
  const ts = Template.fromStack(site);

  test('job table: on demand, TTL, sparse KEYS_ONLY index dispatch-lease, protected', () => {
    ta.hasResource('AWS::DynamoDB::Table', {
      DeletionPolicy: 'Retain',
      Properties: Match.objectLike({
        TableName: 'pdf-rag-jobs',
        BillingMode: 'PAY_PER_REQUEST',
        DeletionProtectionEnabled: true,
        TimeToLiveSpecification: { AttributeName: 'ttl', Enabled: true },
        KeySchema: [{ AttributeName: 'id', KeyType: 'HASH' }],
        GlobalSecondaryIndexes: [
          {
            IndexName: 'dispatch-lease',
            KeySchema: [
              { AttributeName: 'dispatch', KeyType: 'HASH' },
              { AttributeName: 'lease_until', KeyType: 'RANGE' },
            ],
            Projection: { ProjectionType: 'KEYS_ONLY' },
          },
        ],
      }),
    });
  });

  test('Lambda: Python 3.13 arm64, 10 s, origin check enforced, secrets from NoEcho parameters', () => {
    const fn = (Object.values(ta.findResources('AWS::Lambda::Function'))[0] as any).Properties;
    expect(fn).toMatchObject({ Runtime: 'python3.13', Architectures: ['arm64'], Timeout: 10, Handler: 'pdfrag_cloud.api.handler' });
    expect(fn.Environment.Variables).toMatchObject({ WAIT_S: '5', PAGE_WAIT_S: '0', OVERLAY_WAIT_S: '0' });
    expect(fn.Environment.Variables.ORIGIN_CHECK).toBe('enforce');
    expect(fn.Environment.Variables.ORIGIN_SECRET).toEqual({ Ref: 'OriginSecret' });
    expect(fn.Environment.Variables.ANON_KEY_SECRET).toEqual({ Ref: 'AnonKeySecret' });
    const params = ta.toJSON().Parameters;
    expect(params.OriginSecret).toMatchObject({ NoEcho: true, MinLength: 32 });
    expect(params.AnonKeySecret).toMatchObject({ NoEcho: true, MinLength: 32 });
  });

  test('HTTP API: 5 routes, no authorizer, a throttle on each route', () => {
    const keys = Object.values(ta.findResources('AWS::ApiGatewayV2::Route')).map((r: any) => r.Properties.RouteKey);
    expect(keys.sort()).toEqual(
      [
        'GET /api/health',
        'GET /api/jobs/{id}',
        'GET /api/overlay/{request_id}/{doc_id}/{page}',
        'GET /api/page/{doc_id}/{page}',
        'POST /api/search',
      ].sort(),
    );
    ta.resourceCountIs('AWS::ApiGatewayV2::Authorizer', 0);
    ta.hasResourceProperties('AWS::ApiGatewayV2::Stage', {
      StageName: '$default',
      DefaultRouteSettings: { ThrottlingBurstLimit: 20, ThrottlingRateLimit: 10 },
    });
  });

  test('route throttles: every route limited; held Lambdas sum(burst + rate x hold) <= 7 (finding 16)', () => {
    const stage = (Object.values(ta.findResources('AWS::ApiGatewayV2::Stage'))[0] as any).Properties;
    const keys = Object.values(ta.findResources('AWS::ApiGatewayV2::Route')).map((r: any) => r.Properties.RouteKey);
    expect(Object.keys(stage.RouteSettings).sort()).toEqual(keys.sort());
    let held = 0;
    for (const k of keys) {
      const rs = stage.RouteSettings[k];
      expect(rs).toEqual({ ThrottlingBurstLimit: ROUTE_LIMITS[k].burst, ThrottlingRateLimit: ROUTE_LIMITS[k].rate });
      expect(rs.ThrottlingBurstLimit).toBeGreaterThanOrEqual(1);
      held += rs.ThrottlingBurstLimit + rs.ThrottlingRateLimit * ROUTE_LIMITS[k].holdS;
    }
    expect(held).toBeLessThanOrEqual(MAX_HELD_LAMBDAS + 1e-9);
    // the search hold time covers its wait: WAIT_S + 1 s
    const fn = (Object.values(ta.findResources('AWS::Lambda::Function'))[0] as any).Properties;
    expect(ROUTE_LIMITS['POST /api/search'].holdS).toBeGreaterThanOrEqual(Number(fn.Environment.Variables.WAIT_S) + 1);
  });

  test('worker user: table, its index, pages/ and log/ only; no access key; boundary', () => {
    ta.resourceCountIs('AWS::IAM::AccessKey', 0);
    const user = Object.values(ta.findResources('AWS::IAM::User'))[0] as any;
    expect(user.Properties.UserName).toBe('pdf-rag-search-worker');
    expect(JSON.stringify(user.Properties.PermissionsBoundary)).toContain('policy/pdf-rag-boundary');
    const pol = Object.values(ta.findResources('AWS::IAM::Policy')).find((p: any) => p.Properties.Users) as any;
    const st = pol.Properties.PolicyDocument.Statement;
    const actions = st.flatMap((s: any) => [].concat(s.Action));
    expect(actions.sort()).toEqual(['dynamodb:GetItem', 'dynamodb:Query', 'dynamodb:UpdateItem', 's3:PutObject'].sort());
    const s3 = JSON.stringify(st.find((s: any) => s.Sid === 'PagesAndQueryLog').Resource);
    expect(s3).toContain('/pages/*');
    expect(s3).toContain('/log/*');
    expect(s3).not.toContain('/site/');
    expect(s3).not.toContain('/map/');
    expect(JSON.stringify(st.find((s: any) => s.Sid === 'FindClaimableJobs').Resource)).toContain('/index/dispatch-lease');
  });

  test('Lambda role: no write to S3, pages/ read only, boundary', () => {
    const role = (Object.values(ta.findResources('AWS::IAM::Role'))[0] as any).Properties;
    expect(role.RoleName).toBe('pdf-rag-api-lambda');
    expect(JSON.stringify(role.PermissionsBoundary)).toContain('policy/pdf-rag-boundary');
    const fnPol = Object.values(ta.findResources('AWS::IAM::Policy')).find((p: any) => p.Properties.Roles) as any;
    const acts = fnPol.Properties.PolicyDocument.Statement.flatMap((s: any) => [].concat(s.Action));
    expect(acts.filter((a: string) => a.startsWith('s3:'))).toEqual(['s3:GetObject', 's3:ListBucket']);
  });

  test('site /api/*: HTTPS origin with X-Origin-Verify, viewer address forwarded, no Host, no SPA', () => {
    const d = (Object.values(ts.findResources('AWS::CloudFront::Distribution'))[0] as any).Properties.DistributionConfig;
    const b = d.CacheBehaviors.find((x: any) => x.PathPattern === '/api/*');
    expect(b.FunctionAssociations).toBeUndefined();
    expect(b.AllowedMethods).toContain('POST');
    const o = d.Origins.find((x: any) => x.Id === b.TargetOriginId);
    expect(o.CustomOriginConfig.OriginProtocolPolicy).toBe('https-only');
    expect(o.OriginCustomHeaders).toEqual([{ HeaderName: 'X-Origin-Verify', HeaderValue: { Ref: 'OriginSecret' } }]);
    const orp = (Object.values(ts.findResources('AWS::CloudFront::OriginRequestPolicy'))[0] as any).Properties
      .OriginRequestPolicyConfig;
    expect(orp.HeadersConfig.Headers).toContain('CloudFront-Viewer-Address');
    expect(orp.HeadersConfig.Headers.map((h: string) => h.toLowerCase())).not.toContain('host');
    const cp = (Object.values(ts.findResources('AWS::CloudFront::CachePolicy'))[0] as any).Properties.CachePolicyConfig;
    expect(cp.MaxTTL).toBe(1);
    expect(cp.ParametersInCacheKeyAndForwardedToOrigin.HeadersConfig.Headers).toEqual(['Authorization']);
    expect(ts.toJSON().Parameters.OriginSecret).toMatchObject({ NoEcho: true });
  });

  test('dashboard pdf-rag-api exists', () => {
    Template.fromStack(dash).hasResourceProperties('AWS::CloudWatch::Dashboard', { DashboardName: 'pdf-rag-api' });
  });
});

describe('OwnerAuthStack custom domain', () => {
  test('auth domain uses the cert; CNAME target from the CFN attribute, no custom resource', () => {
    const app = new App();
    const cert = new CertStack(app, 'C', { env, siteDomain: 'dtic.example.com', authDomain: 'auth.dtic.example.com' });
    const auth = new OwnerAuthStack(app, 'O', {
      env,
      callbackUrls: ['http://localhost:5175/'],
      logoutUrls: ['http://localhost:5175/'],
      authDomain: { domainName: 'auth.dtic.example.com', certificate: cert.certificate },
    });
    const t = Template.fromStack(auth);
    t.hasResourceProperties('AWS::Cognito::UserPoolDomain', {
      Domain: 'auth.dtic.example.com',
      CustomDomainConfig: { CertificateArn: Match.anyValue() },
    });
    t.resourceCountIs('AWS::Lambda::Function', 0);
    t.resourceCountIs('Custom::AWS', 0);
    expect(JSON.stringify(t.toJSON().Outputs.AuthCnameTarget.Value)).toContain('CloudFrontDistribution');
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
      callbackUrls: ['https://search.example.invalid/', 'http://localhost:5175/'],
      logoutUrls: ['https://search.example.invalid/', 'http://localhost:5175/'],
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
    t.hasResourceProperties('AWS::Cognito::UserPoolGroup', { GroupName: 'members' });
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
      CallbackURLs: ['https://search.example.invalid/', 'http://localhost:5175/'],
      LogoutURLs: ['https://search.example.invalid/', 'http://localhost:5175/'],
    });
  });
});

describe('BudgetStack', () => {
  const budget = () =>
    Template.fromStack(
      new BudgetStack(new App(), 'B', { env, monthlyUsd: 10, email: 'alerts@example.com', distributionId: 'E2TESTDIST' }),
    );

  test('filtered by the project tag, two e-mail alerts', () => {
    const t = budget();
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

  test('L0 alarms (api-limits-v2 §7): one pdf-rag topic, one e-mail subscription, A1-A3', () => {
    const t = budget();
    t.resourceCountIs('AWS::SNS::Topic', 1);
    t.hasResourceProperties('AWS::SNS::Topic', { TopicName: 'pdf-rag-alarms' });
    t.resourceCountIs('AWS::SNS::Subscription', 1);
    t.hasResourceProperties('AWS::SNS::Subscription', { Protocol: 'email', Endpoint: 'alerts@example.com' });
    t.resourceCountIs('AWS::CloudWatch::Alarm', 3);
    const topic = { Ref: Match.stringLikeRegexp('^Alarms') };
    const common = {
      ComparisonOperator: 'GreaterThanThreshold',
      EvaluationPeriods: 1,
      TreatMissingData: 'notBreaching',
      AlarmActions: [topic],
      OKActions: [topic],
    };
    t.hasResourceProperties('AWS::CloudWatch::Alarm', {
      ...common,
      AlarmName: 'pdf-rag-api-invocations',
      Namespace: 'AWS/Lambda',
      MetricName: 'Invocations',
      Dimensions: [{ Name: 'FunctionName', Value: 'pdf-rag-api' }],
      Statistic: 'Sum',
      Period: 3600,
      Threshold: 5000,
    });
    t.hasResourceProperties('AWS::CloudWatch::Alarm', {
      ...common,
      AlarmName: 'pdf-rag-cdn-requests',
      Namespace: 'AWS/CloudFront',
      MetricName: 'Requests',
      Dimensions: Match.arrayWith([
        { Name: 'DistributionId', Value: 'E2TESTDIST' },
        { Name: 'Region', Value: 'Global' },
      ]),
      Statistic: 'Sum',
      Period: 3600,
      Threshold: 20000,
    });
    t.hasResourceProperties('AWS::CloudWatch::Alarm', {
      ...common,
      AlarmName: 'pdf-rag-api-concurrency',
      Namespace: 'AWS/Lambda',
      MetricName: 'ConcurrentExecutions',
      Dimensions: [{ Name: 'FunctionName', Value: 'pdf-rag-api' }],
      Statistic: 'Maximum',
      Period: 300,
      Threshold: 45,
    });
  });

  test('A3 sits above the route design rule (sum of held Lambdas), so it shows an overrun only', () => {
    expect(ALARMS.apiConcurrency.threshold).toBeGreaterThan(MAX_HELD_LAMBDAS);
  });

  test('the default function name of the alarms is the fixed ApiStack function name', () => {
    const api = new ApiStack(new App(), 'A', { env, userPoolId: 'us-east-1_TEST', userPoolClientId: 'client' });
    Template.fromStack(api).hasResourceProperties('AWS::Lambda::Function', { FunctionName: 'pdf-rag-api' });
  });
});
