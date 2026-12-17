# Plan: per-IP rate rules on the dtic web ACL

Status: PLAN, rev 2 (2026-12-17). Rev 2: the S1 deploy failed — the CloudFront Pro plan accepts
only the 300 s evaluation window ("WAF features that are not included in the CloudFront Pricing
Plan"; roman's Pro rate rules all use 300). The limits below keep the rev 1 average rates in 300 s:
search 50, page + overlay 750, all /api/ 1,500; `Retry-After` 310. Nothing is built or deployed. **FREEZE**: the site is public
(the user: "don't load it down or do anything that mucks with the routes"). This plan is written and
committed only. Each deploy needs the user's word in worker C's window.

The user: "yes, per-IP WAF would be good, I don't want to cap everyone's searches or 429". Source:
finding 1 of the read-only security review (session pdf-rag-ingest-15). The API Gateway route
throttles are site-wide, so one client can use the whole search budget (0.4/s, burst 3), and every
other caller then gets 429.

## 1. Where the rules attach

```mermaid
graph LR
  V[viewer] --> CF["CloudFront dtic (Pro)"]
  CF --> ACL{"WAF ACL pdf-rag-site"}
  ACL -->|"10-12: geo rules (live)"| G[403 region]
  ACL -->|"20: per IP, POST /api/search<br/>10 per 60 s"| R1[429 rate_limited]
  ACL -->|"21: per IP, /api/page/ + /api/overlay/<br/>150 per 60 s"| R2[429 rate_limited]
  ACL -->|"22: per IP, all /api/<br/>300 per 60 s"| R3[429 rate_limited]
  ACL -->|allowed| GW["API Gateway route throttles<br/>(site-wide, v2)"]
  GW --> L[Lambda]
  ACL -->|"/, /map/*, /pages/*: no rate rule"| S3[(S3 via CloudFront cache)]
```

| Layer | Key | What it limits | Today | New |
|---|---|---|---|---|
| WAF rate rules (this plan) | one IP address | the short-time share of one client | none | rules 20–22 |
| API Gateway route throttles | the whole site | the Lambda and worker load (the cost guard) | v2 (search 0.4/s burst 3, page 4/s burst 8, …) | no change |
| API daily quota | the anonymous key (IPv4 address or IPv6 /64) or the account | the searches and pages of one day (anonymous 250 / 10,000) | live | no change |

## 2. WAF facts used here

Source: AWS re:Post "waf-rate-based-custom-key-not-blocking" and the WAFv2 `RateBasedStatement`
reference (read 2026-12-17).

- Limit: 10 to 2,000,000,000 requests in the evaluation window, per aggregation instance (here: per
  IP address). With a scope-down statement, only the matching requests count.
- Evaluation window: 60, 120, 300 or 600 s.
- WAF re-evaluates the rates about every 10 s; a rule change takes about 30 s to act. Limits are
  approximate: a client can pass about 10 s of requests above the limit before the block starts.
- One rate-based rule blocks at most 10,000 IP addresses at the same time.
- Aggregate key `IP`: the client address that CloudFront sees. No `FORWARDED_IP`: dtic has no proxy in
  front of CloudFront, and a client can forge `X-Forwarded-For`.
- The Pro plan includes "IP-based rate limiting" and 25 WAF rules. With these 3, the ACL has 6.

## 3. The rules

| Priority | Name | Scope-down (URI path, no text transformation) | Limit / window | Per second | Site-wide route rate | Share of the site rate for one IP |
|---|---|---|---|---|---|---|
| 20 | `pdf-rag-rate-search` | method `POST` AND path starts with `/api/search` | **50 / 300 s** (rev 1: 10 / 60 s) | 0.167 | 0.4/s, burst 3 | 42 % |
| 21 | `pdf-rag-rate-page` | path starts with `/api/page/` OR `/api/overlay/` | **750 / 300 s** (rev 1: 150 / 60 s) | 2.5 | page 4/s + overlay 0.5/s | 56 % |
| 22 | `pdf-rag-rate-api` | path starts with `/api/` | **1,500 / 300 s** (rev 1: 300 / 60 s) | 5 | sum of the 5 routes 10.9/s | 46 % |

Why these numbers:

- **Search.** A person who refines a query fast sends about 1 search in 6 s (10 a minute). The rule
  lets that through and stops one client from taking the whole 0.4/s: after 10 searches in a minute, a
  second client still has 58 % of the site rate. A lower limit (for example 10 / 120 s) would protect
  the budget more but would 429 a fast human, and the user does not want that.
- **Page and overlay.** One browser tab with the v2 pacing (6 in flight, 1 start every 500 ms) starts
  at most 2 page requests a second = 120 a minute. Retries after 503 `busy` are also requests. 150 /
  60 s leaves 25 % margin over one tab at full pace. With option B (`/pages/` direct, B's web
  release), a cached thumbnail does not call `/api/page/` at all; only a page that is not in S3 does.
  So a normal grid stays far below 150.
- **All of /api/.** A catch-all for the routes without their own rule: `GET /api/jobs/{id}` (an open
  search or overlay polls about once a second) and `GET /api/health`. 300 / 60 s = 5/s per IP, far
  above one tab (about 1–3/s) and far below a flood.
- **Not covered: `/`, `/map/*`, `/pages/*`** (B's point 1). These are static objects from the
  CloudFront cache: no Lambda, no worker, and the Pro plan has no transfer overage. One 100-thumbnail
  grid sends about 100 `GET /pages/…` in a few seconds, and the map loads many tiles; a rate rule
  there would 429 normal use. The Pro plan's DDoS protection and the plan's request allowance (10 M a
  month; WAF-blocked requests do not count) cover a flood of these paths.

Counting: one request can count in more than one rule (a search counts in 20 and in 22). The rules
count every request that matches the scope-down, the blocked ones too.

## 4. The block answer (B's points 2 and 3)

Every covered path gets the same answer:

- Status **429**.
- Body (custom response body `pdf-rag-rate-limited`, content type `APPLICATION_JSON`):
  `{"error":{"code":"rate_limited","message":"Too many requests from your address. Wait and try again."}}`
- Headers: `Retry-After: 70` and the 6 security headers of the geo block (CSP
  `default-src 'none'; frame-ancestors 'none'`). 7 headers; the WAF limit is 10 per custom response.

**Retry-After is fixed (70 s), not the real time left.** WAF custom headers are static. 70 s = the
window (60 s) + the re-evaluation interval (about 10 s).

**How long a block lasts.** WAF blocks the IP while its count of matching requests over the last
60 s is at or above the limit. The blocked requests count too. So:

| Client behaviour after the first 429 | Block ends |
|---|---|
| stops | at most about 60 s + 10 s = **70 s** after its last request (the requests leave the window) |
| retries every second | never: each retry keeps the count above the limit |

**For B (web):** the code `rate_limited` is new and different from the other two 429s: the gateway
throttle (`{"message":"Too Many Requests"}`, no code, retry after 1–2 s) and the daily quota
(`quota_exceeded`, with `reset_at`). On `rate_limited` the web must **stop all `/api/` requests of
that tab** for `Retry-After` seconds (not only the one that failed; the catch-all rule 22 counts the
polls too), show a short text ("You sent many requests in a short time. Wait about a minute."), and
not retry earlier.

## 5. Phases

```mermaid
stateDiagram-v2
  [*] --> P1: code + tests (rules in Count mode), commit, PR
  P1 --> D1: Site change set, user's word (FREEZE)
  D1 --> C: Count phase, about 48 h of public traffic
  C --> R: read CountedRequests per rule + how many IPs went over (count only)
  R --> P2: code: action Block (or new limits), commit, PR
  P2 --> D2: Site change set, user's word
  D2 --> T: self-test, user's word
  C --> X: a limit would hit normal users: change the limit, back to P1
```

- **Count first.** The rules add a label and a metric, and nothing is blocked. After about 48 h, read
  (read only): the CloudWatch `CountedRequests` per rule, and
  `get-rate-based-statement-managed-keys` per rule, **as a count of addresses only** (an IP address
  is personal data: do not print or store it).
- **Then Block**, with the same limits or with new ones from the Count data.
- **Self-test after Block** (the user's word; 11 searches in 1 minute from the Mac, inside the
  daily quota): the 11th to about the 13th search gets 429 `rate_limited` (WAF re-evaluates about
  every 10 s), and a search 70 s later passes.

## 6. Build (code)

- `infra/lib/config.ts`: `RATE_LIMITS` (the 3 rules: name, priority, scope, limit, window) and
  `RATE_ACTION` (`'count'` in P1, `'block'` in P2).
- `infra/lib/site-stack.ts`: the 3 rules in ACL `pdf-rag-site`, the custom body
  `pdf-rag-rate-limited`, metrics on (metric name = rule name).
- `infra/test/stacks.test.ts`: priorities after the geo rules; limits, windows, `AggregateKeyType`
  `IP`, the scope-down statements; in P1 the action is `Count`; the block answer (429, body key, JSON
  body with `rate_limited`, `Retry-After` 70, at most 10 headers, each value at most 255 characters);
  no rule covers `/pages/`, `/map/` or `/`.
- WCU: `aws wafv2 check-capacity` on the synthesized rules before the deploy (today 8 WCU; the limit
  is 5,000).
- Stack 0: no change. `WafAclPdfRag` already allows `UpdateWebACL` on `pdf-rag-*` ACLs.
- The template diff summary goes with the commit (expected: 1 modify, the `AWS::WAFv2::WebACL`; no
  replacement; the distribution does not change).

## 7. Rollback

- Fast: the action back to `Count` (one Site deploy). The ACL stays (the Pro plan requires it).
- Full: remove the 3 rules (one Site deploy).

## 8. Limits of this plan

- **IPv6.** WAF aggregates per full IP address. A client with an IPv6 /64 can use many addresses and
  so many counters. The API's daily quota keys anonymous callers per /64, so the daily cap still
  holds. WAF custom aggregation keys have no prefix key (to be checked at build time).
- **Shared addresses** (an office, a carrier NAT): many people behind one IPv4 address share one
  counter. The Count phase shows if this happens; the limits can rise.
- **Distributed clients.** Per-IP rules do not stop many addresses at once. The route throttles
  (site-wide) and the alarms A1–A3 stay the guard for that.

## 9. Decisions for the user

| Id | Question | Recommendation |
|---|---|---|
| R1 | The limits of §3 (search 10/60 s, page+overlay 150/60 s, all /api/ 300/60 s)? | yes, Count first |
| R2 | Count phase length before Block | about 48 h of public traffic |
| R3 | Rule 22 (all /api/) now, or later? | now, in Count; it protects jobs/health from a flood |
