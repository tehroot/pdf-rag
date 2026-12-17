# Bulk page-image cache in S3, and a price projection (v1, PLAN)

**Status (2026-12-17):** plan for the user's review. M0b (the size measurement, §7) is done:
the numbers below use the measured sizes. No bulk render, no upload, no heavy job on the
C240 and no S3 write until the user gives the go for each step. The C240 serves live
searches; the user asked that nothing loads it down or changes the routes.

**Request (user):** "I like a plan for the s3 caching bulk and a pricing projection,
especially as corpus sizes rise".

## 1. Summary

- **Recommendation:** pre-cache the 256 px thumbnails only. 512 and 1024 stay on demand.
- **Cost of 256 for today's corpus (934,834 pages):** about 31 GiB (measured mean 36.2 KB
  per copy). That fits in the S3 storage credit of the CloudFront Pro plan (50 GB of S3
  Standard a month, §5.2), so the storage is about \$0 a month. The one-time PUT requests
  cost about \$4.67.
- **The real cost is on the home side:** about 293 GB of reads from `tank` (the source
  PNGs), 1–2 CPU cores, and about 2.1 h of the full 35 Mbit/s uplink. The job is throttled
  to 7 Mbit/s (about 20 % of the uplink, about 24 pages/s), so it takes about 11 h of window
  time. It runs only in a quiet window and pauses on live load (§3.5).
- **The budget passes \$25 a month:** at about 14.4 M pages with 256 only, at about 3.5 M
  pages with 256 + 512, and at about 1.1 M pages (close to today's corpus) if all three
  widths are cached (§6).

## 2. Today

```mermaid
flowchart LR
  B[Browser] -->|"① GET /pages/doc/page/w.png"| CF[CloudFront /pages/*]
  CF --> S3[(site bucket pages/)]
  CF -.->|"403: no copy yet"| B
  B -->|"② GET /api/page/...?w="| L[Lambda: page job + quota]
  L --> T[(job table)]
  T --> W["home worker (C240)<br/>2 page slots in server-search"]
  W -->|"GET 127.0.0.1:8085/v1/page/doc/page?w="| SS["server-search<br/>PageService.scaleToWidth"]
  SS -->|"read"| PS[("/tank/page-images<br/>dtic_archive: 934,834 PNG, ≈ 293 GB")]
  W -->|"PUT pages/doc/page/w.png<br/>(IAM user pdf-rag-search-worker)"| S3
  L -->|"302 → ③ /pages/..."| B
```

- Key format: `pages/<doc_id>/<page>/<w>.png`, `w` in {256, 512, 1024}. The worker PUTs
  with `Content-Type: image/png` and `Cache-Control: public, max-age=31536000, immutable`.
- The bytes come from `PageService.scaleToWidth` (Java ImageIO: halve, then one bilinear
  step, PNG); the ETag is the SHA-256 of the bytes, and the worker checks it before the PUT.
- On 2026-12-17 the bucket held 426 objects under `pages/` (about 41 MB). The web shows a
  256 px thumbnail per hit (5 hits by default; the depth control offers 5, 10, 25, 50, 100).
  The page view uses 1024.
- A miss costs a 403 at the edge, an `/api/page` call (API Gateway, Lambda, DynamoDB, a
  page quota unit), a worker job and a second `/pages/` GET. A pre-cached page costs one
  CloudFront request.

## 3. The bulk job

```mermaid
flowchart LR
  subgraph mac["Mac (admin SSO, read only)"]
    LS["list pages/ once<br/>→ existing-keys file"]
  end
  subgraph c240["C240 (systemd-run unit, nice 19, CPU and memory caps)"]
    M["manifest: (doc, page) from the page store<br/>minus existing keys"] --> R["PageBulk (Java, in the server-search image)<br/>same scaleToWidth, same JDK"]
    PS[("/tank/page-images")] -->|"read (TAP: ARC/L2ARC)"| R
    R -->|"PNG + SHA-256"| SP[("spool dir<br/>max 2 GB")]
    SP --> U["uploader (Python, boto3)<br/>token bucket ≤ 7 Mbit/s (TAP: uplink)"]
    G["Prometheus 127.0.0.1:9090<br/>(c240mon)"] -->|"pause rules (TAP: live load)"| R
    G --> U
    U --> CK[("checkpoint:<br/>uploaded keys + VersionId")]
  end
  LS -->|"copy"| M
  U -->|"PUT If-None-Match: *<br/>(TAP: credentials)"| S3[(site bucket pages/)]
```

### 3.1 Same code path, identical bytes

| Option | How | Bytes | Load on live search |
|---|---|---|---|
| E1: call the endpoint | the bulk job calls `127.0.0.1:8085/v1/page/...` as the worker does | identical (the same code) | uses the 2 page slots that live page requests need; **rejected** |
| **E2: `PageBulk` main class (recommended)** | a small new main class in `server-search` that calls `PageService.scaleToWidth` and reads the page store with the same path layout; it runs as its own container **from the same server-search image** (the same JDK, so the same ImageIO encoder) | identical; checked (§3.6) | no page slot used; own CPU and memory caps |
| E3: Pillow or another encoder | a Python resize | different bytes (same size and look) | — **rejected**: the coordinator and the plan require identical outputs |

E2 needs a code change in `server-search` (a new class, unit tests, an image build). The
running `pdf-rag-server-search` container does not change.

### 3.2 Widths

| Width | Bulk? | Why |
|---|---|---|
| **256** | **yes** | every hit shows one; small (mean 36.2 KB, measured); fits in the Pro S3 credit for today's corpus |
| 512 | no, on demand | about 3× the bytes (mean 110.5 KB); no current view uses it as a default |
| 1024 | no, on demand | about 9× the bytes (mean 315.7 KB); one per page view; at today's corpus (275 GiB) it alone is more than the S3 credit |

### 3.3 Skip what exists (no overwrite, no noncurrent versions)

- Before the run, the Mac (admin SSO) lists `pages/` once (1 LIST per 1,000 keys) and makes
  the existing-keys file. The manifest skips those keys.
- Every PUT carries `If-None-Match: *` (S3 conditional write). If the worker made the same
  key in the meantime, S3 answers 412 and the job counts the key as "exists". So the bulk
  job never overwrites an object and makes no noncurrent version (the bucket keeps
  noncurrent `pages/` versions for 30 days).
- The worker itself PUTs without the condition. If the worker makes a key after the bulk
  job, it overwrites it with the same bytes; that makes one noncurrent version, which
  expires after 30 days (a cost of the order of \$0.000001 each).

### 3.4 Credentials

| Option | Scope | For | Against |
|---|---|---|---|
| **C1: a separate IAM user `pdf-rag-page-bulk` (recommended)** | `s3:PutObject` on `arn:aws:s3:::<site bucket>/pages/*/256.png` only; condition: the request must carry `If-None-Match` (condition key `s3:if-none-match`; verify the key name at build); permissions boundary as the worker | least privilege; its own access key; removed after the run | one CDK change in the Api stack (`cdk deploy Api`), and a second deploy to remove it |
| C2: the worker's key (`pdf-rag-search-worker`) | `PutObject` on `pages/*` and `log/*` | no infra change | a shared credential; a bug could write `log/*` or other widths; it cannot be revoked without stopping the worker |

The key goes only into a root-only file on the C240 (as for the worker). No `ListBucket`,
no `GetObject`, no `DeleteObject` for the bulk user.

### 3.5 Throttle, pause, resume

| Resource | Limit |
|---|---|
| CPU | `PageBulk` container: `--cpus 2`, `nice 19`. M0b: 33 ms per 256 copy (p50, 58 ms p90) on one core, under amd64 emulation on the Mac; one C240 core is likely faster. One core gives about 25–30 pages/s, more than the uplink throttle allows |
| Memory | `PageBulk` 1 GB (`-Xmx768m`); uploader `MemoryMax=256M`; spool ≤ 2 GB on the boot SSD |
| Uplink | uploader token bucket ≤ 7 Mbit/s (20 % of 35 Mbit/s): about 24 pages/s × 36.2 KB |
| tank reads | ≈ 24 files/s × 314 KB (mean source PNG, M0b) ≈ 7.5 MB/s, about 70 IOPS |
| ARC / L2ARC | a one-pass read of about 293 GB would push Qdrant's hot data out of the 24 GiB ARC and the L2ARC NVMe. Fix: set `primarycache=metadata` and `secondarycache=metadata` on `tank/page-images` for the run (a ZFS property, reversible, the user's go), or open the files with `O_DIRECT` (`direct=standard` is set, OpenZFS 2.3 honors it) |
| Time | a quiet window that the user picks (for example 01:00–07:00 local) |

**Pause rules** (both processes read Prometheus on `127.0.0.1:9090` every 30 s; pause for
at least 5 min, resume when all are clear again):

- Qdrant REST or gRPC requests above the night baseline (live searches).
- tank HDD read await (p95 over 1 min) above 20 ms, or utilisation above 40 %.
- `eno2` transmit from other processes above 10 Mbit/s.
- load average above 24, or swap in use.
- a stop file (`touch /srv/page-bulk/STOP`) for a manual stop.

**Resume:** the checkpoint file lists each uploaded key with its VersionId and SHA-256. A
restart skips those keys. A key that got 412 goes to the "exists" list.

### 3.6 Dry run, pilot, verification

1. **Dry run:** `PageBulk --dry-run --limit 1000`: render to the spool, no upload; print
   pages/s, CPU, size distribution.
2. **Byte identity:** render the keys that already exist in S3 (426 objects; the Mac
   downloads them with admin SSO) and compare the SHA-256. All must match. This needs no
   call to the live endpoint.
3. **Pilot:** upload 1,000 keys. Check: the count in the checkpoint = the count of new
   objects (Mac listing); 20 random keys through CloudFront return 200,
   `Content-Type: image/png`, `Cache-Control: ... immutable` and the expected SHA-256; the
   web shows the pilot pages with no `/api/page` call (browser network tab).
4. **Full run** in windows, with the same checks at the end.

### 3.7 Rollback

- The checkpoint has each key and its VersionId. Rollback = `delete-objects` with the
  VersionId (from the Mac, admin SSO; batches of 1,000). That removes the object version
  itself, with no delete marker and no noncurrent copy.
- The keys that the worker made are not in the checkpoint, so a rollback does not touch them.
- C1: delete the IAM user and its key (CDK). ZFS: restore `primarycache=all`,
  `secondarycache=all`.

## 4. Upload volume and time (uplink 35 Mbit/s, the user, 2026-12-17)

Sizes: the M0b means (256: 36.2 KB, 512: 110.5 KB, 1024: 315.7 KB; §7). 1 GiB = 2³⁰ bytes.

| Pages | 256 GiB | full uplink | at the 7 Mbit/s throttle | CPU, 1 core at 25 pages/s | +512 GiB | +512 at full uplink | +1024 GiB | +1024 at full uplink |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 934,834 (today) | 31 | 2.1 h | 11 h | 10 h | 96 | 7 h | 275 | 19 h |
| 1 M | 34 | 2.3 h | 11 h | 11 h | 103 | 7 h | 294 | 20 h |
| 5 M | 168 | 11.5 h | 57 h | 56 h | 514 | 35 h | 1,470 | 100 h |
| 10 M | 337 | 23 h | 115 h | 111 h | 1,029 | 70 h | 2,941 | 200 h |
| 50 M | 1,684 | 115 h | 574 h (24 d) | 556 h | 5,143 | 351 h | 14,703 | 1,002 h |

- For today's corpus with 256 only: about 11 h of window time in total (the throttled
  uplink and one CPU core take about the same time), for example 2–3 nights of 5 h.
- New pages after the bulk run: a small "new pages" job after each ingest batch (the same
  `PageBulk`, with a manifest of the new doc ids) keeps the cache full. Without it, new
  pages fall back to the on-demand path, which still works.
- **Effect on live search:** watch the c240mon "C240 overview" dashboard (Qdrant request
  latency p95, tank disk await, `eno2` transmit). The pause rules act before a person sees it.

## 5. Prices (us-east-1, read 2026-12-17)

### 5.1 S3

From the AWS Pricing API (`aws pricing get-products --service-code AmazonS3`, region code
us-east-1), 2026-12-17. Page: https://aws.amazon.com/s3/pricing/

| Item | Price |
|---|---|
| S3 Standard storage | \$0.023 per GB-month (first 50 TB), \$0.022 (next 450 TB), \$0.021 (over 500 TB) |
| S3 Standard-IA storage | \$0.0125 per GB-month; **minimum billable object size 128 KB**; minimum 30 days; retrieval \$0.01 per GB |
| S3 Glacier Instant Retrieval | \$0.004 per GB-month; **minimum 128 KB**; minimum 90 days; retrieval \$0.03 per GB |
| S3 Intelligent-Tiering | Frequent \$0.023, Infrequent \$0.0125, Archive Instant \$0.004 per GB-month; monitoring \$0.0025 per 1,000 objects a month (published value; the Pricing API query did not return it); **objects < 128 KB are not monitored, not tiered, and stay at the Frequent rate** (S3 pricing page footnote) |
| PUT (Standard) | \$0.005 per 1,000 |
| GET (Standard) | \$0.0004 per 1,000 |
| PUT / GET (Standard-IA) | \$0.01 / \$0.001 per 1,000 |
| PUT / GET (Glacier IR) | \$0.02 / \$0.01 per 1,000 |
| A PUT that fails with 412 | not stated on the pricing page; the plan avoids most of them with the existing-keys file |

### 5.2 CloudFront flat-rate plans

From https://aws.amazon.com/cloudfront/pricing/ and
https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html
(read 2026-12-17; neither page shows a date).

| Plan | Price a month | Requests | Data transfer | S3 Standard storage credit |
|---|---:|---:|---:|---:|
| Free | \$0 | 1 M | 100 GB | 5 GB |
| **Pro (today)** | **\$15** | **10 M** | **50 TB** | **50 GB** |
| Business | \$200 | 125 M | 50 TB | 1 TB |
| Premium | \$1,000 | 500 M | 50 TB | 5 TB |

- "No overage charges". The allowances "are not hard limits". E-mail at 50, 80 and 100 %. A
  first spike up to 3× the allowance in a month has no effect. If usage stays well above the
  allowance without an upgrade, "your traffic delivery might be adjusted" (fewer or more
  distant edges).
- The S3 credit "offsets S3 Standard storage costs" in the payer account, for any bucket. It
  does not cover Standard-IA, Glacier IR or Intelligent-Tiering, and the page does not say
  that it covers requests.
- Requests blocked by AWS WAF do not count. The docs do not say if cache hits or origin 403s
  count; the plan assumes every request that reaches CloudFront counts.

### 5.3 Which storage class (per object per month)

Per million objects per month, with the M0b means. Share of objects ≥ 128 KiB (M0b):
256: 1 of 1,000; 512: 247 of 1,000; 1024: 864 of 1,000.

| Width (mean) | Standard | Standard-IA (128 KB min) | Glacier IR (128 KB min) | Intelligent-Tiering |
|---|---:|---:|---:|---|
| 256 (36.2 KB) | \$0.77 | \$1.53 | \$0.49 | = Standard (too small to tier) |
| 512 (110.5 KB) | \$2.37 | \$1.53 | \$0.49 | only a quarter of the objects can tier; the \$2.50 fee per M is more than the saving |
| 1024 (315.7 KB) | \$6.76 | \$3.68 | \$1.18 | after 30 days without access: \$0.59 less; after 90 days: \$3.09 less (fee included) |

- **256: Standard.** Glacier IR saves \$0.29 per M objects a month, but each origin fetch
  costs about \$10.6 per M more, and each PUT \$15 per M more. It pays only if an object is
  fetched from S3 less than once in 37 months, and the extra PUT takes 52 months to pay
  back. Glacier IR also falls outside the Pro S3 credit.
- **512: Standard.** Standard-IA would save about \$0.84 per M objects a month, but costs
  more per origin fetch and falls outside the S3 credit. At 1–10 M objects the difference
  is \$1–8 a month; revisit only if 512 is pre-cached at scale.
- **1024: Standard now** (on demand, so the stored objects are the viewed ones).
  Intelligent-Tiering pays when there are millions of cold 1024 copies: at 10 M objects,
  up to about \$27 a month less than \$68. A lifecycle rule `pages/*/1024.png` →
  Intelligent-Tiering is the lever then.

## 6. Projection as the corpus grows

Assumptions: S3 Standard; the M0b means (§4); the Pro S3 credit (50 GB) minus the other S3
Standard data in the account (about 1.2 GB on 2026-12-17: the site bucket about 0.13 GB,
the other buckets of the account about 1.1 GB); PUTs once per object. CloudFront requests: §6.2.

### 6.1 S3 per month and one time

| Pages | 256: GiB / \$ a month (before credit) | 256 + 512 | 256 + 512 + 1024 | One-time PUTs per width |
|---:|---:|---:|---:|---:|
| 934,834 | 31 / \$0.72 → **\$0 after the credit** | 128 / \$2.94 → \$1.81 | 403 / \$9.26 → \$8.14 | \$4.67 |
| 1 M | 34 / \$0.77 → \$0 | 137 / \$3.14 → \$2.02 | 431 / \$9.90 → \$8.78 | \$5 |
| 5 M | 168 / \$3.87 → \$2.75 | 683 / \$15.70 → \$14.58 | 2,153 / \$49.52 → \$48.40 | \$25 |
| 10 M | 337 / \$7.75 → \$6.63 | 1,366 / \$31.41 → \$30.28 | 4,306 / \$99.04 → \$97.92 | \$50 |
| 50 M | 1,684 / \$38.74 → \$37.62 | 6,828 / \$157.04 → \$155.91 | 21,530 / \$495.20 → \$494.08 | \$250 |

With the Business plan (\$200), the S3 credit is 1 TB: 256 for up to about 30 M pages costs
\$0 in storage.

### 6.2 CloudFront requests

Requests per search: about 4 to the API (`/api/search` and the polls) plus 1 per thumbnail
(k = 5 by default, up to 100), plus the page views (1 request each, 1024 px). A first visit
also loads about 15 SPA files. A miss adds 2–3 requests (the 403, `/api/page`, the second
`/pages/` GET). **So pre-caching lowers the request count.**

| Searches a month | k = 5 | k = 25 | k = 100 |
|---:|---:|---:|---:|
| 100,000 | 0.9 M | 2.9 M | 10.4 M |
| 500,000 | 4.5 M | 14.5 M | 52 M |
| 1,000,000 | 9 M | 29 M | 104 M |

The Pro allowance (10 M) is reached at about 1.1 M searches a month at k = 5, or about
100,000 at k = 100. Pre-caching does not change when this happens, because traffic decides
it, not the cache. Business (\$200) covers 125 M.

### 6.3 The \$25 budget (`pdf-rag-monthly`)

The budget includes the \$15 Pro plan, so about \$10 a month is left for API Gateway,
Lambda, DynamoDB, S3 requests and storage above the credit. On 2026-12-17 the budget showed
\$0.04 actual spend for the month.

| Cache | Over \$25 a month (storage alone uses the \$10) |
|---|---|
| 256 only | at about **14.4 M pages** (the credit covers about 1.45 M pages; \$10 buys 435 GiB more) |
| 256 + 512 | at about **3.5 M pages** |
| 256 + 512 + 1024 | at about **1.1 M pages**: close to today's corpus |
| The month of the 256 bulk run | +\$4.67 one time (PUTs) for today's corpus: within the \$10 if the other spend that month stays below about \$5 |

These limits assume no other spend. Live traffic (Lambda, API Gateway, DynamoDB) moves them
down.

### 6.4 Home side (not priced here)

The page store grows with the corpus: about 314 KB per source page (M0b mean), so about
3.1 TB at 10 M pages and about 15.7 TB at 50 M pages. `tank` has 18.2 TB in total. That is a disk
question for the storage expansion plan, not for this cache. No purchase is in this plan,
so the Cluster Build Ledger was not read.

## 7. Page-copy sizes (M0b, measured 2026-12-17)

The first estimates came from the 426 copies in S3 (206 / 205 / 11 per width). Those are the
pages that users and tests asked for, not a random sample. M0b measured a random sample.

**Method (option M0b, the user's choice):**

1. 1,000 pages drawn uniformly (seed 1) from the 934,834 pages of the map's page shards
   (`map/g1/pages/`, on the Mac). So the C240 did not list its page store.
2. The 1,000 source PNGs plus 20 pages with a 256 copy in S3 (about 308 MB) were copied
   from the C240 in one `tar` stream at `nice 19`, `ionice` idle, capped at 10 MB/s (39 s).
3. On the Mac: `scaleToWidth`, copied verbatim from `PageService`, in `eclipse-temurin:21`
   (amd64, JDK 21.0.13; the server-search runtime base is `eclipse-temurin:21-jre`).

**Byte identity:** for all 20 pages with a 256 copy in S3, the SHA-256 of the M0b output
equals that of the S3 object (20 of 20). So this code and JDK make the same bytes as the
worker. That also shows that `PageBulk` (E2) in the server-search image can make identical
copies.

| Width | Mean | 95 % CI of the mean | p10 | p50 | p90 | p99 | max | ≥ 128 KiB | S3 sample mean (biased) |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 256 | 36.2 KB | 35.1–37.2 KB | 18.2 KB | 33.4 KB | 59.8 KB | 88.3 KB | 176.5 KB | 1 of 1,000 | 44.7 KB |
| 512 | 110.5 KB | 106.3–114.6 KB | 50.5 KB | 95.6 KB | 194.2 KB | 324.9 KB | 716.7 KB | 247 of 1,000 | 128.6 KB |
| 1024 | 315.7 KB | 299.9–331.5 KB | 114.7 KB | 245.9 KB | 621.2 KB | 1,265.2 KB | 2,569.7 KB | 864 of 1,000 | 396 KB |

- Source pages: mean 314 KB (p50 170 KB, p90 720 KB), about 1,060–1,280 px wide. 7 of the
  1,000 were already at most 1024 px wide, so the 1024 copy is the stored file.
- Time per copy (single thread, amd64 emulated on the Mac, decode included): 256 p50 33 ms
  (p90 58 ms); 512 p50 40 ms; 1024 p50 76 ms. The C240 time is not measured; the dry run
  (B3) measures it.
- The S3 sample overstated the sizes by 19 % (256), 16 % (512) and 25 % (1024).
- The 1,020 files and the results stay in the session's scratch area on the Mac; nothing is
  kept on the C240.

## 8. Steps and gates (each one needs the user's go)

| Step | What | Host or S3 effect |
|---|---|---|
| M0 | size measurement (§7) | **done (M0b, 2026-12-17)** |
| B1 | `PageBulk` class + uploader + tests (code only, PR) | none; **go 2026-12-17** (during the freeze: code only) |
| B2 | IAM user C1 (CDK) | one IAM user, one key |
| B3 | dry run + byte identity on the C240, in the window | reads, CPU, no upload |
| B4 | pilot 1,000 keys + checks (§3.6) | 1,000 S3 objects |
| B5 | full 256 run in windows | about 934,000 S3 objects, about 31 GiB |
| B6 | remove the IAM user; restore the ZFS cache properties; run doc | — |

## 9. Decisions for the user

| # | Decision | Options | Recommendation |
|---|---|---|---|
| K1 | Widths | 256 only / +512 / all | **decided 2026-12-17: 256 only** |
| K2 | Code path | E2 `PageBulk` (same image) / E1 endpoint | **E2** (M0b showed identical bytes) |
| K3 | Credentials | C1 own IAM user / C2 worker key | **decided 2026-12-17: C1** |
| K4 | ARC/L2ARC protection | ZFS `primarycache`/`secondarycache=metadata` during the run / `O_DIRECT` | **decided 2026-12-17: the ZFS properties during the run** (the change itself needs its own go) |
| K5 | Window and throttle | for example 01:00–07:00, 7 Mbit/s | the user's quiet hours |
| K6 | M0 | M0a / M0b / later | **decided: M0b, done** |
| K7 | New pages after ingest | a small job per batch / on demand only | a small job per batch |
