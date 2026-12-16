import { CfnOutput, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import { Construct } from 'constructs';
import { PREFIX } from './config';

export interface OwnerAuthStackProps extends StackProps {
  /**
   * OAuth redirect URLs: the query page of the web app (the web/ root). The
   * Vite dev server (http://localhost:5173/) is always in the list; the
   * production https page is added with `-c appUrls=` when its subdomain exists.
   */
  readonly callbackUrls: string[];
  readonly logoutUrls: string[];
}

/**
 * Owner sign-in (corpus-map-heatmap-v1 §5.2, decision A1).
 *
 * - One user, in group `owner`. No self sign-up: an admin creates the user.
 * - TOTP MFA required; no SMS.
 * - Public app client (no secret) for the authorization code grant with PKCE
 *   (`oidc-client-ts` in web/). Access and ID tokens last 15 min.
 * - No hosted domain until decision D1 (edge and domain).
 */
export class OwnerAuthStack extends Stack {
  public readonly userPool: cognito.UserPool;
  public readonly client: cognito.UserPoolClient;

  constructor(scope: Construct, id: string, props: OwnerAuthStackProps) {
    super(scope, id, props);

    this.userPool = new cognito.UserPool(this, 'OwnerPool', {
      userPoolName: `${PREFIX}-owner`,
      featurePlan: cognito.FeaturePlan.ESSENTIALS,
      selfSignUpEnabled: false,
      signInAliases: { username: true, email: true },
      signInCaseSensitive: false,
      standardAttributes: { email: { required: true, mutable: true } },
      autoVerify: { email: true },
      mfa: cognito.Mfa.REQUIRED,
      mfaSecondFactor: { otp: true, sms: false },
      passwordPolicy: {
        minLength: 14,
        requireLowercase: true,
        requireUppercase: true,
        requireDigits: true,
        requireSymbols: true,
        tempPasswordValidity: Duration.days(1),
      },
      accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
      deletionProtection: true,
      removalPolicy: RemovalPolicy.RETAIN,
    });

    new cognito.CfnUserPoolGroup(this, 'OwnerGroup', {
      userPoolId: this.userPool.userPoolId,
      groupName: 'owner',
      description: 'The project owner: owner routes (/api/owner/*) on the broker.',
    });

    this.client = this.userPool.addClient('WebClient', {
      userPoolClientName: `${PREFIX}-web`,
      generateSecret: false,
      // No direct password flows: sign-in goes through the authorization code grant only.
      authFlows: { userPassword: false, userSrp: false, custom: false, adminUserPassword: false },
      oAuth: {
        flows: { authorizationCodeGrant: true, implicitCodeGrant: false, clientCredentials: false },
        scopes: [cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.PROFILE],
        callbackUrls: props.callbackUrls,
        logoutUrls: props.logoutUrls,
      },
      supportedIdentityProviders: [cognito.UserPoolClientIdentityProvider.COGNITO],
      accessTokenValidity: Duration.minutes(15),
      idTokenValidity: Duration.minutes(15),
      refreshTokenValidity: Duration.hours(12),
      enableTokenRevocation: true,
      preventUserExistenceErrors: true,
    });

    new CfnOutput(this, 'UserPoolId', { value: this.userPool.userPoolId });
    new CfnOutput(this, 'WebClientId', { value: this.client.userPoolClientId });
    new CfnOutput(this, 'Issuer', {
      value: `https://cognito-idp.${this.region}.amazonaws.com/${this.userPool.userPoolId}`,
    });
  }
}
