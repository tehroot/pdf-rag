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
  /** A1: API Lambda invocations in 1 h: about 14/s for an hour (v3 plan §9; public traffic < 1,000/h). */
  apiInvocations: { name: `${PREFIX}-api-invocations`, threshold: 50000, period: Duration.hours(1) },
  /** A2: CloudFront requests in 1 h; the Pro plan allowance is about 13,900/h on average. */
  cdnRequests: { name: `${PREFIX}-cdn-requests`, threshold: 30000, period: Duration.hours(1) },
  /** A3: API Lambda executions at once, above the v3 route sum (about 649): a throttle overrun. */
  apiConcurrency: { name: `${PREFIX}-api-concurrency`, threshold: 680, period: Duration.minutes(5) },
  /**
   * A4: the sustained load, Lambda Duration in 1 h above 8 Lambdas busy on average (28,800 s). The
   * EC2 trigger of plan v3 §10: a burst of a few minutes stays below it.
   */
  apiSustained: { name: `${PREFIX}-api-sustained`, threshold: 28_800_000, period: Duration.hours(1) },
  /** A5: an unhandled Lambda error (the API answers its own errors as JSON; an Error is a fault). */
  apiErrors: { name: `${PREFIX}-api-errors`, threshold: 0, period: Duration.minutes(5) },
  /**
   * A6: the home worker is silent: the heartbeat age (EMF metric pdf-rag-api/HeartbeatAgeS) is above
   * 90 s (the API then answers 503 home_offline). The heartbeat schedule emits it every 5 min.
   */
  workerSilent: {
    name: `${PREFIX}-worker-silent`,
    threshold: 90,
    period: Duration.minutes(5),
    // The ApiStack rule pdf-rag-heartbeat emits the metric every 5 min, also without traffic. 2 of 2
    // periods: the alarm fires within about 10 min. Missing data = breaching: it also fires when the
    // schedule or the Lambda stops.
    evaluationPeriods: 2,
    missing: 'breaching',
  },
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
        // No 50 % alert here: a change of NotificationsWithSubscribers REPLACES the budget (the
        // change set of 2026-12-17 showed Replacement True; the fixed budget name would make the
        // replacement fail, and a new budget starts from zero). Alarms A1-A6 are the early warning.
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
      [
        'ApiSustained',
        ALARMS.apiSustained,
        new cw.Metric({
          namespace: 'AWS/Lambda',
          metricName: 'Duration',
          dimensionsMap: { FunctionName: fn },
          statistic: cw.Stats.SUM,
          period: ALARMS.apiSustained.period,
        }),
        `A4: ${fn} ran more than ${ALARMS.apiSustained.threshold / 3_600_000} Lambdas busy on average for 1 h ` +
          '(a sustained load, not a burst). The EC2 trigger: docs/plans/api-limits-v3.md §10.',
      ],
      [
        'ApiErrors',
        ALARMS.apiErrors,
        new cw.Metric({
          namespace: 'AWS/Lambda',
          metricName: 'Errors',
          dimensionsMap: { FunctionName: fn },
          statistic: cw.Stats.SUM,
          period: ALARMS.apiErrors.period,
        }),
        `A5: ${fn} had an unhandled error (Lambda Errors > 0 in 5 min). Read the log group of ${fn}.`,
      ],
      [
        'WorkerSilent',
        ALARMS.workerSilent,
        new cw.Metric({
          namespace: `${PREFIX}-api`,
          metricName: 'HeartbeatAgeS',
          statistic: cw.Stats.MAXIMUM,
          period: ALARMS.workerSilent.period,
        }),
        'A6: the home search worker sent no heartbeat for more than 90 s (searches get 503 home_offline). ' +
          'Check the unit pdf-rag-search-worker on the C240.',
      ],
    ];
    for (const [id, a, metric, description] of defs) {
      const alarm = new cw.Alarm(this, id, {
        alarmName: a.name,
        alarmDescription: description,
        metric,
        threshold: a.threshold,
        comparisonOperator: cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 'evaluationPeriods' in a ? a.evaluationPeriods : 1,
        datapointsToAlarm: 'evaluationPeriods' in a ? a.evaluationPeriods : 1,
        treatMissingData:
          'missing' in a && a.missing === 'breaching' ? cw.TreatMissingData.BREACHING : cw.TreatMissingData.NOT_BREACHING,
      });
      alarm.addAlarmAction(action);
      alarm.addOkAction(action);
    }
  }
}
