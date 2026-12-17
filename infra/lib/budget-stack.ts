import { Duration, Stack, StackProps } from 'aws-cdk-lib';
import * as budgets from 'aws-cdk-lib/aws-budgets';
import * as cw from 'aws-cdk-lib/aws-cloudwatch';
import * as cwActions from 'aws-cdk-lib/aws-cloudwatch-actions';
import * as sns from 'aws-cdk-lib/aws-sns';
import * as subs from 'aws-cdk-lib/aws-sns-subscriptions';
import { Construct } from 'constructs';
import { PREFIX, PROJECT_TAG } from './config';

export interface BudgetStackProps extends StackProps {
  /** Monthly limit in USD. */
  readonly monthlyUsd: number;
  /** Alert address (budget e-mails and the alarm topic). Give it with `-c budgetEmail=...`; never commit it. */
  readonly email: string;
  /** The site's CloudFront distribution (alarm A2). */
  readonly distributionId: string;
  /** The public search API Lambda (alarms A1, A3). */
  readonly functionName?: string;
}

/**
 * The early alarms (L0, docs/plans/api-limits-v2.md §7). The budget data comes up to 24 h late and
 * the Lambda has no reserved concurrency, so these alarms are the first signal of abuse. The action
 * is manual: an e-mail through the topic, then the user decides (rollback or emergency stop).
 */
export const ALARMS = {
  /** A1: API Lambda invocations in 1 h (expected about 170; v2 worst case about 39,000). */
  apiInvocations: { name: `${PREFIX}-api-invocations`, threshold: 5000, period: Duration.hours(1) },
  /** A2: CloudFront requests in 1 h; also sees 429 floods and /pages/ floods. Revise after 1 week of traffic. */
  cdnRequests: { name: `${PREFIX}-cdn-requests`, threshold: 20000, period: Duration.hours(1) },
  /** A3: API Lambda executions at once (L2 holds about 38.6); a best-effort throttle overrun. */
  apiConcurrency: { name: `${PREFIX}-api-concurrency`, threshold: 45, period: Duration.minutes(5) },
} as const;

/**
 * The pdf-rag monthly cost budget, filtered by the `project=pdf-rag` tag, and the early alarms.
 *
 * The filter sees cost only after the cost allocation tag `project` is ACTIVE
 * (an account-level billing setting). Activation is not retroactive.
 * The roman budgets (`roman-sky-*`) are account-wide and are not changed here.
 */
export class BudgetStack extends Stack {
  public readonly topic: sns.Topic;

  constructor(scope: Construct, id: string, props: BudgetStackProps) {
    super(scope, id, props);

    const subscribers = [{ subscriptionType: 'EMAIL', address: props.email }];

    new budgets.CfnBudget(this, 'Monthly', {
      // CfnBudget is not reached by Tags.of(app); set the project tag directly.
      resourceTags: [{ key: PROJECT_TAG.key, value: PROJECT_TAG.value }],
      budget: {
        budgetName: `${PREFIX}-monthly`,
        budgetType: 'COST',
        timeUnit: 'MONTHLY',
        budgetLimit: { amount: props.monthlyUsd, unit: 'USD' },
        costFilters: { TagKeyValue: [`user:${PROJECT_TAG.key}$${PROJECT_TAG.value}`] },
      },
      notificationsWithSubscribers: [
        {
          notification: {
            notificationType: 'ACTUAL',
            comparisonOperator: 'GREATER_THAN',
            threshold: 80,
            thresholdType: 'PERCENTAGE',
          },
          subscribers,
        },
        {
          notification: {
            notificationType: 'FORECASTED',
            comparisonOperator: 'GREATER_THAN',
            threshold: 100,
            thresholdType: 'PERCENTAGE',
          },
          subscribers,
        },
      ],
    });

    // ---- L0: the early alarms (e-mail only; the user confirms the subscription once) ----
    this.topic = new sns.Topic(this, 'Alarms', {
      topicName: `${PREFIX}-alarms`,
      displayName: 'pdf-rag alarms',
    });
    this.topic.addSubscription(new subs.EmailSubscription(props.email));
    const action = new cwActions.SnsAction(this.topic);

    const fn = props.functionName ?? `${PREFIX}-api`;
    const defs: [string, (typeof ALARMS)[keyof typeof ALARMS], cw.Metric, string][] = [
      [
        'ApiInvocations',
        ALARMS.apiInvocations,
        new cw.Metric({
          namespace: 'AWS/Lambda',
          metricName: 'Invocations',
          dimensionsMap: { FunctionName: fn },
          statistic: cw.Stats.SUM,
          period: ALARMS.apiInvocations.period,
        }),
        `A1: more than ${ALARMS.apiInvocations.threshold} ${fn} invocations in 1 h (expected about 170). ` +
          'Check the route log; action: docs/plans/api-limits-v2.md §8 rollback.',
      ],
      [
        'CdnRequests',
        ALARMS.cdnRequests,
        new cw.Metric({
          namespace: 'AWS/CloudFront',
          metricName: 'Requests',
          dimensionsMap: { DistributionId: props.distributionId, Region: 'Global' },
          statistic: cw.Stats.SUM,
          period: ALARMS.cdnRequests.period,
        }),
        `A2: more than ${ALARMS.cdnRequests.threshold} CloudFront requests in 1 h on the pdf-rag site ` +
          '(429 floods and /pages/ floods included). Action: docs/plans/api-limits-v2.md §8.',
      ],
      [
        'ApiConcurrency',
        ALARMS.apiConcurrency,
        new cw.Metric({
          namespace: 'AWS/Lambda',
          metricName: 'ConcurrentExecutions',
          dimensionsMap: { FunctionName: fn },
          statistic: cw.Stats.MAXIMUM,
          period: ALARMS.apiConcurrency.period,
        }),
        `A3: more than ${ALARMS.apiConcurrency.threshold} ${fn} executions at once: the route throttles ` +
          'overrun. The account pool (1,000) is shared with roman. Action: emergency stop, §8 step 3.',
      ],
    ];
    for (const [id, a, metric, description] of defs) {
      const alarm = new cw.Alarm(this, id, {
        alarmName: a.name,
        alarmDescription: description,
        metric,
        threshold: a.threshold,
        comparisonOperator: cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cw.TreatMissingData.NOT_BREACHING,
      });
      alarm.addAlarmAction(action);
      alarm.addOkAction(action);
    }
  }
}
