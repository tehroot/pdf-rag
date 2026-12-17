import { App } from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import { CertStack } from '../lib/cert-stack';
import { BLOCK_PAGE_CSP, securityHeaders, siteCsp } from '../lib/config';
import { RATE_ACTION, RATE_BODY, RATE_RETRY_AFTER_S, RATE_RULES, rateAction } from '../lib/rate-rules';
import { SiteStack } from '../lib/site-stack';

// docs/plans/waf-rate-limit-v1.md: per-IP rate rules on the site ACL.
const env = { account: '111111111111', region: 'us-east-1' };
const app = new App();
const cert = new CertStack(app, 'C', { env, siteDomain: 'dtic.example.com', authDomain: 'auth.dtic.example.com' });
const site = new SiteStack(app, 'S', {
  env,
  siteDomain: 'dtic.example.com',
  certificate: cert.certificate,
  contentSecurityPolicy: siteCsp('us-east-1', 'auth.dtic.example.com'),
  noindex: true,
});
const acl = (Object.values(Template.fromStack(site).findResources('AWS::WAFv2::WebACL'))[0] as any).Properties;
const rate = acl.Rules.filter((r: any) => r.Statement.RateBasedStatement);
const paths = (st: any): string[] =>
  st.ByteMatchStatement?.FieldToMatch?.UriPath
    ? [st.ByteMatchStatement.SearchString]
    : (st.OrStatement?.Statements ?? st.AndStatement?.Statements ?? []).flatMap(paths);

describe('per-IP rate rules (waf-rate-limit-v1)', () => {
  test('3 rules after the geo rules, per IP address, Count first (phase P1)', () => {
    expect(rate.map((r: any) => [r.Priority, r.Name])).toEqual([
      [20, 'pdf-rag-rate-search'],
      [21, 'pdf-rag-rate-page'],
      [22, 'pdf-rag-rate-api'],
    ]);
    const geoMax = Math.max(...acl.Rules.filter((r: any) => !r.Statement.RateBasedStatement).map((r: any) => r.Priority));
    expect(Math.min(...rate.map((r: any) => r.Priority))).toBeGreaterThan(geoMax);
    expect(RATE_ACTION).toBe('count');
    for (const r of rate) {
      expect(r.Action).toEqual({ Count: {} });
      expect(r.Statement.RateBasedStatement.AggregateKeyType).toBe('IP');
      expect(r.VisibilityConfig).toEqual({ SampledRequestsEnabled: true, CloudWatchMetricsEnabled: true, MetricName: r.Name });
    }
  });

  test('limits and windows of plan §3 rev 2 (300 s, Pro); WAF minimum 10', () => {
    const lim = rate.map((r: any) => [r.Statement.RateBasedStatement.Limit, r.Statement.RateBasedStatement.EvaluationWindowSec]);
    expect(lim).toEqual([[50, 300], [750, 300], [1500, 300]]); // the Pro plan allows the 300 s window only
    for (const [l] of lim) expect(l).toBeGreaterThanOrEqual(10);
  });

  test('scope: /api/ only; search is POST /api/search; never /pages/, /map/ or /', () => {
    const scopes = rate.map((r: any) => paths(r.Statement.RateBasedStatement.ScopeDownStatement));
    expect(scopes).toEqual([['/api/search'], ['/api/page/', '/api/overlay/'], ['/api/']]);
    for (const p of scopes.flat()) expect(p.startsWith('/api/')).toBe(true);
    const search = rate[0].Statement.RateBasedStatement.ScopeDownStatement.AndStatement.Statements;
    expect(search[0].ByteMatchStatement).toMatchObject({ FieldToMatch: { Method: {} }, SearchString: 'POST', PositionalConstraint: 'EXACTLY' });
  });

  test('the block answer (phase P2): 429, JSON rate_limited, Retry-After 70, security headers, WAF limits', () => {
    expect(JSON.parse(acl.CustomResponseBodies['pdf-rag-rate-limited'].Content).error.code).toBe('rate_limited');
    expect(acl.CustomResponseBodies['pdf-rag-rate-limited'].ContentType).toBe('APPLICATION_JSON');
    expect(JSON.parse(RATE_BODY)).toEqual({ error: { code: 'rate_limited', message: expect.any(String) } });
    const blk = rateAction('block', true) as any;
    const cr = blk.block.customResponse;
    expect(cr.responseCode).toBe(429);
    expect(cr.customResponseBodyKey).toBe('pdf-rag-rate-limited');
    expect(cr.responseHeaders[0]).toEqual({ name: 'retry-after', value: String(RATE_RETRY_AFTER_S) });
    expect(cr.responseHeaders.slice(1)).toEqual(securityHeaders(BLOCK_PAGE_CSP, true).map(([name, value]) => ({ name, value })));
    expect(cr.responseHeaders.length).toBeLessThanOrEqual(10);
    for (const h of cr.responseHeaders) expect(h.value.length).toBeLessThanOrEqual(255);
    expect(RATE_RETRY_AFTER_S).toBeGreaterThanOrEqual(Math.max(...RATE_RULES.map((r) => r.windowS)) + 10);
  });

  test('the geo rules are unchanged', () => {
    expect(acl.Rules.slice(0, 3).map((r: any) => r.Name)).toEqual([
      'pdf-rag-block-countries',
      'pdf-rag-label-ukraine',
      'pdf-rag-block-regions',
    ]);
  });
});
