# Cached page images straight from CloudFront (v1, PLAN)

Status: decided 2026-12-17 (the user: P1 yes, P2 not counted, P3 TTL 0, which C's test then
showed is not needed, §2a). Web build in progress; the release needs the user's go. Option B of the page-pacing discussion (api-limits-v2 L5 follow-up).

## 1. Today

Every thumbnail and page image goes through the broker Lambda, also when the PNG already
exists in S3:

```mermaid
flowchart LR
  B[Browser<br/>pageSlots: 6 in flight, 1 start / 500 ms] -->|"GET /api/page/doc/page?w="| GW[API Gateway<br/>page route 4/s, burst 8]
  GW --> L[Lambda]
  L -->|"S3 HEAD: exists"| Q[(daily page quota<br/>+1 unit)]
  L -->|"302 /pages/doc/page/w.png"| B
  L -->|"missing: page job"| W[Home worker<br/>2 slots]
  W -->|PUT PNG| S3[(S3 pages/)]
  B -->|"GET /pages/... (302 target)"| CF[CloudFront /pages/*] --> S3
```

A cached page costs one HTTP API request, one Lambda run (about 0.1 s), one S3 HEAD, one
DynamoDB read and one counter update: about \$3.50 per million views. It also takes one token of
the 4/s route limit, so a 100-thumbnail grid waits for the pacing even when every PNG exists.

## 2. The change

```mermaid
flowchart LR
  B[Browser] -->|"① GET /pages/doc/page/w.png"| CF[CloudFront /pages/*]
  CF --> S3[(S3 pages/)]
  CF -->|"200: done (no Lambda, no limit)"| B
  CF -.->|"403: no copy yet"| B
  B -->|"② slot + pacing: GET /api/page/..."| L[Lambda: page job, quota]
  L -->|"302 /pages/... (③ fetch follows)"| CF
```

| Tap point | Needs | Today | New |
|---|---|---|---|
| ① direct load (web) | the `/pages/<doc>/<page>/<w>.png` path | `pageUrl()` builds `/api/page/...`; `pageFetch()` fetches it | `pageFetch()` tries `/pages/...` first, no slot, no pacing |
| Miss | the answer for a missing object | CloudFront + S3 (OAC, no `s3:ListBucket`) answer **403** XML; CloudFront caches the error for **10 s** by default | the web treats 403 and 404 from `/pages/` as "no copy yet" |
| ② broker path (web) | a slot | `pageSlots` + `RetryImage` retries | unchanged, only on a miss |
| ③ 302 target | an uncached miss | the 403 from ① might answer the 302 target if CloudFront cached it | no change needed (§2a) |
| Quota, metrics | — | each cached view counts one page unit and one Lambda metric | cached views count nothing (decision P2) |

## 2a. The cached 403 (measured)

C's test, 2026-12-17 (3 trials, one edge): a GET of a missing `/pages/` key gave 403; after a put
of the object, the FIRST GET gave 200 in all 3 trials (0.09, 1.10 and 0.11 s after the put). The
`/pages/*` behavior (Managed-CachingOptimized) does not serve a cached 403 once the object
exists, so P3 (`ErrorCachingMinTTL: 0`) is not needed and option B needs no infra change.

The web still recovers if another edge did cache the 403: the broker path (`pageFetch`) gets a
non-image answer after the 302, and RetryImage tries again after 1, 2, 4 and 8 s; each retry asks
the broker, which answers 302 at once for an existing page.

## 3. Effects

| | Today | After |
|---|---|---|
| Cached thumbnail | Lambda path, paced (500 ms/start), 4/s site-wide | CloudFront only, no pacing; the browser's own HTTP/2 limit |
| New thumbnail | Lambda path | one extra 403 first (about 20 ms at the edge), then the Lambda path as today |
| Cost per cached view | about \$3.50 per million | about \$0 (CloudFront free tier: 10 M requests and 1 TB a month; then \$0.0075 per 10,000 requests) |
| Worst case (api-limits-v2) | cached pages \$4 + \$6 a month at the full route rate | cached pages leave the route; the \$236 ceiling drops by about \$10 |
| Daily page quota (10,000 anonymous) | every view | only new pages (and misses) |
| Scraping | `/pages/*` is already public with no limit | unchanged |

## 4. Work

- **Web (B):** `pageFetch()`: try `/pages/...`; on 200 return it; on 403 or 404 take a slot
  and use `/api/page/...` as today. Other errors (network, 5xx) also fall back to the broker path.
  The page view's large image works the same way. Unit tests of the fallback; e2e: a cached
  page loads with no `/api/page` call; a missing page calls `/api/page` once and loads; the
  grid test counts `/api/page` calls only for missing pages. The dist scan and CSP do not
  change (`/pages/` is same-origin, `img-src 'self'`).
- **Infra:** none (§2a).
- **Release:** a web tag (the user's go, aws-production).

## 5. Decisions for the user

| # | Decision | Options | Recommendation |
|---|---|---|---|
| P1 | Build option B | yes / no | **decided: yes** |
| P2 | Cached page views and the daily page quota | not counted / keep counting | **decided: not counted** |
| P3 | Error caching for 403/404 | TTL 0 / a short TTL (1–2 s) | decided TTL 0; **not needed** after C's test (§2a) |
