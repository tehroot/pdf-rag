import { Annotations, CfnOutput, CfnParameter, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as wafv2 from 'aws-cdk-lib/aws-wafv2';
import { Construct } from 'constructs';
import { BLOCK_PAGE_CSP, PREFIX, REGION_LOCK, securityHeaders } from './config';
import { RATE_ACTION, RATE_BODY, RATE_BODY_KEY, rateRules } from './rate-rules';

export interface SiteStackProps extends StackProps {
  readonly siteDomain: string;
  readonly certificate: acm.ICertificate;
  readonly contentSecurityPolicy: string;
  /** X-Robots-Tag noindex, nofollow (until launch, decision Q4). */
  readonly noindex: boolean;
  /**
   * The public search API (pdf-rag-api): its execute-api host. When set, the stack adds the
   * /api/* behavior (with the X-Origin-Verify header from the NoEcho parameter OriginSecret,
   * the same value as in pdf-rag-api) and the /pages/* behavior.
   */
  readonly apiDomain?: string;
}

/**
 * The public site: one private S3 bucket behind CloudFront (OAC).
 *
 * Bucket layout:
 * - site/            the web/ build. Only the web release workflow writes it
 *                    (role pdf-rag-site-deploy, s3 sync --delete inside site/).
 * - map/<gen>/       the map publish set of one generation (immutable).
 * - map/current.json the live generation; uploaded last, no-cache.
 *   The operator uploads map/ with SSO (infra/README.md "Map publish");
 *   no GitHub role can write it.
 *
 * - pages/<doc>/<page>/<w>.png  page images, made on demand by the home worker (immutable).
 * - log/account/, log/anonymous/  the query log (never served; no expiry, and old versions
 *   are kept: the user, 2026-12-17, "unlimited retention"; was 90 days for anonymous, Q5).
 *
 * Behaviors: default -> site/ (SPA fallback), /map/* and /pages/* -> the bucket (no
 * fallback), /api/* -> the HTTP API of pdf-rag-api (public-search-v2 §3).
 */
/** The served prefixes of the site bucket: the only ones whose old versions expire. */
export const SERVED_PREFIXES = ['site/', 'map/', 'pages/'] as const;

export class SiteStack extends Stack {
  public readonly bucket: s3.Bucket;
  public readonly distribution: cloudfront.Distribution;
  public readonly webAcl: wafv2.CfnWebACL;

  constructor(scope: Construct, id: string, props: SiteStackProps) {
    super(scope, id, props);

    this.bucket = new s3.Bucket(this, 'Site', {
      bucketName: `${PREFIX}-site-${this.account}-${this.region}`,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      minimumTLSVersion: 1.2,
      // Versions allow a rollback of a bad deploy; old versions of site/, map/ and pages/ go after
      // 30 days. log/ (the query log) has no expiry and keeps its old versions (the user,
      // 2026-12-17: unlimited retention).
      versioned: true,
      lifecycleRules: [
        ...SERVED_PREFIXES.map((p) => ({
          id: `noncurrent-30d-${p.replace('/', '')}`,
          prefix: p,
          noncurrentVersionExpiration: Duration.days(30),
        })),
        { id: 'abort-incomplete-multipart', abortIncompleteMultipartUploadAfter: Duration.days(7) },
      ],
      removalPolicy: RemovalPolicy.RETAIN,
    });

    const oac = new cloudfront.S3OriginAccessControl(this, 'Oac', {
      originAccessControlName: `${PREFIX}-site`,
      signing: cloudfront.Signing.SIGV4_ALWAYS,
    });

    // An imported view of the bucket: the OAC origins then do not add CDK's own
    // "read the whole bucket" statement. The bucket policy below allows site/*
    // and map/* only.
    const bucketView = s3.Bucket.fromBucketAttributes(this, 'SiteView', {
      bucketName: this.bucket.bucketName,
      bucketArn: this.bucket.bucketArn,
      bucketRegionalDomainName: this.bucket.bucketRegionalDomainName,
    });
    const siteOrigin = origins.S3BucketOrigin.withOriginAccessControl(bucketView, {
      originAccessControl: oac,
      originPath: '/site',
    });
    const mapOrigin = origins.S3BucketOrigin.withOriginAccessControl(bucketView, {
      originAccessControl: oac,
    });

    // The security headers come from a viewer-response function, as on roman's distribution: a
    // response headers policy is a Business-tier feature of the flat-rate plans, and dtic goes on
    // Pro (docs/plans/waf-region-lock-v1.md P1). The function always sets the value (as the
    // policy's override). CloudFront does not run it when the origin returns 400 or more.
    const headerLines = securityHeaders(props.contentSecurityPolicy, props.noindex).map(
      ([name, value]) => `  h[${JSON.stringify(name)}] = { value: ${JSON.stringify(value)} };`,
    );
    const headers = new cloudfront.Function(this, 'SecurityHeaders', {
      functionName: `${PREFIX}-site-headers`,
      comment: 'HSTS, nosniff, frame deny, referrer policy, CSP, noindex (roman set)',
      runtime: cloudfront.FunctionRuntime.JS_2_0,
      code: cloudfront.FunctionCode.fromInline(
        [
          'function handler(event) {',
          '  var response = event.response;',
          '  var h = response.headers;',
          ...headerLines,
          '  return response;',
          '}',
        ].join('\n'),
      ),
    });
    const headersOnResponse: cloudfront.FunctionAssociation = {
      function: headers,
      eventType: cloudfront.FunctionEventType.VIEWER_RESPONSE,
    };

    // Region lock: roman's 3 geo rules (config REGION_LOCK), CLOUDFRONT scope (this stack is
    // in us-east-1, as WAF requires for CloudFront). The ACL also covers /api/*.
    const blockHeaders = securityHeaders(BLOCK_PAGE_CSP, props.noindex).map(([name, value]) => ({ name, value }));
    const block = {
      block: {
        customResponse: { responseCode: 403, customResponseBodyKey: `${PREFIX}-region`, responseHeaders: blockHeaders },
      },
    };
    const visibility = (metricName: string) => ({
      sampledRequestsEnabled: true,
      cloudWatchMetricsEnabled: true,
      metricName,
    });
    this.webAcl = new wafv2.CfnWebACL(this, 'RegionLock', {
      name: `${PREFIX}-site`,
      description: 'pdf-rag site and /api/: region lock, a copy of the roman geo rules',
      scope: 'CLOUDFRONT',
      defaultAction: { allow: {} },
      visibilityConfig: visibility(`${PREFIX}-site`),
      customResponseBodies: {
        [`${PREFIX}-region`]: { contentType: 'TEXT_PLAIN', content: REGION_LOCK.body },
        // The per-IP rate rules (lib/rate-rules.ts); used only when RATE_ACTION is 'block'.
        [RATE_BODY_KEY]: { contentType: 'APPLICATION_JSON', content: RATE_BODY },
      },
      rules: [
        {
          name: `${PREFIX}-block-countries`,
          priority: 10,
          statement: { geoMatchStatement: { countryCodes: [...REGION_LOCK.countries] } },
          action: block,
          visibilityConfig: visibility(`${PREFIX}-block-countries`),
        },
        {
          // A geo match rule labels every request that it inspects, so rule 10 already adds the
          // region labels; this Count rule is kept for parity with roman (decision D1).
          name: `${PREFIX}-label-ukraine`,
          priority: 11,
          statement: { geoMatchStatement: { countryCodes: [REGION_LOCK.labelCountry] } },
          action: { count: {} },
          visibilityConfig: visibility(`${PREFIX}-label-ukraine`),
        },
        {
          name: `${PREFIX}-block-regions`,
          priority: 12,
          statement: {
            orStatement: {
              statements: REGION_LOCK.regions.map((r) => ({
                labelMatchStatement: { scope: 'LABEL', key: `awswaf:clientip:geo:region:${r}` },
              })),
            },
          },
          action: block,
          visibilityConfig: visibility(`${PREFIX}-block-regions`),
        },
        // Per-IP rate rules on /api/ (docs/plans/waf-rate-limit-v1.md), after the geo rules.
        ...rateRules(RATE_ACTION, props.noindex),
      ],
    });

    // SPA fallback on the app behavior only: a path whose last segment has no
    // "." is a client route, so CloudFront serves /index.html. /map/* has no
    // fallback: a missing map file stays an error, never HTML.
    const spa = new cloudfront.Function(this, 'Spa', {
      functionName: `${PREFIX}-site-spa`,
      comment: 'Client routes (no file extension) -> /index.html; never /api/, /map/, /pages/',
      runtime: cloudfront.FunctionRuntime.JS_2_0,
      code: cloudfront.FunctionCode.fromInline(
        [
          'function handler(event) {',
          '  var request = event.request;',
          '  var uri = request.uri;',
          "  if (uri.indexOf('/api/') === 0 || uri.indexOf('/map/') === 0 || uri.indexOf('/pages/') === 0) { return request; }",
          "  var last = uri.substring(uri.lastIndexOf('/') + 1);",
          "  if (last.indexOf('.') === -1) { request.uri = '/index.html'; }",
          '  return request;',
          '}',
        ].join('\n'),
      ),
    });

    const common = {
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
      allowedMethods: cloudfront.AllowedMethods.ALLOW_GET_HEAD,
      compress: true,
      cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED,
    };

    const additionalBehaviors: Record<string, cloudfront.BehaviorOptions> = {
      '/map/*': { origin: mapOrigin, ...common, functionAssociations: [headersOnResponse] },
      // Page images made by the home worker (immutable objects); no SPA fallback.
      '/pages/*': { origin: mapOrigin, ...common, functionAssociations: [headersOnResponse] },
    };
    if (props.apiDomain) {
      const originSecret = new CfnParameter(this, 'OriginSecret', {
        type: 'String',
        noEcho: true,
        minLength: 32,
        description: 'X-Origin-Verify value (the same as the OriginSecret of pdf-rag-api)',
      });
      // Managed policies only (custom ones are Business-tier features; plan P1). Caching is off,
      // so the origin request policy forwards Authorization (AWS: "If caching is turned off, you
      // can use AllViewer and AllViewerExceptHostHeader to forward an authorization header").
      // AllViewerExceptHostHeader also sends CloudFront-Viewer-Address (the anonymous key) and
      // never the viewer Host: the execute-api origin needs its own. Roman's /api/* uses
      // Managed-Amplify-DefaultNoCookies, which sends the viewer Host; that works only because
      // roman's API has a custom domain with roman's name, and this API has none.
      const apiCache = cloudfront.CachePolicy.CACHING_DISABLED;
      const apiOriginRequest = cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER;
      additionalBehaviors['/api/*'] = {
        origin: new origins.HttpOrigin(props.apiDomain, {
          protocolPolicy: cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
          originSslProtocols: [cloudfront.OriginSslPolicy.TLS_V1_2],
          customHeaders: { 'X-Origin-Verify': originSecret.valueAsString },
        }),
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
        allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
        compress: true,
        cachePolicy: apiCache,
        originRequestPolicy: apiOriginRequest,
        functionAssociations: [headersOnResponse],
      };
    }

    this.distribution = new cloudfront.Distribution(this, 'Distribution', {
      comment: 'pdf-rag public site',
      domainNames: [props.siteDomain],
      certificate: props.certificate,
      minimumProtocolVersion: cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
      // PriceClass_All: the CloudFront Pro plan (2026-12-17) set it on the live distribution (roman's
      // Pro distribution has it too); the flat-rate plan includes all edge locations. Was 100 (Q2).
      priceClass: cloudfront.PriceClass.PRICE_CLASS_ALL,
      defaultRootObject: 'index.html',
      enableIpv6: true,
      defaultBehavior: {
        origin: siteOrigin,
        ...common,
        functionAssociations: [
          { function: spa, eventType: cloudfront.FunctionEventType.VIEWER_REQUEST },
          headersOnResponse,
        ],
      },
      additionalBehaviors,
      // WAFv2: the web ACL ARN (not an id).
      webAclId: this.webAcl.attrArn,
    });

    Annotations.of(this.distribution).acknowledgeWarning(
      '@aws-cdk/aws-cloudfront-origins:updateImportedBucketPolicyOac',
      'Intended: this stack writes the bucket policy itself (site/*, map/*, pages/* only).',
    );

    const distributionArn = this.formatArn({
      service: 'cloudfront',
      region: '',
      resource: 'distribution',
      resourceName: this.distribution.distributionId,
    });
    this.bucket.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: 'CloudFrontReadsSiteMapPagesOnly',
        principals: [new iam.ServicePrincipal('cloudfront.amazonaws.com')],
        actions: ['s3:GetObject'],
        resources: [
          this.bucket.arnForObjects('site/*'),
          this.bucket.arnForObjects('map/*'),
          this.bucket.arnForObjects('pages/*'),
        ],
        conditions: { StringEquals: { 'AWS:SourceArn': distributionArn } },
      }),
    );

    new CfnOutput(this, 'SiteBucketName', { value: this.bucket.bucketName });
    new CfnOutput(this, 'DistributionId', { value: this.distribution.distributionId });
    new CfnOutput(this, 'CloudFrontDomain', {
      value: this.distribution.distributionDomainName,
      description: `Cloudflare: CNAME ${props.siteDomain} -> this name, DNS only (grey cloud)`,
    });
  }
}
