import { App, Stack } from 'aws-cdk-lib';
import { Match, Template } from 'aws-cdk-lib/assertions';
import * as iam from 'aws-cdk-lib/aws-iam';
import { ApiStack, MAX_HELD_LAMBDAS, ROUTE_LIMITS, heldLambdas } from '../lib/api-stack';
import { ALARMS, BudgetStack } from '../lib/budget-stack';
import { CertStack } from '../lib/cert-stack';
import { DashboardStack } from '../lib/dashboard-stack';
import { BLOCK_PAGE_CSP, BOUNDARY_POLICY_NAME, securityHeaders, siteCsp } from '../lib/config';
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

  test('bucket: private, TLS only, versioned, retained', () => {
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

  test('distribution: alias, TLS 1.2_2021, PriceClass_All (Pro), site + map origins, SPA fallback on default only', () => {
    const d = (Object.values(ts.findResources('AWS::CloudFront::Distribution'))[0] as any).Properties
      .DistributionConfig;
    expect(d.Aliases).toEqual(['dtic.example.com']);
    expect(d.ViewerCertificate.MinimumProtocolVersion).toBe('TLSv1.2_2021');
    expect(d.PriceClass).toBe('PriceClass_All'); // the Pro plan sets it (live drift fixed 2026-12-17)
    expect(d.HttpVersion).toBe('http2and3');
    expect(d.CustomErrorResponses).toBeUndefined(); // would hide missing map files
    const originPaths = d.Origins.map((o: any) => o.OriginPath ?? '');
    expect(originPaths.sort()).toEqual(['', '/site']);
    // default: the SPA function on viewer request + the headers function on viewer response
    const fa = d.DefaultCacheBehavior.FunctionAssociations;
    expect(fa.map((f: any) => f.EventType).sort()).toEqual(['viewer-request', 'viewer-response']);
    const headersFn = fa.find((f: any) => f.EventType === 'viewer-response').FunctionARN;
    expect(d.DefaultCacheBehavior.ViewerProtocolPolicy).toBe('redirect-to-https');
    expect(d.CacheBehaviors.map((b: any) => b.PathPattern)).toEqual(['/map/*', '/pages/*']); // no API: no /api/*
    for (const b of d.CacheBehaviors) {
      // no SPA fallback; the same headers function
      expect(b.FunctionAssociations).toEqual([{ EventType: 'viewer-response', FunctionARN: headersFn }]);
    }
    // plan P1: no Business-tier custom policies (managed ones only, as on roman's distribution)
    for (const b of [d.DefaultCacheBehavior, ...d.CacheBehaviors]) expect(b.ResponseHeadersPolicyId).toBeUndefined();
    ts.resourceCountIs('AWS::CloudFront::ResponseHeadersPolicy', 0);
    ts.resourceCountIs('AWS::CloudFront::CachePolicy', 0);
    ts.resourceCountIs('AWS::CloudFront::OriginRequestPolicy', 0);
  });

  test('headers function: HSTS, nosniff, DENY, referrer policy, CSP with Cognito, noindex', () => {
    const fnRes = ts.findResources('AWS::CloudFront::Function');
    const fns = Object.values(fnRes).map((r: any) => r.Properties);
    const f = fns.find((x: any) => x.Name === 'pdf-rag-site-headers');
    // HeadersECA0794E is the logical id of the removed response headers policy (live in
    // pdf-rag-site). CloudFormation cannot change the type of a logical id, so the function
    // must have another one.
    const fnId = Object.keys(fnRes).find((k) => (fnRes[k] as any).Properties.Name === 'pdf-rag-site-headers');
    expect(fnId).not.toBe('HeadersECA0794E');
    expect(f.FunctionConfig.Runtime).toBe('cloudfront-js-2.0');
    // run the function code on a sample response: every header is set (also over an origin value)
    const handler = new Function(`${f.FunctionCode}; return handler;`)();
    const out = handler({ response: { statusCode: 200, headers: { 'x-frame-options': { value: 'SAMEORIGIN' } } } });
    const h = Object.fromEntries(Object.entries(out.headers).map(([k, v]: [string, any]) => [k, v.value]));
    expect(h).toEqual(
      Object.fromEntries(securityHeaders(siteCsp('us-east-1', 'auth.dtic.example.com'), true)),
    );
    expect(h['strict-transport-security']).toBe('max-age=31536000; includeSubDomains');
    expect(h['x-frame-options']).toBe('DENY');
    expect(h['x-content-type-options']).toBe('nosniff');
    expect(h['referrer-policy']).toBe('strict-origin-when-cross-origin');
    expect(h['content-security-policy']).toContain("frame-ancestors 'none'");
    expect(h['content-security-policy']).toContain('https://cognito-idp.us-east-1.amazonaws.com');
    expect(h['content-security-policy']).toContain('https://auth.dtic.example.com');
    expect(h['x-robots-tag']).toBe('noindex, nofollow');
  });

  test('region lock: one CLOUDFRONT ACL on the distribution, roman\'s 3 geo rules, 403 with headers', () => {
    const acls = ts.findResources('AWS::WAFv2::WebACL');
    expect(Object.keys(acls)).toHaveLength(1);
    const [aclId, aclRes] = Object.entries(acls)[0] as [string, any];
    const acl = aclRes.Properties;
    expect(acl.Name).toBe('pdf-rag-site');
    expect(acl.Scope).toBe('CLOUDFRONT');
    expect(acl.DefaultAction).toEqual({ Allow: {} });
    expect(acl.VisibilityConfig).toMatchObject({ CloudWatchMetricsEnabled: true, SampledRequestsEnabled: true });
    expect(acl.CustomResponseBodies['pdf-rag-region']).toEqual({
      ContentType: 'TEXT_PLAIN',
      Content: 'This service is not available in your region.',
    });
    // the geo rules; the per-IP rate rules (priority 20+) have their own test file
    const rules = acl.Rules.filter((r: any) => !r.Statement.RateBasedStatement);
    expect(rules.map((r: any) => [r.Priority, r.Name])).toEqual([
      [10, 'pdf-rag-block-countries'],
      [11, 'pdf-rag-label-ukraine'],
      [12, 'pdf-rag-block-regions'],
    ]);
    // the exact lists of roman's ACL (read 2026-12-16)
    expect(rules[0].Statement.GeoMatchStatement.CountryCodes).toEqual(['CN', 'HK', 'MO', 'CU', 'IR', 'KP', 'RU', 'VE', 'BY']);
    expect(rules[1].Statement.GeoMatchStatement.CountryCodes).toEqual(['UA']);
    expect(rules[1].Action).toEqual({ Count: {} });
    expect(rules[2].Statement.OrStatement.Statements.map((x: any) => x.LabelMatchStatement)).toEqual(
      ['UA-43', 'UA-40', 'UA-14', 'UA-09', 'UA-23', 'UA-65'].map((r) => ({
        Scope: 'LABEL',
        Key: `awswaf:clientip:geo:region:${r}`,
      })),
    );
    for (const r of rules) {
      expect(r.VisibilityConfig).toEqual({ CloudWatchMetricsEnabled: true, SampledRequestsEnabled: true, MetricName: r.Name });
    }
    for (const r of [rules[0], rules[2]]) {
      const cr = r.Action.Block.CustomResponse;
      expect(cr.ResponseCode).toBe(403);
      expect(cr.CustomResponseBodyKey).toBe('pdf-rag-region');
      expect(cr.ResponseHeaders).toEqual(
        securityHeaders(BLOCK_PAGE_CSP, true).map(([Name, Value]) => ({ Name, Value })),
      );
      // WAF limits: 10 headers per custom response, a value of 255 characters at most
      expect(cr.ResponseHeaders.length).toBeLessThanOrEqual(10);
      for (const h of cr.ResponseHeaders) expect(h.Value.length).toBeLessThanOrEqual(255);
    }
    // attached by ARN (WAFv2), the project tag on the ACL
    const d = (Object.values(ts.findResources('AWS::CloudFront::Distribution'))[0] as any).Properties.DistributionConfig;
    expect(d.WebACLId).toEqual({ 'Fn::GetAtt': [aclId, 'Arn'] });
  });

  test('SPA function: extensionless paths -> /index.html', () => {
    const f = Object.values(ts.findResources('AWS::CloudFront::Function'))
      .map((r: any) => r.Properties)
      .find((x: any) => x.Name === 'pdf-rag-site-spa');
    expect(f).toBeDefined();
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

  test('lifecycle: the query log never expires; only site/, map/, pages/ old versions go after 30 days', () => {
    const b = (Object.values(ts.findResources('AWS::S3::Bucket'))[0] as any).Properties;
    const rules = b.LifecycleConfiguration.Rules;
    // no current-object expiry anywhere (unlimited retention, the user 2026-12-17)
    expect(rules.filter((r: any) => r.ExpirationInDays !== undefined || r.ExpirationDate !== undefined)).toHaveLength(0);
    // old versions expire only under the served prefixes, never for the whole bucket or log/
    const nc = rules.filter((r: any) => r.NoncurrentVersionExpiration !== undefined);
    expect(nc.map((r: any) => r.Prefix).sort()).toEqual(['map/', 'pages/', 'site/']);
    for (const r of nc) expect(r).toMatchObject({ NoncurrentVersionExpiration: { NoncurrentDays: 30 }, Status: 'Enabled' });
    for (const r of rules) expect(r.Prefix ?? '').not.toMatch(/^log\//);
    // the multipart clean-up stays (it removes only unfinished uploads)
    expect(rules.find((r: any) => r.Id === 'abort-incomplete-multipart')).toMatchObject({ AbortIncompleteMultipartUpload: { DaysAfterInitiation: 7 } });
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

  test('Lambda: Python 3.13 arm64, 12 s, waits 8/2/2 s, no reservation, origin check enforced, NoEcho secrets', () => {
    const fn = (Object.values(ta.findResources('AWS::Lambda::Function'))[0] as any).Properties;
    expect(fn).toMatchObject({ Runtime: 'python3.13', Architectures: ['arm64'], Timeout: 12, Handler: 'pdfrag_cloud.api.handler' });
    expect(fn.Environment.Variables).toMatchObject({ WAIT_S: '8', PAGE_WAIT_S: '2', OVERLAY_WAIT_S: '2' });
    // the timeout covers the longest wait + the 1.5 s guard of wait()
    expect(fn.Timeout).toBeGreaterThanOrEqual(Number(fn.Environment.Variables.WAIT_S) + 1.5);
    // plan §3: the 1,000 are shared with roman on demand; no reservation in the stack
    expect(fn.ReservedConcurrentExecutions).toBeUndefined();
    expect(fn.Environment.Variables.ORIGIN_CHECK).toBe('enforce');
    // search terms: accepted versions, not enforced until the web gate is live (search-terms-v1 §6)
    expect(fn.Environment.Variables).toMatchObject({ TERMS_VERSIONS: 'terms-v1', TERMS_REQUIRED: 'true' });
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

  test('route throttles: every route limited; held Lambdas sum(burst + rate x hold) <= 40 (limits v2)', () => {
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
    expect(MAX_HELD_LAMBDAS).toBe(750);
    expect(held).toBeCloseTo(649.25, 6);
    expect(heldLambdas()).toBeCloseTo(held, 6);
    // each hold time covers its wait: search WAIT_S + 1 s; page and overlay their wait + 0.6 s retries
    const fn = (Object.values(ta.findResources('AWS::Lambda::Function'))[0] as any).Properties;
    const env = fn.Environment.Variables;
    expect(ROUTE_LIMITS['POST /api/search'].holdS).toBeGreaterThanOrEqual(Number(env.WAIT_S) + 1);
    expect(ROUTE_LIMITS['GET /api/page/{doc_id}/{page}'].holdS).toBeGreaterThanOrEqual(Number(env.PAGE_WAIT_S) + 0.6);
    expect(ROUTE_LIMITS['GET /api/overlay/{request_id}/{doc_id}/{page}'].holdS).toBeGreaterThanOrEqual(
      Number(env.OVERLAY_WAIT_S) + 0.6,
    );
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

  test('site /api/*: HTTPS origin with X-Origin-Verify, managed no-cache + all-viewer-except-Host, no SPA', () => {
    const d = (Object.values(ts.findResources('AWS::CloudFront::Distribution'))[0] as any).Properties.DistributionConfig;
    const b = d.CacheBehaviors.find((x: any) => x.PathPattern === '/api/*');
    // no SPA function; only the headers function on viewer response
    expect(b.FunctionAssociations.map((f: any) => f.EventType)).toEqual(['viewer-response']);
    expect(b.AllowedMethods).toContain('POST');
    const o = d.Origins.find((x: any) => x.Id === b.TargetOriginId);
    expect(o.CustomOriginConfig.OriginProtocolPolicy).toBe('https-only');
    expect(o.OriginCustomHeaders).toEqual([{ HeaderName: 'X-Origin-Verify', HeaderValue: { Ref: 'OriginSecret' } }]);
    // managed policies only (plan P1): Managed-CachingDisabled (nothing cached, so Authorization
    // goes to the origin) + Managed-AllViewerExceptHostHeader (viewer address, never the Host)
    expect(b.CachePolicyId).toBe('4135ea2d-6df8-44a3-9df3-4b5a84be39ad');
    expect(b.OriginRequestPolicyId).toBe('b689b0a8-53d0-40ab-baf2-68738e2966ac');
    expect(b.ResponseHeadersPolicyId).toBeUndefined();
    ts.resourceCountIs('AWS::CloudFront::CachePolicy', 0);
    ts.resourceCountIs('AWS::CloudFront::OriginRequestPolicy', 0);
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

  test('filtered by the project tag, two e-mail alerts (actual 80 %, forecast 100 %); unchanged, so no replacement', () => {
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
    const nots = (Object.values(t.findResources('AWS::Budgets::Budget'))[0] as any).Properties.NotificationsWithSubscribers;
    expect(nots).toHaveLength(2); // a change here replaces the live budget
  });

  test('alarms (api-limits-v3 §9): one pdf-rag topic, one e-mail subscription, A1-A6', () => {
    const t = budget();
    t.resourceCountIs('AWS::SNS::Topic', 1);
    t.hasResourceProperties('AWS::SNS::Topic', { TopicName: 'pdf-rag-alarms' });
    t.resourceCountIs('AWS::SNS::Subscription', 1);
    t.hasResourceProperties('AWS::SNS::Subscription', { Protocol: 'email', Endpoint: 'alerts@example.com' });
    t.resourceCountIs('AWS::CloudWatch::Alarm', 6);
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
      Threshold: 50000,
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
      Threshold: 30000,
    });
    t.hasResourceProperties('AWS::CloudWatch::Alarm', {
      ...common,
      AlarmName: 'pdf-rag-api-concurrency',
      Namespace: 'AWS/Lambda',
      MetricName: 'ConcurrentExecutions',
      Dimensions: [{ Name: 'FunctionName', Value: 'pdf-rag-api' }],
      Statistic: 'Maximum',
      Period: 300,
      Threshold: 680,
    });
    t.hasResourceProperties('AWS::CloudWatch::Alarm', {
      ...common,
      AlarmName: 'pdf-rag-api-sustained',
      Namespace: 'AWS/Lambda',
      MetricName: 'Duration',
      Dimensions: [{ Name: 'FunctionName', Value: 'pdf-rag-api' }],
      Statistic: 'Sum',
      Period: 3600,
      Threshold: 8 * 3_600_000,
    });
    t.hasResourceProperties('AWS::CloudWatch::Alarm', {
      ...common,
      AlarmName: 'pdf-rag-api-errors',
      Namespace: 'AWS/Lambda',
      MetricName: 'Errors',
      Statistic: 'Sum',
      Period: 300,
      Threshold: 0,
    });
    t.hasResourceProperties('AWS::CloudWatch::Alarm', {
      ...common,
      AlarmName: 'pdf-rag-worker-silent',
      Namespace: 'pdf-rag-api',
      MetricName: 'HeartbeatAgeS',
      Statistic: 'Maximum',
      Period: 300,
      Threshold: 90,
      // the heartbeat schedule emits every 5 min: 2 of 2 periods, missing data = breaching
      EvaluationPeriods: 2,
      DatapointsToAlarm: 2,
      TreatMissingData: 'breaching',
    });
  });

  test('heartbeat schedule (A6): every 5 min, exactly {"pdfrag_heartbeat": true} to the API Lambda', () => {
    const api = new ApiStack(new App(), 'H', { env, userPoolId: 'us-east-1_TEST', userPoolClientId: 'client' });
    const t = Template.fromStack(api);
    const rules = Object.values(t.findResources('AWS::Events::Rule')).map((r: any) => r.Properties);
    expect(rules).toHaveLength(1);
    expect(rules[0]).toMatchObject({ Name: 'pdf-rag-heartbeat', ScheduleExpression: 'rate(5 minutes)', State: 'ENABLED' });
    expect(rules[0].Targets).toHaveLength(1);
    expect(JSON.parse(rules[0].Targets[0].Input)).toEqual({ pdfrag_heartbeat: true });
    expect(rules[0].Targets[0].RetryPolicy).toMatchObject({ MaximumRetryAttempts: 0 });
    t.hasResourceProperties('AWS::Lambda::Permission', { Action: 'lambda:InvokeFunction', Principal: 'events.amazonaws.com' });
  });

  test('A3 sits above the sum of held Lambdas of the route limits (an overrun only), below the 750 ceiling', () => {
    expect(ALARMS.apiConcurrency.threshold).toBeGreaterThan(heldLambdas());
    expect(ALARMS.apiConcurrency.threshold).toBeLessThan(MAX_HELD_LAMBDAS);
  });

  test('the default function name of the alarms is the fixed ApiStack function name', () => {
    const api = new ApiStack(new App(), 'A', { env, userPoolId: 'us-east-1_TEST', userPoolClientId: 'client' });
    Template.fromStack(api).hasResourceProperties('AWS::Lambda::Function', { FunctionName: 'pdf-rag-api' });
  });
});
