import { CfnOutput, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { PREFIX } from './config';

/**
 * The query log bucket (public-search-v1 §4.6). The brokers upload JSON lines
 * and embeddings here. Query text and query embeddings are research data and
 * are as sensitive as the text, so the bucket is private and TLS only.
 *
 * No expiry rule: retention is decision D7. The only lifecycle rule removes
 * incomplete multipart uploads, which hold no complete log object.
 */
export class QueryLogStack extends Stack {
  public readonly bucket: s3.Bucket;

  constructor(scope: Construct, id: string, props: StackProps = {}) {
    super(scope, id, props);

    this.bucket = new s3.Bucket(this, 'QueryLog', {
      bucketName: `${PREFIX}-query-log-${this.account}-${this.region}`,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      minimumTLSVersion: 1.2,
      versioned: true,
      lifecycleRules: [
        {
          id: 'abort-incomplete-multipart',
          abortIncompleteMultipartUploadAfter: Duration.days(7),
        },
      ],
      removalPolicy: RemovalPolicy.RETAIN,
    });

    new CfnOutput(this, 'QueryLogBucketName', { value: this.bucket.bucketName });
  }
}
