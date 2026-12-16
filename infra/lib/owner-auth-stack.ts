import { CfnOutput, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import { Construct } from 'constructs';
import { PREFIX } from './config';

export interface OwnerAuthStackProps extends StackProps {
  /**
   * OAuth redirect URLs: the query page of the web app (the web/ root). The
   * Vite dev server (http://localhost:5175/, web/vite.config.ts) is always in the list; the
   * production https page is added with `-c appUrls=` when its subdomain exists.
   */
  readonly callbackUrls: string[];
  readonly logoutUrls: string[];
  /**
   * The Cognito login domain (for example auth.dtic.example.com) and its us-east-1
   * certificate. Set only after the site name resolves: Cognito refuses a custom
   * domain whose parent does not resolve to an IP address (roman infra §4a step 3).
   */
  readonly authDomain?: { domainName: string; certificate: acm.ICertificate };
}

/**
 * Owner sign-in (corpus-map-heatmap-v1 §5.2, decision A1).
 *
 * - One user, in group `owner`. No self sign-up: an admin creates the user.
 * - TOTP MFA required; no SMS.
 * - Public app client (no secret) for the authorization code grant with PKCE
 *   (`oidc-client-ts` in web/). Access and ID tokens last 15 min.
 * - Login domain: the custom domain only (no Cognito prefix domain, decision Q3).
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
      description: 'The project owner: tier owner on /api/* (public-search-v2 §3), owner routes later.',
    });

    // Invited members (public-search-v2 §3, tier member); the owner adds people by hand (roman's flow).
    new cognito.CfnUserPoolGroup(this, 'MembersGroup', {
      userPoolId: this.userPool.userPoolId,
      groupName: 'members',
      description: 'Invited members: tier member on /api/* (public-search-v2 §3).',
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

    if (props.authDomain) {
      const domain = this.userPool.addDomain('AuthDomain', {
        customDomain: {
          domainName: props.authDomain.domainName,
          certificate: props.authDomain.certificate,
        },
      });
      new CfnOutput(this, 'AuthCnameTarget', {
        // The CloudFormation attribute, not domain.cloudFrontEndpoint: that one adds a
        // custom resource (a Lambda function and a role) for a describe call.
        value: (domain.node.defaultChild as cognito.CfnUserPoolDomain).attrCloudFrontDistribution,
        description: `Cloudflare: CNAME ${props.authDomain.domainName} -> this name, DNS only (grey cloud)`,
      });
      new CfnOutput(this, 'LoginUrl', { value: `https://${props.authDomain.domainName}` });
    }

    new CfnOutput(this, 'UserPoolId', { value: this.userPool.userPoolId });
    new CfnOutput(this, 'WebClientId', { value: this.client.userPoolClientId });
    new CfnOutput(this, 'Issuer', {
      value: `https://cognito-idp.${this.region}.amazonaws.com/${this.userPool.userPoolId}`,
    });
  }
}
