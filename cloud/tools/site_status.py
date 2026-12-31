#!/usr/bin/env python3
"""Set, clear, or inspect the public site-wide status notice (/pages/_status/notice.json).

Examples:
  AWS_PROFILE=pdf-rag python3 cloud/tools/site_status.py set \\
    --level warning \\
    --title "Search Index Recovery" \\
    --message "Search is temporarily unavailable while Qdrant completes index recovery. Corpus map browsing remains online." \\
    --eta "~15:30 EST"

  AWS_PROFILE=pdf-rag python3 cloud/tools/site_status.py clear
  AWS_PROFILE=pdf-rag python3 cloud/tools/site_status.py show
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.request

DEFAULT_BUCKET = os.environ.get("PDF_RAG_SITE_BUCKET", "pdf-rag-site-373569318586-us-east-1")
DEFAULT_DIST = os.environ.get("PDF_RAG_DISTRIBUTION_ID", "E3VAJ1Z6RJV3AR")
DEFAULT_KEY = "pages/_status/notice.json"
DEFAULT_SITE_URL = "https://dtic.vampirevampirevampire.com/pages/_status/notice.json"


def put_notice(bucket: str, key: str, payload: dict, dist_id: str | None) -> None:
    import boto3

    session = boto3.Session(region_name=os.environ.get("AWS_REGION", "us-east-1"))
    s3 = session.client("s3")
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=body,
        ContentType="application/json",
        CacheControl="public, max-age=15, must-revalidate",
    )
    print(f"wrote s3://{bucket}/{key} ({len(body)} bytes)")
    if dist_id:
        try:
            cf = session.client("cloudfront")
            inv = cf.create_invalidation(
                DistributionId=dist_id,
                InvalidationBatch={
                    "Paths": {"Quantity": 1, "Items": [f"/{key}"]},
                    "CallerReference": f"notice-{int(dt.datetime.now(dt.timezone.utc).timestamp())}",
                },
            )
            print(f"invalidated /{key} on {dist_id}: {inv['Invalidation']['Id']}")
        except Exception as e:
            print(f"note: skipped CloudFront invalidation ({e}); max-age=15s will refresh automatically")


def main() -> int:
    ap = argparse.ArgumentParser(description="Manage the public site status notice.")
    ap.add_argument("--bucket", default=DEFAULT_BUCKET)
    ap.add_argument("--key", default=DEFAULT_KEY)
    ap.add_argument("--dist", default=DEFAULT_DIST, help="CloudFront distribution ID (empty to skip invalidation)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_set = sub.add_parser("set", help="Activate a site-wide banner/popup notice")
    p_set.add_argument("--level", choices=["info", "warning", "error"], default="warning")
    p_set.add_argument("--title", required=True)
    p_set.add_argument("--message", required=True)
    p_set.add_argument("--eta", default=None)

    sub.add_parser("clear", help="Deactivate the current site-wide notice")
    sub.add_parser("show", help="Fetch and print the live notice from CloudFront")

    args = ap.parse_args()
    if args.cmd == "show":
        try:
            with urllib.request.urlopen(DEFAULT_SITE_URL, timeout=10) as r:
                print(json.dumps(json.loads(r.read().decode("utf-8")), indent=2))
        except Exception as e:
            print(f"no active notice ({e})")
        return 0

    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if args.cmd == "set":
        payload = {
            "active": True,
            "level": args.level,
            "title": args.title,
            "message": args.message,
            "eta": args.eta,
            "updated_at": now,
        }
    else:
        payload = {
            "active": False,
            "level": "info",
            "title": "",
            "message": "",
            "eta": None,
            "updated_at": now,
        }

    put_notice(args.bucket, args.key, payload, args.dist or None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
