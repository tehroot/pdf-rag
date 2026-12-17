import * as wafv2 from 'aws-cdk-lib/aws-wafv2';
import { BLOCK_PAGE_CSP, PREFIX, securityHeaders } from './config';

/**
 * Per-IP rate rules on the site web ACL (docs/plans/waf-rate-limit-v1.md). The API Gateway route
 * throttles are site-wide; these rules stop one client address from taking the whole budget.
 * They cover /api/ only: /, /map/* and /pages/* are cached static objects (no Lambda), and one
 * result grid loads about 100 thumbnails at once.
 *
 * Phase P1 = 'count' (the rules only count and label; about 48 h of public traffic), then
 * P2 = 'block' after the counts are read. Changing RATE_ACTION is a Site deploy.
 */
export const RATE_ACTION: 'count' | 'block' = 'count';

/** WAF re-evaluates about every 10 s; a block ends at most about window + 10 s after the last request. */
export const RATE_RETRY_AFTER_S = 310;

export interface RateRule {
  readonly name: string;
  readonly priority: number;
  /** Requests per window per IP address (WAF minimum 10). */
  readonly limit: number;
  /**
   * 300 only: the CloudFront Pro plan refuses other windows ("WAF features that are not included in
   * the CloudFront Pricing Plan", the S1 deploy 2026-12-17); its feature table says "over a 5-minute
   * period", and roman's Pro rate rules all use 300.
   */
  readonly windowS: 300;
  /** The URI path prefixes that count (OR). */
  readonly prefixes: readonly string[];
  /** Only this HTTP method counts, if set. */
  readonly method?: string;
}

/**
 * Plan §3 (rev 2): the same average rates as rev 1, in a 300 s window: search 50 (0.167/s),
 * page + overlay 750 (2.5/s), all /api/ 1,500 (5/s). Priorities after the geo rules (10-12).
 */
export const RATE_RULES: readonly RateRule[] = [
  { name: `${PREFIX}-rate-search`, priority: 20, limit: 50, windowS: 300, prefixes: ['/api/search'], method: 'POST' },
  { name: `${PREFIX}-rate-page`, priority: 21, limit: 750, windowS: 300, prefixes: ['/api/page/', '/api/overlay/'] },
  { name: `${PREFIX}-rate-api`, priority: 22, limit: 1500, windowS: 300, prefixes: ['/api/'] },
];

export const RATE_BODY_KEY = `${PREFIX}-rate-limited`;
export const RATE_BODY = JSON.stringify({
  error: { code: 'rate_limited', message: 'Too many requests from your address. Wait and try again.' },
});

const NONE = [{ priority: 0, type: 'NONE' }];

function pathStartsWith(prefix: string): wafv2.CfnWebACL.StatementProperty {
  return {
    byteMatchStatement: {
      fieldToMatch: { uriPath: {} },
      positionalConstraint: 'STARTS_WITH',
      searchString: prefix,
      textTransformations: NONE,
    },
  };
}

function scopeDown(r: RateRule): wafv2.CfnWebACL.StatementProperty {
  const paths =
    r.prefixes.length === 1 ? pathStartsWith(r.prefixes[0]) : { orStatement: { statements: r.prefixes.map(pathStartsWith) } };
  if (!r.method) return paths;
  const method: wafv2.CfnWebACL.StatementProperty = {
    byteMatchStatement: {
      fieldToMatch: { method: {} },
      positionalConstraint: 'EXACTLY',
      searchString: r.method,
      textTransformations: NONE,
    },
  };
  return { andStatement: { statements: [method, paths] } };
}

/** The rule action: Count (P1) or Block with 429 + JSON body + Retry-After + security headers (P2). */
export function rateAction(action: 'count' | 'block', noindex: boolean): wafv2.CfnWebACL.RuleActionProperty {
  if (action === 'count') return { count: {} };
  const headers = [
    { name: 'retry-after', value: String(RATE_RETRY_AFTER_S) },
    ...securityHeaders(BLOCK_PAGE_CSP, noindex).map(([name, value]) => ({ name, value })),
  ];
  return { block: { customResponse: { responseCode: 429, customResponseBodyKey: RATE_BODY_KEY, responseHeaders: headers } } };
}

export function rateRules(action: 'count' | 'block', noindex: boolean): wafv2.CfnWebACL.RuleProperty[] {
  return RATE_RULES.map((r) => ({
    name: r.name,
    priority: r.priority,
    statement: {
      rateBasedStatement: {
        limit: r.limit,
        evaluationWindowSec: r.windowS,
        aggregateKeyType: 'IP',
        scopeDownStatement: scopeDown(r),
      },
    },
    action: rateAction(action, noindex),
    visibilityConfig: { sampledRequestsEnabled: true, cloudWatchMetricsEnabled: true, metricName: r.name },
  }));
}
