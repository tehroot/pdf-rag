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
 * Content-Security-Policy of the public site (roman's set, adapted).
 * connect-src: the app itself, the Cognito issuer (discovery, JWKS) and the
 * login domain (token endpoint). Map files are same-origin under /map/*.
 * The web/ session tests this string against the production build; change it
 * here only, then redeploy pdf-rag-site.
 */
export function siteCsp(region: string, authDomain: string): string {
  return [
    "default-src 'self'",
    "script-src 'self'",
    "worker-src 'self' blob:",
    "style-src 'self' 'unsafe-inline'",
    "font-src 'self'",
    "img-src 'self' data: blob:",
    `connect-src 'self' https://cognito-idp.${region}.amazonaws.com https://${authDomain}`,
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "object-src 'none'",
    "form-action 'self'",
  ].join('; ');
}
