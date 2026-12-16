import { CfnOutput, Stack, StackProps } from 'aws-cdk-lib';
import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import { Construct } from 'constructs';
import { PREFIX } from './config';

export interface CertStackProps extends StackProps {
  /** The site name, for example dtic.example.com. */
  readonly siteDomain: string;
  /** The Cognito login name, for example auth.dtic.example.com. */
  readonly authDomain: string;
}

/**
 * The ACM certificate for the site and the Cognito login domain (us-east-1:
 * CloudFront and Cognito custom domains accept only us-east-1 certificates).
 *
 * DNS validation without a Route 53 zone: the DNS is at Cloudflare. The stack
 * stays CREATE_IN_PROGRESS until the two validation CNAMEs exist there
 * (`aws acm describe-certificate`; a pending request expires after 72 h).
 * Its own stack, so that the site stack never waits on DNS.
 */
export class CertStack extends Stack {
  public readonly certificate: acm.Certificate;

  constructor(scope: Construct, id: string, props: CertStackProps) {
    super(scope, id, props);
    if (this.region !== 'us-east-1' && !this.region.startsWith('${')) {
      throw new Error('CertStack must be in us-east-1');
    }

    this.certificate = new acm.Certificate(this, 'Site', {
      certificateName: `${PREFIX}-site`,
      domainName: props.siteDomain,
      subjectAlternativeNames: [props.authDomain],
      validation: acm.CertificateValidation.fromDns(),
    });

    new CfnOutput(this, 'CertificateArn', { value: this.certificate.certificateArn });
  }
}
