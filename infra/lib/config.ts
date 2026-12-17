// Shared names and tags for every pdf-rag stack.
//
// The repository is PUBLIC. Do not put the account id, an e-mail address or an
// ARN that contains the account id in this folder. The CDK CLI gives the
// account at deploy time (CDK_DEFAULT_ACCOUNT); per-deploy values come from
// `-c key=value` context.

export const PREFIX = 'pdf-rag';
export const REGION = 'us-east-1';

/** Tag on every resource. The budget filter reads it (`user:project`). */
export const PROJECT_TAG = { key: 'project', value: 'pdf-rag' } as const;

/** The CDK bootstrap qualifier (cdk.json `@aws-cdk/core:bootstrapQualifier`). */
export const BOOTSTRAP_QUALIFIER = 'pdfrag';

/** Created by bootstrap/exec-policy.yaml (stack pdf-rag-cdk-exec). */
export const BOUNDARY_POLICY_NAME = 'pdf-rag-boundary';

export const GITHUB_REPO = 'tehroot/pdf-rag';

/**
 * Immutable OIDC subject prefix: repo:<owner>@<owner id>/<repo>@<repo id>.
 * The ids are public (GitHub API). A renamed or re-created repository or owner
 * gets new ids, so a look-alike repository cannot match. Needs the repository
 * OIDC setting `use_immutable_subject: true` (as tehroot/roman_imagery_pipeline).
 */
export const GITHUB_SUB_PREFIX = 'repo:tehroot@1651982/pdf-rag@1245363012';

/** The GitHub environment that gates every AWS deploy (decision D-a, 2026-12-15). */
export const GITHUB_DEPLOY_ENVIRONMENT = 'aws-production';

/**
 * Content-Security-Policy of the public site. The exact string of web/csp.txt
 * (worker B, 2026-12-15): the BUILT app, map included, runs under it with 0
 * violations in the mocked e2e, and a test proves an inline script is blocked.
 * Stricter than roman: no 'wasm-unsafe-eval', no blob:, no 'unsafe-inline'.
 * connect-src: the Cognito issuer and the login domain. Map files are
 * same-origin (/map/*). Recheck connect-src when the owner pages arrive (P5).
 * Change it in web/csp.txt and here together, then redeploy pdf-rag-site.
 */
/**
 * The security headers of every site response (docs/plans/waf-region-lock-v1.md P1).
 * A viewer-response CloudFront Function sets them (a response headers policy is a Business-tier
 * feature of the flat-rate plans). Names are lower case (the CloudFront Functions event form).
 * CloudFront does not run viewer-response functions when the origin returns 400 or more.
 */
export function securityHeaders(csp: string, noindex: boolean): [string, string][] {
  const h: [string, string][] = [
    ['strict-transport-security', 'max-age=31536000; includeSubDomains'],
    ['x-content-type-options', 'nosniff'],
    ['x-frame-options', 'DENY'],
    ['referrer-policy', 'strict-origin-when-cross-origin'],
    ['content-security-policy', csp],
  ];
  if (noindex) h.push(['x-robots-tag', 'noindex, nofollow']);
  return h;
}

/**
 * The CSP of the WAF block response (403, plain text). A WAF custom header value is at most
 * 255 characters, and the site CSP is longer; a plain-text page needs nothing, so this one is
 * stricter.
 */
export const BLOCK_PAGE_CSP = "default-src 'none'; frame-ancestors 'none'";

/**
 * Region lock: a copy of roman's geo rules (read 2026-12-16, roman's CLOUDFRONT web ACL rules
 * rp-block-countries / rp-label-ukraine / rp-block-regions). A change here does not change
 * roman's ACL, and a change to roman's ACL does not change this: compare them after a deploy
 * (docs/plans/waf-region-lock-v1.md T3-1).
 */
export const REGION_LOCK = {
  /** Blocked countries (ISO 3166-1 alpha-2). */
  countries: ['CN', 'HK', 'MO', 'CU', 'IR', 'KP', 'RU', 'VE', 'BY'],
  /** The country whose labels the Count rule adds (parity with roman, decision D1). */
  labelCountry: 'UA',
  /** Blocked regions (ISO 3166-2), matched by the WAF geo labels. */
  regions: ['UA-43', 'UA-40', 'UA-14', 'UA-09', 'UA-23', 'UA-65'],
  /** The body of the 403 (roman's text). */
  body: 'This service is not available in your region.',
} as const;

export function siteCsp(region: string, authDomain: string): string {
  return [
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self'",
    `connect-src 'self' https://cognito-idp.${region}.amazonaws.com https://${authDomain}`,
    "worker-src 'self'",
    "font-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join('; ');
}
