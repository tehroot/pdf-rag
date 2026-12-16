import { Annotations, CfnOutput, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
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
 * Later (P5, not here): a /api/* behavior to the broker; page images.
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
      comment: 'Client routes (no file extension) -> /index.html',
      runtime: cloudfront.FunctionRuntime.JS_2_0,
      code: cloudfront.FunctionCode.fromInline(
        [
          'function handler(event) {',
          '  var request = event.request;',
          "  var last = request.uri.substring(request.uri.lastIndexOf('/') + 1);",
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
      additionalBehaviors: {
        '/map/*': { origin: mapOrigin, ...common },
      },
    });

    Annotations.of(this.distribution).acknowledgeWarning(
      '@aws-cdk/aws-cloudfront-origins:updateImportedBucketPolicyOac',
      'Intended: this stack writes the bucket policy itself (site/* and map/* only).',
    );

    const distributionArn = this.formatArn({
      service: 'cloudfront',
      region: '',
      resource: 'distribution',
      resourceName: this.distribution.distributionId,
    });
    this.bucket.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: 'CloudFrontReadsSiteAndMapOnly',
        principals: [new iam.ServicePrincipal('cloudfront.amazonaws.com')],
        actions: ['s3:GetObject'],
        resources: [this.bucket.arnForObjects('site/*'), this.bucket.arnForObjects('map/*')],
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
