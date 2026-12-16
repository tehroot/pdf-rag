import { Annotations, CfnOutput, CfnParameter, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { PREFIX } from './config';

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
 * - log/account/, log/anonymous/  the query log (never served; anonymous records expire
 *   after 90 days, decision Q5).
 *
 * Behaviors: default -> site/ (SPA fallback), /map/* and /pages/* -> the bucket (no
 * fallback), /api/* -> the HTTP API of pdf-rag-api (public-search-v2 §3).
 */
export class SiteStack extends Stack {
  public readonly bucket: s3.Bucket;
  public readonly distribution: cloudfront.Distribution;

  constructor(scope: Construct, id: string, props: SiteStackProps) {
    super(scope, id, props);

    this.bucket = new s3.Bucket(this, 'Site', {
      bucketName: `${PREFIX}-site-${this.account}-${this.region}`,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      minimumTLSVersion: 1.2,
      // Versions allow a rollback of a bad deploy; old versions go after 30 days.
      versioned: true,
      lifecycleRules: [
        { id: 'noncurrent-30d', noncurrentVersionExpiration: Duration.days(30) },
        { id: 'abort-incomplete-multipart', abortIncompleteMultipartUploadAfter: Duration.days(7) },
        { id: 'anonymous-query-log-90d', prefix: 'log/anonymous/', expiration: Duration.days(90) },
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

    const headers = new cloudfront.ResponseHeadersPolicy(this, 'Headers', {
      responseHeadersPolicyName: `${PREFIX}-site-headers`,
      comment: 'HSTS, nosniff, frame deny, referrer policy, CSP, noindex (roman set)',
      securityHeadersBehavior: {
        strictTransportSecurity: {
          accessControlMaxAge: Duration.days(365),
          includeSubdomains: true,
          override: true,
        },
        contentTypeOptions: { override: true },
        frameOptions: { frameOption: cloudfront.HeadersFrameOption.DENY, override: true },
        referrerPolicy: {
          referrerPolicy: cloudfront.HeadersReferrerPolicy.STRICT_ORIGIN_WHEN_CROSS_ORIGIN,
          override: true,
        },
        contentSecurityPolicy: { contentSecurityPolicy: props.contentSecurityPolicy, override: true },
      },
      customHeadersBehavior: props.noindex
        ? { customHeaders: [{ header: 'X-Robots-Tag', value: 'noindex, nofollow', override: true }] }
        : undefined,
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
      responseHeadersPolicy: headers,
    };

    const additionalBehaviors: Record<string, cloudfront.BehaviorOptions> = {
      '/map/*': { origin: mapOrigin, ...common },
      // Page images made by the home worker (immutable objects); no SPA fallback.
      '/pages/*': { origin: mapOrigin, ...common },
    };
    if (props.apiDomain) {
      const originSecret = new CfnParameter(this, 'OriginSecret', {
        type: 'String',
        noEcho: true,
        minLength: 32,
        description: 'X-Origin-Verify value (the same as the OriginSecret of pdf-rag-api)',
      });
      // Authorization must be in the cache key to reach the origin; TTL 0..1 s and the API answers
      // no-store, so nothing personal is cached (roman: Managed-Amplify-DefaultNoCookies).
      const apiCache = new cloudfront.CachePolicy(this, 'ApiCache', {
        cachePolicyName: `${PREFIX}-api`,
        comment: 'pdf-rag /api/*: Authorization in the key, TTL 0..1 s',
        defaultTtl: Duration.seconds(0),
        minTtl: Duration.seconds(0),
        maxTtl: Duration.seconds(1),
        headerBehavior: cloudfront.CacheHeaderBehavior.allowList('Authorization'),
        queryStringBehavior: cloudfront.CacheQueryStringBehavior.all(),
        cookieBehavior: cloudfront.CacheCookieBehavior.none(),
        enableAcceptEncodingGzip: true,
        enableAcceptEncodingBrotli: true,
      });
      // The viewer address for the anonymous key; never Host (the execute-api origin needs its own).
      const apiOriginRequest = new cloudfront.OriginRequestPolicy(this, 'ApiOriginRequest', {
        originRequestPolicyName: `${PREFIX}-api`,
        comment: 'pdf-rag /api/*: CloudFront-Viewer-Address, no Host',
        headerBehavior: cloudfront.OriginRequestHeaderBehavior.allowList(
          'CloudFront-Viewer-Address',
          'Content-Type',
          'Accept',
        ),
        queryStringBehavior: cloudfront.OriginRequestQueryStringBehavior.all(),
        cookieBehavior: cloudfront.OriginRequestCookieBehavior.none(),
      });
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
        responseHeadersPolicy: headers,
      };
    }

    this.distribution = new cloudfront.Distribution(this, 'Distribution', {
      comment: 'pdf-rag public site',
      domainNames: [props.siteDomain],
      certificate: props.certificate,
      minimumProtocolVersion: cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
      priceClass: cloudfront.PriceClass.PRICE_CLASS_100,
      defaultRootObject: 'index.html',
      enableIpv6: true,
      defaultBehavior: {
        origin: siteOrigin,
        ...common,
        functionAssociations: [{ function: spa, eventType: cloudfront.FunctionEventType.VIEWER_REQUEST }],
      },
      additionalBehaviors,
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
