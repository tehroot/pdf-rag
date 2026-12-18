# Run: the viewer country in the query log (2026-12-17)

Worker C, all times UTC. PR #90 (commit `c9bf8ce`, main `05963c2`). Each deploy ran on the user's
word in worker C's window.

The user: "are we logging country of origin per query, I would like that if we could".

## Decisions

| Decision | The user's words / reason |
|---|---|
| No new terms version; the country is logged under `terms-v1` | "Eh we don't need a new terms, we already say we're collecting basically all of this information." |
| Country only (ISO 3166-1 alpha-2) | The user asked for the country. The region (for example `US-CA`), city, postal code, latitude/longitude and ASN are never read: a finer location, with the search text and the daily network key, makes a person easier to identify. |
| No gate on the terms version | With the decision above a gate has no purpose, and a gate on `terms-v1` would drop the country after a later terms version. |

## Data path

```mermaid
graph LR
  V[visitor] --> CF["CloudFront /api/*<br/>policy AllViewerExceptHostHeader<br/>adds cloudfront-viewer-country"]
  CF --> L["Lambda pdf-rag-api<br/>caller(): 2 upper-case letters, else none"]
  L -->|"job item: country (all tiers and kinds)"| T[(pdf-rag-jobs)]
  T -->|"claim (ALL_NEW)"| W["C240 worker<br/>log_record()"]
  W -->|"country: XX or null"| S3[("site bucket log/anonymous/, log/account/")]
```

| Part | Change |
|---|---|
| `jobs.viewer_country()` | accepts only `^[A-Z]{2}$`; else `None` |
| `api.caller()` | reads `cloudfront-viewer-country` (HTTP API payload 2.0: lower-case header names, as for `cloudfront-viewer-address`) |
| `jobs.new_job()` | adds `country` only when it is known (no attribute otherwise) |
| `worker.log_record()` | `"country"` from the job item; `null` for an unknown country or an older item |
| Tests | cloud 168 pass (5 new: header values; the event with the other location headers, which are ignored; the item for all tiers; the log record and old items; the S3 log end to end) |

**Older log records cannot get a country.** The log keeps only a hashed caller key, not the address,
so no field can be filled in later. Records from before 18:55:31 have no `country` field.
Records from 18:51:39 to 18:55:31 (the new Lambda with the old worker) also have no field.

## Step 1: the Api Lambda (18:51:39)

```
cd infra && AWS_PROFILE=pdf-rag npx cdk deploy Api --exclusively --no-execute \
  --change-set-name pdf-rag-country --require-approval never
```

Change set: the only static change was `AWS::Lambda::Function` `Code` + `Metadata`, with no
replacement. 8 other rows (5 `Lambda::Permission`, the search `Integration`, the heartbeat
`Events::Rule` and its permission) were **Dynamic** re-reads of the function ARN (or the rule ARN),
`ChangeSource` `ResourceAttribute`. A code update does not change the ARN, so those rows are not real
changes.

The first check script stopped before the execute, because its rule accepted only the `Code` row.
Worker C read the details and fixed the rule: static changes only on the function `Code`/`Metadata`;
other rows only Dynamic with the cause `Fn….Arn` or `Heartbeat….Arn`. The same change set then
passed and was executed.

| Check | Result |
|---|---|
| Stack | `UPDATE_COMPLETE` |
| Search through the public API | 200, 2.49 s, 20 hits |
| New job item | `search`, `country: US` |
| Scheduled heartbeat after the deploy | 18:55:21 `{"online":true,"age_s":10.3}`; A6 OK |
| Alarms A1–A6 | OK |

## Step 2: the C240 worker (18:55:31)

The wheel from `05963c2`; the unit did not change (equal to main since S4), so no unit install. As
before: build, copy, sha256 check on the host, `pip install --no-index --no-deps --force-reinstall`,
one restart.

| Check | Before (18:55:27) | After (18:55:59) |
|---|---|---|
| Worker | active, `--slots 40`, 57 MB | active, `--slots 40`, 49 MB, 0 restarts, "waiting for jobs" |
| `/api/health` | online, queue 0 / 128 | online, queue 0 / 128 |
| Alarms A1–A6 | OK | OK |
| Search through the public API | — | 200, 2.24 s, 20 hits |
| Newest log record (18:56:04) | — | `country: US`, `terms: terms-v1` |

Rollback: the Api stack from `a28f238` (the Lambda without the country code), then the worker wheel
from `9adf0c6`. Each side accepts the other version: an old worker ignores the attribute, and a new
worker writes `null` when the attribute is missing.

## Open

None. The one open item is closed:

- Closed: the owner query-log view now reads `country` (PR #92). It writes `countries.json` and
  `country/<CC>/`, and the dev build of `/owner` has a Country filter.
