# Public search v2: the roman queue pattern with login tiers (plan, draft 1)

Date: 2026-12-16. Status: **draft for the user's review; no work starts before the go.**

This plan replaces the broker + agent design of [public-search-v1.md](public-search-v1.md)
§2, §4.1–§4.5 and §6 (EC2 brokers, WebSocket agent, credits, Cloudflare edge). It keeps
v1 §3 (`server-search`, built in P2), §4.6 (query log fields), §4.7 (retention, D7) and
§9 (threats, where they still apply). It copies the cloud design of the user's
`roman_imagery_pipeline` (`docs/cloud-design.md`, `infra/README.md` §3), which runs in the
same AWS account today.

Decisions that lead here (user, 2026-12-15/16): D1 = AWS edge (S3 + CloudFront, Cloudflare
DNS only); "the work should be exactly the same as roman_imagery_pipeline"; one of
everything first, scale when needed; "roman's approach with a tiered rate limiting model
based on logins".

## 1. Architecture

```mermaid
flowchart LR
  B[browser] --> CF["CloudFront dtic.vampirevampirevampire.com (live)"]
  CF -- "/ (site/), /map/* (live)" --> S3[(S3 pdf-rag-site, private, OAC)]
  CF -- "/pages/* (NEW)" --> S3
  CF -- "/api/* (NEW)" --> API["HTTP API → Lambda pdf-rag-api<br/>tier check, quota, write the job,<br/>wait up to 12 s for the result"]
  API --> DDB[("DynamoDB pdf-rag-jobs<br/>queue + quota counters + heartbeats")]
  subgraph HOME["C240, outbound HTTPS only (firewall rule exists)"]
    W["search-worker (NEW, systemd)<br/>poll 1 s, claim with lease"] -- "127.0.0.1:8085" --> SS["server-search (P2, as a service)"]
    SS -- "read-only key (D12)" --> Q[(Qdrant)]
    SS --> SC["ColPali sidecar :8090, llama-server"]
  end
  W -- "GetItem / Query / UpdateItem" --> DDB
  W -- "PutObject pages/, log/" --> S3
  U[owner / member] -- "Cognito login (auth.dtic, live)" --> CG[Cognito pdf-rag-owner]
```

Nothing connects into the home network. The worker makes only outbound HTTPS calls to
DynamoDB and S3 in us-east-1. The OPNsense rule "C240 to AWS DynamoDB us-east-1, 443
(Roman cloud worker)" (alias of the published `DYNAMODB` prefixes, 2026-12-09) and the
existing S3 egress cover it: **no firewall change** (checked read-only 2026-12-16).

| Part | Roman | pdf-rag |
|---|---|---|
| Static site + public data | S3 `site/`, `data/` + CloudFront | S3 `site/`, `map/`, `pages/` + CloudFront (`site/`, `map/` live) |
| Login | Cognito, invite only, groups `members`, `admins` | Cognito `pdf-rag-owner` (live), groups `owner`, `members` |
| API | HTTP API + one Lambda | the same: one Lambda `pdf-rag-api` |
| Queue | DynamoDB `jobs`, sparse index `dispatch-lease`, claim by conditional update | the same table design |
| Home worker | `rp cloud-worker` on the C240, poll 5 s | `search-worker` on the C240, poll **1 s** (search is interactive) |
| Worker credentials | IAM user, one policy, key only on the C240 (mode 600) | the same |
| GPU | daemon on big-dumb through a tunnel | not in v1 (query embed on the C240 CPU, 0.56 s); option later |

## 2. Job protocol

Kinds: `search`, `page`, `overlay`. The spec of each kind is the body that
`server-search` already accepts (`openapi/search-v1.yaml`), so the browser sends the
same objects it sends to the dev proxy today.

```
POST /api/search        PublicSearchRequest {query, kb?, top_k?, mode?}
                        → 200 SearchResponse (done within the wait) or 202 {job_id}
POST /api/page          {doc_id, page, w}   → 200 {url: "/pages/…"} or 202 {job_id}
POST /api/overlay       {job_id of the caller's search, doc_id, page} → 200 Overlay or 202
GET  /api/jobs/{id}     the caller's job view (status, result)
GET  /api/health        public: worker heartbeat, queue depth, tier limits of the caller
```

Job item: `id, kind, tier, owner (sub or anonymous key hash), status, spec, created,
started, finished, worker, attempts, dispatch, lease_until, result, error, cancel, ttl`.

1. Lambda: validate (contract schemas), resolve the tier (§3), check the quota and the
   queue depth, then one `TransactWriteItems`: the job (`queued`, `dispatch = "1"`,
   `lease_until = created`) + the quota counter increment. A refused quota writes nothing.
2. The worker polls the sparse index `dispatch-lease` every 1 s (jitter ±20 %), at most
   10 ids, random order; claims one with a conditional update (lease 60 s, fencing token
   = the claim time), as roman.
3. The worker calls `server-search` on 127.0.0.1 with `request_id = job id`, removes
   `internal` (query vectors) and writes the result into the job (`done`), and the query
   log record (with the vectors, v1 §4.6) to `s3://…/log/` (private, never served).
4. The Lambda waits for the result: it reads the item every 200 ms for up to 12 s
   (strongly consistent `GetItem`) and returns it inline. After 12 s it returns 202, and
   the browser polls `GET /api/jobs/{id}` every 1 s. So a search costs one poll interval
   on the home side (about 0.5 s on average) and no browser poll in the normal case.
5. `page`: the Lambda first checks `pages/{doc_id}/{page}/{w}.png` in S3 (HEAD). If it
   exists: 200 with its URL (CloudFront serves it; immutable cache). Else a `page` job:
   the worker gets `GET /v1/page` from `server-search`, checks the SHA-256 (the ETag),
   uploads it, marks the job done. Lazy fill, no pre-fill (v1 D9).
6. `overlay`: only for a `search` job of the same caller (the Lambda checks the owner);
   `server-search` then checks that the page is a hit page of that `request_id` (P2,
   change A). This also closes the P5 note of P3 ("bind request_id to its client").
7. Worker outage: a failed poll waits 5 s, doubling to 5 min (jitter). The worker writes a
   heartbeat item every 30 s; `GET /api/health` shows "home search offline" when it is
   older than 90 s, and the Lambda refuses new jobs then (503) instead of queueing them.

DynamoDB item size limit: 400 KB. A search result is about 20 KB; an overlay is 1–2 KB.
Page images go to S3, never into the table.

## 2a. Result depth: `top_k` 5 to 100 (user, 2026-12-16)

The UI gets a depth control: 5, 10, 25, 50, 100 results (default 5). Today the contract
and `server-search` cap `top_k` at 10 (public-search v1 §3.3). The cap was a Qdrant cost
guard, because the visual side scales with `top_k`:

```mermaid
flowchart LR
  K["top_k"] --> T["text side: nText = 4 × top_k chunks<br/>(bge HNSW, cheap)"]
  K --> V["visual side: nPages = 2 × top_k pages<br/>prefetch limit = 10 × nPages per vector<br/>f32 rescore: 2 × limit per segment × 18 segments × 2 vectors"]
  V --> C(["COLD READS (41 KB each, tank HDD mirrors)"])
```

| `top_k` | prefetch limit | f32 rescore reads | about | cold time today (scaled from 295 MB ≈ 7.7 s) |
|---|---|---|---|---|
| 5 | 100 | 7,200 | 295 MB | 7.7 s (measured p50) |
| 10 | 200 | 14,400 | 590 MB | about 15 s (estimate) |
| 100, no cap | 2,000 | 144,000 | 5.9 GB | minutes: not usable |
| 100, prefetch capped at 400 | 400 | 28,800 | 1.2 GB | about 30 s (estimate) |

Design (proposal): **the text side goes deep, the visual side is capped.**

- `top_k` 1–100 in the contract (`PublicSearchRequest`, `SearchRequest`), UI values 5, 10,
  25, 50, 100.
- Text side: nText = 4 × `top_k` (up to 400 chunks), as today.
- Visual side: `nPages = min(2 × top_k, visual_cap)`, `visual_cap` = 20 pages until the
  capacity fix (so a deep search costs about the same cold reads as `top_k` 10 today),
  then raised (for example 200 with a prefetch cap of 400, measured first). New config:
  `ingest.search.visual-max-pages`, `ingest.colpali.prefetch-max`.
- Effect on the hits: the first hits get the visual signal as today; hits beyond the
  visual depth are ranked by the text side and RRF (their `page` falls back to
  `page_start`, L1). The response says so: `visual_depth` (the number of pages that the
  visual side ranked).
- Response size: 100 hits × about 1 KB = about 100–150 KB. It fits a DynamoDB item
  (400 KB) and the Lambda response; the overlay cache holds 100 hit pages per request.
- UI: the result list shows all hits (virtualized); the map numbers the first 10 marks and
  draws the rest as plain marks; page thumbnails load lazily as the list scrolls (each
  thumbnail is a `page` job or an S3 hit, and counts against the page quota).
- Quota: one search counts 1, at any depth (simple, to see the traffic). The queue cap and
  the 2-job home limit protect home. Revisit if deep searches dominate.
- Gate: a LAN measurement of `top_k` 10, 50 and 100 (cold and warm) before the release.

## 3. Tiers and rate limits

```mermaid
flowchart TD
  R["request to /api/*"] --> J{"valid Cognito JWT?<br/>(verified in the Lambda, JWKS)"}
  J -- "group owner" --> T1["tier owner"]
  J -- "group members" --> T2["tier member"]
  J -- "no token" --> T3["tier anonymous<br/>key = hash(viewer IP /64 or /32 + day salt)"]
  T1 --> L{"quota + queue checks"}
  T2 --> L
  T3 --> L
  L -- ok --> Q[write the job]
  L -- "over the tier quota" --> E429["429 + Retry-After + the limit"]
  L -- "queue full or home offline" --> E503["503 busy / offline"]
```

The routes have no HTTP API JWT authorizer (roman has one), because anonymous requests
must pass; the Lambda verifies a token when one is sent (issuer, audience, `token_use`,
expiry, group). An invalid token is a 401, never a fall-back to anonymous.

| Tier | Who | Searches | Pages + overlays | Proposal note |
|---|---|---|---|---|
| owner | Cognito group `owner` (the user) | 2,500 per day | 50,000 per day | 10 × the floor; also the owner pages (A1) |
| member | Cognito group `members` (invited by the owner, roman's admin-create flow) | 500 per day | 20,000 per day | 2 × the floor |
| anonymous (**the floor**) | no login | **250 per day per key** | **10,000 per day per key** | set by the user 2026-12-16 ("we'll see what the traffic is like"); no hourly limit; no global anonymous cap (the queue cap and the stage throttle protect home) |

The floor (anonymous) is the user's decision; the member and owner multiples are a
proposal. A page counts once per request: a page already in S3 still counts (the
counter protects the API), but costs home nothing. 10,000 page fills a day from one key
is up to about 2.75 GB of home upload (275 KB a page); watch the upload in the first
week.

Global guards (all tiers):

- **Queue depth:** at most 20 queued jobs; owner jobs jump the queue (index sort key by
  tier, then time). Over the cap: 503 "busy" with Retry-After.
- **Home concurrency:** the worker runs at most 2 jobs at once (the LAN run measured
  p50 8.8 s per search cold; 2 parallel jobs keep Qdrant reads sane until the capacity
  fix, §6).
- **HTTP API stage throttling:** 10 requests per second, burst 20 (protects the Lambda
  and the bill against a flood that never reaches the quota code).
- **Viewer address:** HTTP API sees CloudFront, not the viewer; an origin request policy
  forwards `CloudFront-Viewer-Address`, and only CloudFront can call the API (a secret
  header that the Lambda checks, rotated with the stack).
- **Counters:** DynamoDB items `quota#<tier>#<key>#<window>` with a TTL; the job write and
  the counter increment are one transaction.

**Traffic view (to see how the traffic is, the user's goal at launch):** a CloudWatch
dashboard in the `pdf-rag-api` stack (free: 3 dashboards): API requests and 4xx/5xx by
route, jobs per tier and kind (embedded metric format from the Lambda), 429 and 503
counts, queue depth, claim-to-done time, worker heartbeat age, CloudFront requests and
bytes. The query log in S3 (`log/`) holds each search; the heat map (P4) is built from it.

Not in v1: CAPTCHA (Turnstile was Cloudflare), WAF (roman has none; add an AWS WAF
rate-based rule, about $5–7 a month, if anonymous abuse appears), API keys for scripts
(v1 D4), MCP (v1 D5).

## 4. Components to build

| Component | Where | Language | New or existing |
|---|---|---|---|
| Stack `pdf-rag-api`: HTTP API, Lambda, table + index, worker IAM user + policy, CloudFront behaviors `/api/*` and `/pages/*`, Cognito group `members` | `infra/` (CDK, worker C) | TypeScript | new |
| Lambda `pdf-rag-api` | `cloud/api/` | Python (as roman; small cold start) — **decision Q2** | new |
| `search-worker` | `cloud/worker/` or a Java module — **decision Q2** | Python (copy roman's worker) or Java (repo rule) | new |
| `server-search` as a service on the C240 | compose overlay `docker-compose.public.yml` (container, read-only mounts of the page images: fixes the root 0600 PNG issue) | Java (built in P2) | new deploy, existing code |
| Web app (the UI update, part of P5) | `web/`: `/api/*` client for 200/202 + job poll, login button (oidc-client-ts), tier and remaining-quota display, the 429/503/offline messages, the depth control (§2a) with a virtualized result list, lazy page thumbnails, the logging notice; from the user's test (2026-12-16): a darker, high-contrast match highlight, and list and grid views of the results (`?view=list|grid`) | TypeScript | change |
| Depth (§2a) | `core` FusionEngine/ColPaliPipeline (visual cap, prefetch cap), `server-search` limits, contract `top_k` 1–100 + `visual_depth` | Java, YAML | change |
| D12: Qdrant read-only key for `server-search` | the C240 stack | config | production change, with the user's go |

Worker credentials: IAM user `pdf-rag-search-worker`, one policy: `GetItem`/`UpdateItem`
on the jobs table, `Query` on its index, `PutItem` on heartbeat items, `PutObject` on
`pages/*` and `log/*` of the site bucket, no other bucket path, no IP condition (the home
address changes). The key lives only on the C240 in `~/.config/pdf-rag-search-worker.env`
(mode 600, the worker's user only). Later option: IAM Roles Anywhere, as roman notes.

## 5. Latency and capacity

| Stage | Today | After the capacity fix (§6) |
|---|---|---|
| browser → CloudFront → API → Lambda (warm) | about 0.05 s; cold start + about 0.3 s | the same |
| job write → worker claim (1 s poll) | about 0.5 s average, 1 s worst | the same |
| `server-search` | p50 8.8 s, p95 13.9 s (LAN run, cold) | about 1 s (0.56 s embed + 0.25–0.4 s visual) |
| result → Lambda wait loop → browser | about 0.1–0.2 s | the same |
| **total** | **about 9.5 s** | **about 1.7 s** |

With 2 parallel jobs and about 9 s per search, home serves about 13 searches per minute
today. That is the reason for the low anonymous limits and the queue cap; raise them
after §6.

## 6. Order of work (go given by the user 2026-12-16; each AWS or host write still
needs the user's go at the time, typed in the window of the session that runs it)

Order (user, 2026-12-16): the NVMe two-tier setup (split query) comes before the public
launch, as already decided for the pooled vectors (pooled-nvme-split-v1).

```mermaid
flowchart LR
  A["5a D12: Qdrant read-only key"] --> F["5f split query on NVMe<br/>(SN770 + ADATA mirror)"]
  F --> B2["5b depth change + server-search service<br/>measure top_k 10/50/100"]
  B2 --> C["5c API stack, worker, tiers, dashboard"]
  C --> D["5d web release (UI update)"]
  UI["UI branch: highlight, list/grid"] --> D
  CC["5c code (no AWS writes)"] -.-> C
```

| Step | Work | Gate |
|---|---|---|
| 5a | D12: Qdrant API key + read-only key on the C240 (Qdrant recreate; after worker A's Qdrant reads end) | `pdf-rag-http` works with the full key; a write with the read-only key is 403 |
| 5f | Split query: code plan (user review) → mdadm RAID 1 of the SN770 (wiped 2026-12-16) + the spare ADATA `2L422LAE14UP`, XFS, read-ahead 64 KiB → `qdrant-pooled` service → load 78 GB from `tank` → code change → checks. Source of truth (a): the pooled vectors also stay in the main collection (fallback to today's query). | exact counts equal; quality against R; cold and warm latency on production |
| 5b | Depth (§2a) in `core` + `server-search` + contract; `server-search` as a service on the C240 with the read-only key | LAN checks of P2; `top_k` 10/50/100 cold and warm on the split |
| 5c | `pdf-rag-api` stack + Lambda + worker, all three tiers, the traffic dashboard (code can start at once; deploy after 5b) | owner and anonymous searches on dtic.…; quota and 429/503 paths; home offline → 503 |
| 5d | web release: the UI update (login, jobs, tier/quota, depth, list/grid, darker highlight, notice) | mocked e2e + a live owner and anonymous test, then the user's test |
| 5e | first week of traffic: dashboard + query log, then adjust the limits | the user decides |

Depth (§2a) with the split: the visual cap becomes the config value
`ingest.search.visual-max-pages` = 200 (prefetch capped at 400), measured in 5b; 20 stays
the fallback value if the split is not live. Estimate for `top_k` 100 on NVMe: about
1–1.6 s for the visual stage (scaled from TF2, not measured).

Before anonymous traffic (5e): roman's account-wide budgets (`roman-sky-breaker` \$80,
`roman-sky-monthly` \$60) count pdf-rag spend; option A is about \$1–5 a month, so the risk
is small, but restrict them to a roman tag when roman tags its resources.

## 7. Cost (estimate, us-east-1; the Cluster Build Ledger has no AWS line)

| Searches per month | 10k | 100k |
|---|---|---|
| HTTP API (\$1.00 per M requests, about 5 calls per search) | \$0.05 | \$0.50 |
| Lambda (\$0.20 per M + \$0.0000167 per GB-s; always-free 1 M + 400k GB-s) | \$0 | \$0 |
| DynamoDB on demand (\$0.625 per M writes, \$0.125 per M reads; 1 s worker poll + about 25 writes per search) | about \$0.3 | about \$1.8 |
| S3 log + page images (lazy fill) | up to \$0.4 | up to \$3.7 |
| CloudFront (1 TB + 10 M requests free) | \$0 | \$0 |
| **Total** | **about \$0.5–1** | **about \$3–6** |

The \$10 pdf-rag budget covers it. A WAF, if needed later, adds about \$5–7.

## 8. Decisions for the user

| # | Decision | Recommendation |
|---|---|---|
| Q1 | Tier limits (§3 table) | **floor set by the user (2026-12-16): 250 searches and 10,000 pages per day**; member 2 ×, owner 10 × (proposal); adjust after the first week of data |
| Q2 | Language: Lambda and worker | **default taken (2026-12-16): Python for both**, copied from roman's `cloud/api` and `cloud-worker` |
| Q3 | Anonymous tier at launch | **decided (user, 2026-12-16): yes**, "I just want to see how the traffic is"; the capacity fix (5f) follows |
| Q4 | Who gets member accounts | **default taken: none at launch**; the user invites per person later (roman's flow) |
| Q5 | Query log retention (v1 D7) and a notice | ~~default taken: 90 days for anonymous records (S3 lifecycle)~~ **changed (user, 2026-12-17): unlimited retention** for all records, old versions included ("the data is more valuable than deleting it gains"); a one-line notice under the search box that searches are logged |

## 9. Superseded in public-search-v1

§2 (architecture), §4.1–§4.5 (broker, agent channel, credits, queue rules, HA), §6 (edge
choice: closed by D1), §12.2–§12.3 (costs of designs A, B, C), decisions D3 (agent channel),
D6 (load balancer), D11 (broker location). v1 stays as the record of the analysis.
