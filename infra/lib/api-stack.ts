import * as path from 'node:path';
import { CfnOutput, CfnParameter, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import * as apigw from 'aws-cdk-lib/aws-apigatewayv2';
import { HttpLambdaIntegration } from 'aws-cdk-lib/aws-apigatewayv2-integrations';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import { Construct } from 'constructs';
import { PREFIX } from './config';

export interface ApiStackProps extends StackProps {
  readonly userPoolId: string;
  readonly userPoolClientId: string;
}

/**
 * Public search API (public-search-v2 §1–§4), the model of roman's roman-sky stack:
 * HTTP API -> one Lambda; the DynamoDB table is the job queue; the home search-worker
 * (IAM user, key only on the C240) polls it with outbound HTTPS only.
 *
 * Secrets (roman's OriginSecret model, decision Q-d): NoEcho parameters given at the first
 * deploy (`openssl rand -hex 32`), kept by later change sets (previous values).
 * - OriginSecret: CloudFront sends it as X-Origin-Verify (the same value in pdf-rag-site);
 *   the Lambda refuses a request without it.
 * - AnonKeySecret: the HMAC key of the daily anonymous caller key.
 */
/**
 * Route throttles (finding 16, docs/runs/p5-api). The account runs at most 10 Lambdas at once, and
 * roman's Lambdas share them. A request holds a Lambda for its hold time, so the most Lambdas that
 * the routes can hold is the sum of (burst + rate x holdS). Rule until the account limit is raised:
 * that sum stays at or below 7 (3 free for roman); infra/test checks it. The rates are for the whole
 * site, not per caller. Gateway 429 bodies are {"message":"Too Many Requests"} (no error.code).
 * holdS: search WAIT_S 5 s + 1 s; page and overlay answer at once, up to 1 s with the conflict
 * retries; jobs and health only read (short runs: p90 0.16 s).
 */
export const ROUTE_LIMITS: Record<string, { burst: number; rate: number; holdS: number }> = {
  'POST /api/search': { burst: 1, rate: 0.1, holdS: 6 }, // 1.6
  'GET /api/page/{doc_id}/{page}': { burst: 1, rate: 1, holdS: 1 }, // 2.0
  'GET /api/overlay/{request_id}/{doc_id}/{page}': { burst: 1, rate: 0.1, holdS: 1 }, // 1.1
  'GET /api/jobs/{id}': { burst: 1, rate: 1, holdS: 0.25 }, // 1.25
  'GET /api/health': { burst: 1, rate: 0.2, holdS: 0.25 }, // 1.05
}; // sum 7.0
export const MAX_HELD_LAMBDAS = 7;

export class ApiStack extends Stack {
  public readonly table: dynamodb.Table;
  public readonly fn: lambda.Function;
  public readonly api: apigw.HttpApi;
  public readonly workerUser: iam.User;
  /** The execute-api host name, for the CloudFront origin. */
  public readonly apiDomain: string;

  constructor(scope: Construct, id: string, props: ApiStackProps) {
    super(scope, id, props);

    const originSecret = new CfnParameter(this, 'OriginSecret', {
      type: 'String',
      noEcho: true,
      minLength: 32,
      description: 'X-Origin-Verify value (the same in pdf-rag-site). openssl rand -hex 32',
    });
    const anonKeySecret = new CfnParameter(this, 'AnonKeySecret', {
      type: 'String',
      noEcho: true,
      minLength: 32,
      description: 'HMAC key of the daily anonymous caller key. openssl rand -hex 32',
    });

    // ---- the job table = the queue (roman's JobsTable) ----
    this.table = new dynamodb.Table(this, 'Jobs', {
      tableName: `${PREFIX}-jobs`,
      partitionKey: { name: 'id', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      timeToLiveAttribute: 'ttl',
      deletionProtection: true,
      removalPolicy: RemovalPolicy.RETAIN,
    });
    this.table.addGlobalSecondaryIndex({
      indexName: 'dispatch-lease', // sparse: only queued/running jobs carry "dispatch" (o, m, a)
      partitionKey: { name: 'dispatch', type: dynamodb.AttributeType.STRING },
      sortKey: { name: 'lease_until', type: dynamodb.AttributeType.NUMBER },
      projectionType: dynamodb.ProjectionType.KEYS_ONLY,
    });

    // The site bucket by NAME (the formula of SiteStack), not by reference: pdf-rag-site depends on
    // this stack (its /api/* origin), so a reference back would be a cycle.
    const siteBucketName = `${PREFIX}-site-${this.account}-${this.region}`;
    const bucketArn = `arn:${this.partition}:s3:::${siteBucketName}`;

    // ---- the API Lambda ----
    const role = new iam.Role(this, 'FnRole', {
      roleName: `${PREFIX}-api-lambda`,
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'pdf-rag-api Lambda: the job table, HEAD of pages/, its own log group',
    });
    const logGroup = new logs.LogGroup(this, 'FnLogs', {
      logGroupName: `/aws/lambda/${PREFIX}-api`,
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    logGroup.grantWrite(role);
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'JobTable',
        actions: ['dynamodb:GetItem', 'dynamodb:PutItem', 'dynamodb:UpdateItem', 'dynamodb:Query'],
        resources: [this.table.tableArn, `${this.table.tableArn}/index/*`],
      }),
    );
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'PageCopies', // HEAD pages/... (GetObject); ListBucket so a missing page is 404, not 403
        actions: ['s3:GetObject'],
        resources: [`${bucketArn}/pages/*`],
      }),
    );
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'ListPagesOnly',
        actions: ['s3:ListBucket'],
        resources: [bucketArn],
        conditions: { StringLike: { 's3:prefix': ['pages/*'] } },
      }),
    );

    this.fn = new lambda.Function(this, 'Fn', {
      functionName: `${PREFIX}-api`,
      description: 'pdf-rag public search API (cloud/src/pdfrag_cloud/api.py)',
      runtime: lambda.Runtime.PYTHON_3_13,
      architecture: lambda.Architecture.ARM_64,
      handler: 'pdfrag_cloud.api.handler',
      code: lambda.Code.fromAsset(path.join(__dirname, '..', '..', 'cloud', 'src'), {
        exclude: ['**/__pycache__', '**/*.pyc', '*.egg-info', 'pdfrag_cloud/worker.py'],
      }),
      memorySize: 256,
      timeout: Duration.seconds(10), // search wait 5 s + margin; the HTTP API limit is 30 s
      role,
      logGroup,
      environment: {
        PDF_RAG_JOBS_TABLE: this.table.tableName,
        PDF_RAG_SITE_BUCKET: siteBucketName,
        USER_POOL_ID: props.userPoolId,
        USER_POOL_CLIENT_ID: props.userPoolClientId,
        ORIGIN_SECRET: originSecret.valueAsString,
        ANON_KEY_SECRET: anonKeySecret.valueAsString,
        ORIGIN_CHECK: 'enforce',
        // Only search waits for its job; page and overlay answer at once (finding 16).
        WAIT_S: '5',
        PAGE_WAIT_S: '0',
        OVERLAY_WAIT_S: '0',
      },
    });

    // ---- HTTP API (no JWT authorizer: anonymous calls must pass; the Lambda checks tokens) ----
    this.api = new apigw.HttpApi(this, 'Api', {
      apiName: `${PREFIX}-api`,
      description: 'pdf-rag public search API (CloudFront /api/* only: X-Origin-Verify)',
      createDefaultStage: false,
    });
    const stage = new apigw.HttpStage(this, 'Stage', {
      httpApi: this.api,
      stageName: '$default',
      autoDeploy: true,
      throttle: { rateLimit: 10, burstLimit: 20 }, // public-search-v2 §3 (roman's values)
    });
    const cfnStage = stage.node.defaultChild as apigw.CfnStage;
    // Every route has its own limit (ROUTE_LIMITS); the stage default applies to none of them.
    cfnStage.addPropertyOverride(
      'RouteSettings',
      Object.fromEntries(
        Object.entries(ROUTE_LIMITS).map(([k, v]) => [k, { ThrottlingBurstLimit: v.burst, ThrottlingRateLimit: v.rate }]),
      ),
    );
    // No API access log: it needs account-wide CloudWatch Logs delivery and resource-policy rights
    // (shared account). The Lambda log and the metrics (dashboard) cover the traffic view.

    const integration = new HttpLambdaIntegration('Fn', this.fn);
    const routes: [string, apigw.HttpMethod][] = [
      ['/api/search', apigw.HttpMethod.POST],
      ['/api/page/{doc_id}/{page}', apigw.HttpMethod.GET],
      ['/api/overlay/{request_id}/{doc_id}/{page}', apigw.HttpMethod.GET],
      ['/api/jobs/{id}', apigw.HttpMethod.GET],
      ['/api/health', apigw.HttpMethod.GET],
    ];
    for (const [p, m] of routes) {
      // The stage's RouteSettings name a route key: the routes must exist first (A4, 2026-12-16).
      for (const r of this.api.addRoutes({ path: p, methods: [m], integration })) stage.node.addDependency(r);
    }

    this.apiDomain = `${this.api.apiId}.execute-api.${this.region}.${this.urlSuffix}`;

    // ---- the home worker (roman's WorkerUser): no access key in the template ----
    this.workerUser = new iam.User(this, 'Worker', { userName: `${PREFIX}-search-worker` });
    this.workerUser.addToPolicy(
      new iam.PolicyStatement({
        sid: 'ClaimRenewFinishHeartbeat',
        actions: ['dynamodb:GetItem', 'dynamodb:UpdateItem'],
        resources: [this.table.tableArn],
      }),
    );
    this.workerUser.addToPolicy(
      new iam.PolicyStatement({
        sid: 'FindClaimableJobs',
        actions: ['dynamodb:Query'],
        resources: [`${this.table.tableArn}/index/dispatch-lease`],
      }),
    );
    this.workerUser.addToPolicy(
      new iam.PolicyStatement({
        sid: 'PagesAndQueryLog',
        actions: ['s3:PutObject'],
        resources: [`${bucketArn}/pages/*`, `${bucketArn}/log/*`],
      }),
    );

    new CfnOutput(this, 'ApiDomain', { value: this.apiDomain });
    new CfnOutput(this, 'JobsTableName', { value: this.table.tableName });
    new CfnOutput(this, 'WorkerUserName', { value: this.workerUser.userName });
    new CfnOutput(this, 'FunctionName', { value: this.fn.functionName });
  }
}
