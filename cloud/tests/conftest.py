"""Shared fixtures: a simulated table and bucket (moto) with the keys and index of infra/lib/api-stack.ts."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import boto3
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

TABLE, BUCKET, REGION = "pdf-rag-jobs", "pdf-rag-site-111111111111-us-east-1", "us-east-1"


@pytest.fixture
def aws(monkeypatch):
    from moto import mock_aws

    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": REGION, "AWS_REGION": REGION, "PDF_RAG_JOBS_TABLE": TABLE,
                 "PDF_RAG_SITE_BUCKET": BUCKET}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name=REGION)
        ddb.create_table(
            TableName=TABLE, BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"},
                                  {"AttributeName": "dispatch", "AttributeType": "S"},
                                  {"AttributeName": "lease_until", "AttributeType": "N"}],
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            GlobalSecondaryIndexes=[{"IndexName": "dispatch-lease",
                                     "KeySchema": [{"AttributeName": "dispatch", "KeyType": "HASH"},
                                                   {"AttributeName": "lease_until", "KeyType": "RANGE"}],
                                     "Projection": {"ProjectionType": "KEYS_ONLY"}}])
        boto3.client("s3", region_name=REGION).create_bucket(Bucket=BUCKET)
        from pdfrag_cloud.aws import Cloud

        yield Cloud(TABLE, BUCKET, REGION)


def beat(cloud, age: float = 0.0) -> None:
    """A worker heartbeat `age` seconds old."""
    cloud.heartbeat("test-worker", {"jobs": 0}, time.time() - age)
