import { Duration, Stack, StackProps } from 'aws-cdk-lib';
import * as cw from 'aws-cdk-lib/aws-cloudwatch';
import { Construct } from 'constructs';
import { PREFIX } from './config';

export interface DashboardStackProps extends StackProps {
  readonly apiId: string;
  readonly functionName: string;
  readonly distributionId: string;
}

/**
 * "Traffic view" (public-search-v2 §3): one CloudWatch dashboard (3 are free).
 * Its own stack because it needs both the API (pdf-rag-api) and the distribution
 * (pdf-rag-site), and pdf-rag-site already depends on pdf-rag-api.
 *
 * Custom metrics come from the Lambda in embedded metric format (namespace pdf-rag-api),
 * low cardinality: Jobs{Tier}, Refused{Reason}, WaitMs, ClaimToDoneMs, QueueDepth, HeartbeatAgeS.
 */
export class DashboardStack extends Stack {
  constructor(scope: Construct, id: string, props: DashboardStackProps) {
    super(scope, id, props);
    const p5 = Duration.minutes(5);
    const api = (metricName: string, statistic = 'Sum') =>
      new cw.Metric({ namespace: 'AWS/ApiGateway', metricName, dimensionsMap: { ApiId: props.apiId }, statistic, period: p5 });
    const fn = (metricName: string, statistic = 'Sum') =>
      new cw.Metric({ namespace: 'AWS/Lambda', metricName, dimensionsMap: { FunctionName: props.functionName }, statistic, period: p5 });
    const own = (metricName: string, dims: Record<string, string> = {}, statistic = 'Sum') =>
      new cw.Metric({ namespace: 'pdf-rag-api', metricName, dimensionsMap: dims, statistic, period: p5 });
    const cf = (metricName: string, statistic = 'Sum') =>
      new cw.Metric({
        namespace: 'AWS/CloudFront',
        metricName,
        region: 'us-east-1',
        dimensionsMap: { DistributionId: props.distributionId, Region: 'Global' },
        statistic,
        period: p5,
      });

    new cw.Dashboard(this, 'Traffic', {
      dashboardName: `${PREFIX}-api`,
      defaultInterval: Duration.days(1),
      widgets: [
        [
          new cw.GraphWidget({ title: 'API requests, 4xx, 5xx', left: [api('Count'), api('4xx'), api('5xx')], width: 12 }),
          new cw.GraphWidget({ title: 'API latency (p50, p95)', left: [api('Latency', 'p50'), api('Latency', 'p95')], width: 12 }),
        ],
        [
          new cw.GraphWidget({
            title: 'Jobs per tier',
            left: ['owner', 'member', 'anonymous'].map((t) => own('Jobs', { Tier: t })),
            width: 12,
          }),
          new cw.GraphWidget({
            title: 'Refused (429 quota, 503 queue full / offline / write conflict, 401)',
            left: ['quota', 'queue_full', 'offline', 'conflict', 'unauthorized'].map((r) => own('Refused', { Reason: r })),
            width: 12,
          }),
        ],
        [
          new cw.GraphWidget({
            title: 'Wait in the Lambda and claim-to-done (p50, p95, ms)',
            left: [own('WaitMs', {}, 'p50'), own('WaitMs', {}, 'p95'), own('ClaimToDoneMs', {}, 'p50'), own('ClaimToDoneMs', {}, 'p95')],
            width: 12,
          }),
          new cw.GraphWidget({
            title: 'Queue depth and worker heartbeat age (s)',
            left: [own('QueueDepth', {}, 'Maximum')],
            right: [own('HeartbeatAgeS', {}, 'Maximum')],
            width: 12,
          }),
        ],
        [
          new cw.GraphWidget({ title: 'CloudFront requests', left: [cf('Requests')], right: [cf('BytesDownloaded')], width: 12 }),
          new cw.GraphWidget({
            title: 'CloudFront error rates (%), Lambda errors and throttles',
            left: [cf('4xxErrorRate', 'Average'), cf('5xxErrorRate', 'Average')],
            right: [fn('Errors'), fn('Throttles')],
            width: 12,
          }),
        ],
      ],
    });
  }
}
