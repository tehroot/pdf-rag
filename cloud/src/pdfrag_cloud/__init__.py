"""pdf-rag public search in AWS: the API Lambda (api.py) and the home search-worker (worker.py).

The model is tehroot/roman_imagery_pipeline (docs/cloud-design.md, src/roman_pipeline/cloud/):
the DynamoDB table is the job queue, the home worker polls it with outbound HTTPS only.
Plan: docs/plans/public-search-v2.md.
"""
