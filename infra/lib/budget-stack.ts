import { Stack, StackProps } from 'aws-cdk-lib';
import * as budgets from 'aws-cdk-lib/aws-budgets';
import { Construct } from 'constructs';
import { PREFIX, PROJECT_TAG } from './config';

export interface BudgetStackProps extends StackProps {
  /** Monthly limit in USD. */
  readonly monthlyUsd: number;
  /** Alert address. Give it with `-c budgetEmail=...`; never commit it. */
  readonly email: string;
}

/**
 * The pdf-rag monthly cost budget, filtered by the `project=pdf-rag` tag.
 *
 * The filter sees cost only after the cost allocation tag `project` is ACTIVE
 * (an account-level billing setting). Activation is not retroactive.
 * The roman budgets (`roman-sky-*`) are account-wide and are not changed here.
 */
export class BudgetStack extends Stack {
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
  }
}
