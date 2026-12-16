# Public search v1: broker, search-only home service, edge

> **2026-12-16:** §2, §4.1–§4.5, §6 and §12.2–§12.3 are superseded by
> [public-search-v2.md](public-search-v2.md) (the roman queue pattern with login tiers,
> draft for review). §3, §4.6, §4.7 and §9 still apply.

Status: **plan for review, 2026-11-01; revised 2026-12-04 (home data
goes only to the user's AWS brokers). Nothing built, bought or changed.**
Scope: public search over `dtic_archive`, served from home hardware,
through a broker that the user writes. Planning only.

Number labels used in this document:

- **[M]** measured (date and conditions given),
- **[X]** external, with a source in section 14,
- **[E]** estimated (the arithmetic is shown).

## 0. Summary

1. **Capacity is the first blocker, not the network.** On vector-store
   today, a search for a new query takes **12–18 s** [M, 2026-11-01, one
   client]. The ColPali sidecar runs **on CPU** (no GPU in the host), and
   one query embedding takes **1.1–1.5 s** [M]. The rest (about 11–16 s)
   is Qdrant on cold data. A repeated query takes 1.2 s [M]. A public
   service cannot go live on these numbers. Phase 0 fixes capacity first.
2. **The current `pdf-rag-http` must never be exposed.** A new
   search-only Quarkus application (`server-search`) serves home search.
   It contains no ingest, delete, upload, directory or URL-fetch route,
   it uses a read-only Qdrant key, and it strips host paths from results.
   Today a hit's `source` field is
   `/host/tank/documents/archive-org-dtic/...` [M]: that leaks the host
   layout.
3. **The broker: Quarkus, two instances in two AWS availability zones.**
   A home agent dials out to each broker over WebSocket with mutual TLS
   and grants explicit credits from one global semaphore. No inbound
   port at home. **The home side sends results and page images only to
   the user's brokers.** The brokers alone serve the public (decision
   D8, closed 2026-12-04).
4. **Edge recommendation: mixed.** Cloudflare in front (DNS, TLS, WAF,
   rate limit, Turnstile, Pages for the UI, R2 + cache for page images);
   the user's broker in AWS behind it. Reason: the domain is already on
   Cloudflare, the free edge tools cover most needs, and the broker
   stays the user's own Java service as decided.
5. **Conflict to resolve first (decision D1).** The network project
   decided on 2026-10-23 that public ingress uses a **Cloudflare Tunnel
   to a LAB service** (network doc 16), and it replaced the earlier
   WireGuard-to-AWS path. The goals in this plan put a **user-written
   broker in AWS** in the path. The two designs differ. Section 6.4
   shows how the mixed design reuses doc 16's EDGE VLAN and its rules.

## 1. Facts verified for this plan

| Fact | Value | Label |
|---|---|---|
| Sidecar location | vector-store `localhost:8090`, `device: cpu`, `TomoroAI/tomoro-colqwen3-embed-4b` @ bf790bd, bf16, `max_batch_size` 12 | [M] `/info`, 2026-11-01 |
| GPU in vector-store | none (`nvidia-smi` fails; only the Matrox BMC VGA in `lspci`) | [M] 2026-11-01 |
| big-dumb replicas (10.40.0.45 :8100, :8110, :8090) | no answer from vector-store | [M] 2026-11-01; cause not checked (host off, or firewall) |
| `.env` on vector-store | `COMPOSE_FILE=docker-compose.yml`, `COLPALI_DEVICE=cpu`, `QDRANT_VERSION=v1.19.2` | [M] |
| Query embedding, ColPali, CPU | 1.07, 1.07, 1.09, 1.37, 1.54 s; 13–19 rows × 320 | [M] 5 serial calls, idle host, load average 0.00 before |
| Query embedding, text (bge-small, llama-server) | 0.020–0.025 s | [M] 2 calls |
| Full `search_documents`, `dtic_archive`, `top_k` 5, fusion | 15.9, 17.7, 16.2, 12.2 s for 4 new queries; 1.21 s for a repeat | [M] MCP over HTTP on the host, serial, after 13 days idle |
| Qdrant part of a cold search | about 11–16 s (total minus 1.1–1.5 s embed) | [E] from the two rows above; the text and visual split is not measured |
| Pooled-only Qdrant query, 8 clients | 32.4 q/s (oversampling 2.0); 50–54 q/s (1.0) | [M] 2026-10-15, warm, the 50 benchmark queries |
| Host RAM | 282 GB total, 154 GB buff/cache, 154 GB available | [M] `free -g`, 2026-11-01 |
| Page images | `tank/page-images` 329 GB for 934,834 pages, about 352 KB per page | [M] dataset size; per-page value [E] = 329 GB ÷ 934,834 |
| Network | vector-store 10.40.0.167 (LAB); WORK → LAB only TCP 8000, 3000, 6333 | memory `network_vlan_topology` |

The cold-query number is the one that matters. The warm 32.4 q/s is
for the 50 benchmark queries, repeated. Public traffic is mostly new
queries. Measure the cold path under concurrency in phase 0 before any
queue size is fixed.

## 2. Architecture

```
                      PUBLIC
  browser ──► Cloudflare edge: DNS, TLS, WAF, rate limit, Turnstile
  API/MCP        │            │
  client         │            └──► Pages: static web UI
                 │            └──► img.<domain>: R2 bucket + edge cache (page images)
                 ▼                                 ▲ PUT by the brokers only
          ┌──────────────── AWS, one region, two AZs ┼────────────────┐
          │  load balancer (Cloudflare LB, or ALB)     │               │
          │      ▼                       ▼             │               │
          │  broker-a (AZ a)         broker-b (AZ b) ──┘ Quarkus, EC2  │
          │  queue, credits,         same                              │
          │  caches, query log ──► S3 (log, embeddings)                │
          │      ▲ wss + mTLS           ▲ wss + mTLS (agent port)      │
          └──────┼──────────────────────┼─────────────────────────────┘
                 │  outbound only from home (TCP 443)
  HOME ──────────┼──────────────────────┼──────────────────────────────
          EDGE VLAN 70: edge1 host, runs search-agent (one process,
                        one connection per broker, one global semaphore)
                 │  OPNsense: EDGE_HOST → 10.40.0.167:SEARCH_PORT only
                 ▼
          LAB: vector-store 10.40.0.167
                server-search (new, read-only) ──► Qdrant (read-only key)
                                               ──► ColPali sidecar :8090
                                               ──► llama-server :8081
                pdf-rag-http (unchanged, never reachable from EDGE)
```

Direction of every connection: the public connects to Cloudflare;
Cloudflare connects to the brokers; the home agent connects to the
brokers. Nothing connects to the home network from outside.

Direction of data from home: the agent sends results and page images
only to the user's two brokers in AWS. The home side has no connection
to Cloudflare, R2 or any public client. The brokers publish images to
R2 and send results to the public through Cloudflare.

## 3. The search-only home service (`server-search`)

### 3.1 Build

A new Maven module, `server-search`: `core` + `quarkus-rest-jackson`.
No `quarkus-mcp-server-*` dependency, so the `@Tool` methods in
`IngestTools` stay inert annotations. The REST classes in `server-http`
are not in the module, so `/ingest/*` and `/kb/*` do not exist in it.

Excluded or disabled in this build:

| Item | How |
|---|---|
| Ingest queue workers | `ingest.queue.worker_threads=0` (supported: `IngestWorker` logs and does not drain) |
| Queue persistence | an empty, private path, so `IngestQueue` loads no jobs |
| `FileFetcher`, `DirectoryIngestService`, `UploadIngestService`, `UploadedDocumentStore`, Open WebUI backend | `quarkus.arc.exclude-types` (verify that no search bean injects them; a CDI failure at start shows it) |
| Swagger UI, OpenAPI | `quarkus.swagger-ui.always-include=false`; no smallrye-openapi dependency |
| CORS | off; the agent is the only caller |
| Bind | the LAB address only, a new port (`SEARCH_PORT`, proposal 8085), not 0.0.0.0 |

### 3.2 API

| Route | Body / params | Returns |
|---|---|---|
| `POST /v1/search` | `{request_id, query, kb?, top_k?, mode?, embedding?}` | `{request_id, generation, models, embedding, hits[], timings}` |
| `GET /v1/page/{doc_id}/{page}?w=1024` | — | PNG bytes (WebP later: Java has no built-in WebP writer), `ETag` = SHA-256 of the bytes |
| `GET /healthz` | — | `{ready, models, generation}` |

Every other path returns 404 with no body.

`hits[]` is an allowlist of fields, built by a new mapper, never the
internal `SearchHit` serialized as is:

- `doc_id`, `accession` (from the filename, for example `ADA459530`),
  `title` if the payload has one, `page_start`, `page_end`,
  `text` (the chunk, at most 700 characters today), `score`,
  `confidence`, `page_image` (`{doc_id, page}`). Changed 2026-12-15 (corpus map P2): no
  `sha256` in the hit (a cold hash of 5 files per search, and it differs from the resized
  bytes); the page route `ETag` carries the hash that the broker checks.
- Never `source`, `filename` paths, `metadata`, or any payload key not
  on the list.

`embedding` in the response: the ColPali query multivector (f16,
base64, rows × 320) and the bge vector (384, f16). The broker logs them
(section 4.6). This needs a core change: today `ColPaliPipeline` and
`ChunkPipeline` embed inside the search path and do not return the
vectors. Add an internal result type that carries them; the MCP tool
output does not change.

`embedding` in the request (optional, phase 4): a cached embedding from
the broker. The service then skips the 1.1–1.5 s CPU embed. The service
validates it: model id and revision equal its own, 320 dims, rows within
the cap, all values finite. The broker is the only caller, through the
agent; the risk is in section 9 (T6).

### 3.3 Limits

| Limit | Proposal | Reason |
|---|---|---|
| KB allowlist | `search.public.kbs=dtic_archive` | other KBs stay private |
| `top_k` | 1–10, default 5 | each `top_k` step scales the prefetch `limit` (`top_k` 10 → `limit` 200; query-path.md §2) |
| Query length | 1–300 characters after NFKC and whitespace collapse | ColPali rows grow with tokens; a 50-word question gives 70–80 rows |
| ColPali rows | at most 64; else 400 with a clear message | MaxSim cost is linear in rows |
| `mode` | `auto` or `text_only` | `colpali_only` and `fusion_strategy` stay operator-only |
| `filter` | not accepted | an arbitrary payload filter can enumerate payload values |
| Concurrency | a server-side semaphore equal to the agent's slot count | the second guard if the agent misbehaves |
| Deadline | the request carries an absolute deadline; the service refuses work that starts after it | no work for a client that has left |
| Body size | 64 KB (128 KB with an embedding) | |

### 3.4 Qdrant access

Qdrant supports a read-only API key (`service.read_only_api_key`) and
JWT RBAC with per-collection read access [X, Qdrant security docs].
Plan: turn on the API key for Qdrant, give `pdf-rag-http` the full key
and `server-search` a JWT with read access to `dtic_archive` and
`dtic_archive_pages` only. This is a production change on vector-store
(container recreate, new env vars for the ingest service), so it is a
separate step with the user's go. Check first that the search path does
no write: `QdrantBackend.search` calls no `ensure*` method (read
2026-11-01); confirm with a test against a read-only key.

## 4. Broker design

### 4.1 Process

One Quarkus application, `broker`, the same code on each instance.
Public side: REST (`POST /api/search`, `GET /api/health`) and, in a
later phase, a Streamable HTTP MCP endpoint with one tool. Agent side:
a WebSocket server (`quarkus-websockets-next`) on a separate port with
mutual TLS.

### 4.2 Agent channel

WebSocket over TLS 1.3 with client certificates (recommendation). gRPC
bidirectional streams also work; WebSocket passes more proxies and is
simpler to debug. Either way the frame set is fixed:

| Frame | Direction | Content |
|---|---|---|
| `HELLO` | agent → broker | agent id, version, model ids + revisions, index generation, max slots |
| `CREDIT` | agent → broker | `+k` slots granted to this broker |
| `SEARCH` | broker → agent | request id, absolute deadline, query, kb, top_k, mode, embedding? |
| `RESULT` | agent → broker | request id, status, body |
| `PAGE` | broker → agent | request id, doc id, page, width |
| `PAGE_DATA` | agent → broker | request id, SHA-256, byte count, WebP bytes (binary frame, cap 1 MB) |
| `CANCEL` | broker → agent | request id |
| `PING` / `PONG` | both | every 15 s; 3 missed = close |

The agent closes the connection on any other frame type, on a frame
over the size cap, or on a schema error. The broker URLs and the CA are
in the agent's configuration; no frame can change them.

### 4.3 Credits with two brokers

The earlier idea was: the agent advertises its free slots to both
brokers. That overcommits: with 2 free slots, each broker can send 2,
so 4 arrive. Revised rule:

1. The agent holds one semaphore of N slots (N from the phase 0
   measurement; 2 today).
2. A credit is a token. The agent sends a `CREDIT +1` to one broker per
   free slot. The total of credits held by brokers plus requests in
   progress is never above N.
3. The agent picks the broker for each new credit by queue depth, which
   each broker reports in `PONG`. Equal depth: round robin.
4. A broker spends one credit per `SEARCH`. A `RESULT` frees the slot;
   the agent then grants a new credit.
5. A broker that disconnects loses its credits. The agent returns them
   to the pool after a short lease (5 s), so a lost link cannot leak
   slots.
6. Page requests use a separate, small pool (proposal 2 slots), so
   image fills never take a search slot.

### 4.4 Queue rules

| Rule | Proposal |
|---|---|
| Deadline | per request; 20 s while capacity is low, 8 s after phase 0 fixes; the queue drops expired entries before dispatch |
| Bound | queue length ≤ throughput × queue deadline [E]; for example 1 q/s × 10 s = 10 entries; full → `429` + `Retry-After` |
| Fairness | one sub-queue per client key; round robin across keys; one key holds at most 2 entries |
| Coalescing | identical normalized requests share one dispatch (single flight); all waiters get the result; each still gets its own log record |
| Result cache | key = normalized query + kb + top_k + mode + index generation; TTL 24 h; flushed when the agent reports a new generation |
| Embedding cache | key = normalized query + model id + revision; long TTL (immutable for a model revision); feeds the log and, in phase 4, the request |

Normalization: Unicode NFKC, trim, collapse whitespace. **No lower
casing**: the ColPali tokenizer is case-sensitive, so lower case would
change the embedding and the cache would return a result for a
different query.

Today's capacity gives a queue bound of about 1 entry (0.06–0.08 new
queries per second per client [E] = 1 ÷ 12–18 s). That is why phase 0
comes first.

### 4.5 High availability

- Two EC2 instances in two availability zones, one per AZ.
- Each broker has its own agent endpoint (`agent-a.<domain>`,
  `agent-b.<domain>`), because the agent must hold one connection to
  each. The agent endpoint is not behind the public load balancer.
- Caches are local to each broker (Caffeine) in v1. The hit rate is
  lower than with a shared cache; a shared cache (ElastiCache or
  DynamoDB) is an option after real traffic shows the value.
- One broker down: the load balancer moves public traffic to the other;
  the agent gives all credits to the live broker.
- The home side is not HA. Agent or home down: the brokers answer
  `503` with a status message; cached results still answer.

### 4.6 Query log

Purpose: replay every query against each new cluster map (Strategy E in
"Vector-space map and Xeon Phi search strategies"). Cluster ids change
at each `/v1/reload`, so the log stores the inputs, not cluster ids.

One record per public request, cache hits and coalesced requests
included:

| Field | Content |
|---|---|
| `request_id` | UUIDv7 from the broker (time-ordered); also sent home, logged by `server-search`, and later recorded by the prefetch service |
| `ts_received`, `ts_done` | UTC |
| `broker_id`, `az`, `agent_id` | |
| `interface` | `ui`, `rest`, `mcp` |
| `client_key` | HMAC-SHA256 of the API key id, or of the IP /24 (IPv6 /48), with a monthly key |
| `country` | from the edge header |
| `query_raw`, `query_norm` | text |
| `kb`, `top_k`, `mode` | |
| `cache` | `result_hit`, `embed_hit`, `coalesced_with` (leader request id) |
| `models` | ColPali id + revision, text model id |
| `embedding_ref` | SHA-256 of the f16 multivector; the vectors live once per hash in a separate object |
| `text_embedding_ref` | same, for the bge vector |
| `generation` | index generation reported by the agent |
| `status` | `ok`, `429`, `deadline`, `error`, `unavailable` |
| `timings_ms` | queue wait, home total, embed, text, visual |
| `hits` | `doc_id`, page, score for each hit |

Size [E]: about 1 KB of fields; a 20-row embedding is 20 × 320 × 2 B =
12.8 KB, an 80-row one 51 KB; bge 0.8 KB. With embeddings stored once
per hash, 1 M requests a month is under 15 GB a month.

Write path: each broker writes JSON lines to a local file and uploads it
to S3 every 60 s (or Firehose; see costs). An instance loss loses at most
60 s of log. Format conversion to Parquet is an offline job.

Replay job (offline, home or AWS): read records, load each embedding,
probe the map of generation g, count probes per cluster, keep cache hits
with a flag so the heatmap can weight demand or work.

### 4.7 Retention and notice (proposals; decision D7)

| Data | Retention |
|---|---|
| `client_key` and its HMAC key | 30 days; delete the monthly key after that, so old records cannot be linked to a client |
| `query_raw`, embeddings, hits | no limit (they are the research data set) |
| Raw IP address | never stored by the broker |

The UI and the API docs state that queries are logged and kept for
research. Query embeddings are as sensitive as the text: published
work shows text recovery from embeddings, so treat them as the text.

### 4.8 Page images

- URL: `https://img.<domain>/<sha256>.webp`. Content-addressed and
  immutable: `Cache-Control: public, max-age=31536000, immutable`.
- Fill: lazy. On the first request for an image that is not in the
  bucket, the broker sends the agent a `PAGE` frame. The agent gets the
  image from `server-search` and returns it to that broker in a
  `PAGE_DATA` frame. The broker checks the bytes (size cap, WebP
  header, SHA-256 equal to the frame value) and then PUTs the object
  to R2. Later requests come from the edge cache or R2; the home side
  sees each page at most once.
- The home side sends image bytes only to the brokers. The EDGE egress
  rule stays one destination set: the broker addresses, port 443.
- Cost of this route: each first fill crosses AWS egress once (broker →
  R2). The first 100 GB a month are free; section 12.2 has the totals.
  The serve path (R2 → edge → public) has no egress fee.
- The R2 write token lives in AWS Systems Manager Parameter Store
  (SecureString), read by the broker's instance role. The token can
  write only the image bucket.
- The home side converts PNG to WebP at width 1024 for the web [E: a
  large reduction from 352 KB; not measured]. The full PNG stays
  internal.
- No bulk pre-fill (user, 2026-12-04). The full corpus does not go to
  R2. R2 holds only the pages that search results show. 257 GB is only
  the upper bound if every page is shown at least once.
- Optional storage cap (decision D9): an R2 lifecycle rule deletes
  objects N days after upload (proposal 90). The broker keeps the upload
  time of each hash. For an object older than N − 1 days, the broker
  puts `/img/<doc_id>/<page>` in the response, not the hash URL, and
  fills the page again on request.
- The search response contains the `sha256` only after the first image
  fill. Before that, it contains `/img/<doc_id>/<page>`, which the
  broker resolves. The home service computes the hash when it serves the
  page.

## 5. Capacity

| Path | Today | Label |
|---|---|---|
| New query, end to end | 12–18 s, 1 client | [M] |
| Repeated query | 1.2 s | [M] |
| ColPali embed on CPU | 1.1–1.5 s; concurrency gain unknown (torch uses all cores per call) | [M] / unknown |
| Qdrant pooled-only, warm | 32.4 q/s at 8 clients | [M] 2026-10-15 |
| Broker result cache hit | milliseconds, no home work | [E] |

Options for phase 0 (each is its own decision; none is in this plan's
build):

1. **A GPU for the sidecar.** The A4500 is not in vector-store. Where it
   is now is not known (decision D2). The big-dumb replicas do not
   answer.
2. **Warm the page cache** for the f32 pooled files (78 GB) and the
   text collection, and keep them warm. Host has 154 GB available [M].
   Cheap; test it first.
3. **The L2ARC.** `tank` has had a 3.7 TB L2ARC (three NVMe on the
   PROM21 card) since 2026-10-19 (memory `c240_l2arc_nvme_2026-10-19`;
   not checked today). The cold searches still took 12–18 s. Why is
   not known: the L2ARC may not hold these blocks yet, or the time may
   go elsewhere. Profile one cold search (per-stage timings, tank and
   L2ARC reads) before any purchase.
4. **The prefetch service** (prefetch-service-contract.md), later.

Phase 0 gate (proposal): at 2 concurrent clients with 50 new queries,
p50 ≤ 3 s and p95 ≤ 8 s, measured end to end through `server-search`.

## 6. Edge choice

### 6.1 Options

| | A. All AWS | B. All Cloudflare | C. Mixed (recommended) |
|---|---|---|---|
| Public entry | CloudFront + AWS WAF + ALB | Cloudflare edge | Cloudflare edge |
| Broker | Quarkus on EC2 (user's code) | Workers + Durable Objects (JS/TS or Wasm) | Quarkus on EC2 (user's code) |
| Home link | agent → broker, wss + mTLS | agent → Durable Object WebSocket, or a Cloudflare Tunnel | agent → broker, wss + mTLS |
| Bot control | AWS WAF Bot Control, CAPTCHA (paid) | Turnstile (free) | Turnstile |
| UI hosting | S3 + CloudFront | Pages | Pages |
| Page images | S3 + CloudFront | R2 + cache | R2 + cache (alternative: S3 + CloudFront, 6.2) |
| Query log | S3 | R2 / Analytics Engine | S3 |
| Fits stack choice (Java/Quarkus) | yes | **no** | yes |
| Fits "a service I write in AWS" | yes | no | yes |
| Fits network decision 2026-10-23 | partly (no tunnel) | yes | partly (edge yes, tunnel replaced by the agent) |
| Home sends data only to the user's own AWS service (D8) | yes | **no** (home connects to Cloudflare) | yes |
| Who sees plaintext | AWS | Cloudflare | Cloudflare and AWS |

### 6.2 Recommendation: C, mixed

- The domain is on Cloudflare already; WAF managed rules, one rate rule,
  Turnstile and Pages cost nothing at this scale (section 12).
- The broker is the user's Java service, as decided, and it is the part
  that holds the research value (queue, credits, log).
- R2 has no egress fee, so the serve path costs storage only. The
  fill path (broker → R2) costs AWS egress once per page (section 12).
- The home side sends data only to the user's brokers (D8).

Image alternative (kept, not chosen, 2026-12-04): S3 + CloudFront in
place of R2. The fill is free (EC2 → S3 in the same region), but
serving costs about $33 a month at 1M searches pay-as-you-go, or $15
on the flat-rate Pro plan [E, about 1.4 TB served]. If chosen, set
`img.<domain>` to DNS-only in Cloudflare: a proxied non-R2 image origin
is the case that Cloudflare's terms allow it to limit (12.1).
- Plaintext in two third parties is acceptable under the stated rule
  (public services only).

Costs of C that A avoids: two vendors, two consoles, and the origin lock
between them (6.3).

### 6.3 Lock the broker origin to Cloudflare

The public side of each broker accepts traffic only from Cloudflare:
security group with the Cloudflare IP ranges (refresh with a scheduled
job), plus Authenticated Origin Pulls (Cloudflare presents a client
certificate; the broker verifies it). Without this, an attacker who
finds the EC2 address bypasses the WAF and Turnstile.

### 6.4 Relation to network doc 16

Doc 16 designs VLAN 70 EDGE, one connector host `edge1`, and one
firewall rule to one LAB port. The mixed design keeps all of that and
changes two items:

| Doc 16 item | This plan |
|---|---|
| `cloudflared` on `edge1` | `search-agent` on `edge1` |
| rule 3: `EDGE_HOST → CLOUDFLARE_V4` 7844, 443 | `EDGE_HOST → BROKER_ADDRS` 443 (Elastic IPs of the two agent endpoints) |
| `SERVICE_HOST` 10.40.0.76 (huge-dumb) | 10.40.0.167 (vector-store), port `SEARCH_PORT` |
| Cloudflare Access login for humans | public, anonymous with Turnstile (or keys); Access only for the admin preview in phase 3 |
| query service checks `Cf-Access-Jwt-Assertion` | `server-search` trusts only the agent; the agent trusts only brokers with valid certificates |

Doc 16 also states the Cloudflare free-plan limits (100 s to first
byte, one rate rule). The broker deadline (≤ 20 s) is inside them.

## 7. Auth model

| Option | How | For | Against |
|---|---|---|---|
| 1. Anonymous + rate limits | Turnstile token → broker issues a signed session (30 min); limits per session and per IP /24 | no signup, more real traffic for the heatmap | API and MCP clients cannot pass Turnstile |
| 2. API keys only | the user issues keys by hand; quota per key | clear accounting; easy revoke | few users; less traffic |
| 3. Both (recommended) | UI anonymous with Turnstile; REST API and MCP need a key | each interface gets the control that fits | two code paths |

Rate limits (proposal, before phase 0 numbers): per session 10
searches a minute; per key 60 a minute and a daily quota; edge rate
rule 60 requests a minute per IP (doc 16). Final values follow from the
phase 0 capacity.

## 8. Interface

| Option | Notes |
|---|---|
| REST + web UI | static UI on Pages calls `POST /api/search`; results with page thumbnails from `img.<domain>` |
| Public MCP | Streamable HTTP on the broker, one tool `search` (+ `get_page` returning an image URL, not base64; see memory `mcp_response_image_content`) |
| Both (recommended, in phases) | REST + UI first; MCP after API keys exist |

The public MCP lives in the broker, not at home. The home side never
speaks MCP to the public, so none of the 8 internal tools can leak
through a configuration error.

## 9. Security review

### 9.1 Threats

| # | Threat | Control |
|---|---|---|
| T1 | Admin or ingest route reachable (`DELETE /kb`, `/ingest/*`, MCP `ingest_document`) | separate `server-search` build without those classes; route-list test; firewall allows only `SEARCH_PORT` from EDGE |
| T2 | SSRF through URL fetch (`FileFetcher`) | not reachable in `server-search`; LAB egress allowlist |
| T3 | Host information in results (`/host/tank/...`) | field allowlist mapper; test for any `/` path in output |
| T4 | Payload enumeration with `filter` | no filter accepted |
| T5 | Resource exhaustion: long queries, big `top_k`, floods | caps (3.3), credits, deadline, bounded queue, 429, edge rate rule |
| T6 | Broker compromise sends crafted frames | fixed frame set with schema checks; agent forwards only search and page; embedding validation; read-only Qdrant key; one firewall rule |
| T7 | Agent link interception or impersonation | TLS 1.3 + client certificates from a private CA (offline root); the agent pins the broker CA |
| T8 | Home IP disclosure | outbound connections only; no A record for home; images come from R2, not home; no `Via` or internal host names in errors |
| T9 | Corpus scraping through image URLs (home upload bandwidth) | separate page credit pool (2 slots); edge cache; Turnstile; per-client image limits |
| T9a | Bad image bytes, or theft of the R2 write token | the broker accepts `PAGE_DATA` only for a `PAGE` it sent, caps the size at 1 MB, checks the WebP header and the SHA-256 before the PUT; the token writes only the image bucket and lives in Parameter Store, not on disk |
| T10 | AWS bill from an attack or a bug | origin locked to Cloudflare; AWS Budgets alarm; no autoscaling in v1 |
| T11 | Personal data in the log | HMAC client key with monthly key, 30-day retention, no raw IP, notice |
| T12 | Cache poisoning | cache key includes every parameter and the generation; only `RESULT` frames from authenticated agents fill it |
| T13 | Document text used as prompt injection by MCP clients | results are data; state it in the MCP tool description; no tool in the broker acts on result content |
| T14 | AWS credentials | instance roles, no long-lived keys; SSM Session Manager, no SSH port |
| T15 | Comcast terms | the Xfinity AUP prohibits "servers from the Premises that provide network content or any other services to anyone outside of your Premises" [X]. User's position (2026-12-04): the home services are reachable only by a service that the user owns and operates in AWS, and the user's service serves the public. The design enforces that position: the home side sends results and images only to the brokers (sections 2, 4.8); the EDGE egress rule allows only the broker addresses. This is the user's reading of the AUP; Comcast has not confirmed it (D8) |
| T16 | Redistribution of corpus content | page images and text go public. The DTIC documents came from archive.org; their distribution statements are not checked; the user confirmed 2026-12-15 that all are public documents (D10 closed) |

### 9.2 What each layer enforces

| Layer | Enforces |
|---|---|
| Cloudflare edge | TLS, WAF managed rules, per-IP rate rule, Turnstile, DDoS absorption, image cache |
| Broker | auth (session or key), per-client fair queue, quotas, deadline, queue bound, coalescing, caches, request validation, query log |
| Agent (`edge1`) | mTLS, frame allowlist, global semaphore, page pool, deadline check |
| OPNsense | EDGE → one host and one port; EDGE egress → broker addresses only |
| `server-search` | KB allowlist, caps, no filter, field allowlist, semaphore, LAB-only bind |
| Qdrant | read-only JWT for the two collections |

## 10. Phased rollout with tests

| Phase | Work | Tests (gate) |
|---|---|---|
| 0 | Capacity: profile one cold search (stage timings, tank and L2ARC reads); choose and apply one fix from section 5; measure | 50 new queries at 1, 2, 4 clients through MCP; gate p50 ≤ 3 s, p95 ≤ 8 s at 2 clients |
| 1 | `server-search` module + core change (return embeddings) + field mapper; run on LAN | unit: mapper output has only allowlisted fields; caps return 400; route list = 4 routes (search, page, overlay, healthz; the overlay is corpus map O1); Qdrant write with the search JWT returns 403; `mvn -pl core test` green |
| 2 | broker + agent on the LAN (two broker processes) | credits never exceed N under 50 parallel clients; kill one broker → the other serves; kill the agent → 503 and cache hits; deadline expiry drops work; 429 at the bound; coalescing = 1 dispatch for 10 identical requests |
| 3 | AWS: two EC2 in two AZs, log to S3; Cloudflare Access in front (private preview); `edge1` and the EDGE rules | doc 16 tests 1, 5, 6; the agent reconnects after a broker restart; the log has one record per request; a replay script counts probes against a dummy map |
| 4 | Public UI with Turnstile, page images, embedding cache sent home | external scan of the home IP: no new open port; OPNsense log on `edge1`: no egress except the broker addresses; load test to 429; image fill through the broker and edge hit; a `PAGE_DATA` with a bad hash is refused; AWS budget alarm fires in a test |
| 5 | API keys, REST docs, public MCP | key revoke works in under 1 min; MCP tool lists one tool |
| 6 | Heatmap replay when Strategy D's map exists | replay of the full log against map generation g |

## 11. Code changes in this repo

| Change | Where |
|---|---|
| return query vectors from the search path (internal type) | `core`: `ColPaliPipeline`, `ChunkPipeline`, `FusionEngine` |
| optional precomputed embedding on the search path | `core` (phase 4) |
| public hit mapper and caps | new, in `server-search` |
| `server-search` module | new |
| `broker`, `search-agent` | new modules, or a separate repo (decision D11) |

## 12. Costs

Prices are list prices in USD, AWS region us-east-1, fetched
2026-11-01 by a research agent from the vendor pages in section 14. I
re-checked R2 and the CloudFront flat-rate plans myself on the same
day. All totals are [E].

### 12.1 Unit prices [X]

| Item | Price |
|---|---|
| EC2 t4g.small (2 vCPU, 2 GiB) | $0.0168 per hour (price-list JSON of 2026-10-29) |
| EC2 t4g.medium (2 vCPU, 4 GiB) | $0.0336 per hour |
| Public IPv4 address | $0.005 per hour, in use or idle |
| ALB | $0.0225 per hour + $0.008 per LCU-hour; WebSocket and gRPC supported |
| API Gateway REST API (the only type with API keys and usage plans) | $3.50 per million requests (first tier) |
| API Gateway WebSocket API | $1.00 per million messages + $0.25 per million connection-minutes |
| AWS WAF | $5 per web ACL + $1 per rule + $0.60 per million requests; CAPTCHA $0.40 per 1,000 attempts |
| CloudFront pay-as-you-go | always free 1 TB + 10 M requests per month; then $0.085 per GB |
| CloudFront flat-rate plans | Free $0 (1 M requests, 100 GB), Pro $15 (10 M, 50 TB), Business $200 (125 M, 50 TB); WAF and Route 53 included; no overage charges |
| S3 Standard | $0.023 per GB-month; PUT $0.005 per 1,000 |
| AWS data out to the Internet | first 100 GB per month free (all services), then $0.09 per GB |
| Firehose | $0.029 per GB (5 KB units) |
| Cloudflare Free plan | $0: 5 WAF custom rules, Free Managed Ruleset, 1 rate rule (per IP, 10 s period) |
| Cloudflare Pro | $25 per month ($20 annual): full managed ruleset + OWASP, 2 rate rules, period up to 1 min |
| Turnstile | $0, unlimited challenges, 20 widgets |
| Pages (static) | $0, unlimited static requests |
| Cloudflare Tunnel | $0 on all plans |
| Workers Paid | $5 per month incl. 10 M requests + 30 M CPU-ms |
| Durable Objects | $0.15 per M requests (1 M incl.); $12.50 per M GB-s (400k incl.); incoming WebSocket messages bill 20:1 |
| R2 Standard | $0.015 per GB-month; Class A $4.50 per M; Class B $0.36 per M; **egress free**; free 10 GB, 1 M A, 10 M B |
| Cloudflare Load Balancing | **unconfirmed**: about $5 per month in a third-party list; Cloudflare's docs give no price (dashboard only) |

Terms that matter:

- Cloudflare removed the old "non-HTML content" clause in May 2023. The
  current terms let Cloudflare limit sites that serve "a
  disproportionate percentage of pictures" through the CDN unless the
  content is on R2, Images or Stream [X]. Page images on R2 are inside
  the terms; images proxied from home are a risk. This is one more
  reason for R2.
- Analytics Engine caps a blob at 16 KB, so it cannot hold a
  multivector embedding. The log goes to S3 (or R2).
- A Durable Object is one instance that Cloudflare restarts after a
  failure. That is not "two or more instances" in the sense of the HA
  goal.

### 12.2 Monthly estimate, design C (recommended) [E]

Assumptions: the broker work fits a t4g.small at these loads (not
measured); images go home → broker → R2 (4.8), so each first fill is
AWS egress; worst case 5 new distinct images of 275 KB per search
(0 % cache hit), capped by the corpus (934,834 pages ≈ 257 GB); a log
record is about 15 KB on average (section 4.6); the Cloudflare Free
plan.

| Line | 10k searches | 100k | 1M | Arithmetic |
|---|---|---|---|---|
| 2 × t4g.small | 24.53 | 24.53 | 24.53 | 0.0168 × 730 h × 2 |
| 2 public IPv4 (Elastic IPs, agent endpoints) | 7.30 | 7.30 | 7.30 | 0.005 × 730 × 2 |
| EBS 2 × 8 GB gp3 | 1.28 | 1.28 | 1.28 | 16 GB × ~$0.08 (price not confirmed) |
| Load balancer: Cloudflare LB | ~5 | ~5 | ~5 | unconfirmed |
| S3 log storage (month 1) + PUTs | 0.44 | 0.47 | 0.79 | 0.15 / 1.5 / 15 GB × 0.023 + 87,600 PUTs × 0.005/1k |
| AWS egress, JSON (20 KB a search) + image fills (broker → R2) | 0 | 0 – 3.56 | 0 – 15.93 | JSON 0.2 / 2 / 20 GB; fills ≤ 13.75 / 137.5 / 257 GB (1M: corpus cap); (total − 100 GB free) × 0.09. Fills stop when a page is in R2, so after the corpus is filled only JSON remains (0) |
| R2 page images | 0 – 3.71 | 0 – 3.71 | 0 – 3.71 | only pages that results show (no pre-fill); 10 GB free; 3.71 is the bound if all 257 GB (275 KB a page) are shown: (257 − 10) × 0.015 |
| R2 writes | 0 | 0 | 0 | $4.50 per M new pages; 1 M writes a month free |
| Cloudflare plan, Turnstile, Pages | 0 | 0 | 0 | Free plan |
| **Total per month** | **≈ 39–42** | **≈ 39–46** | **≈ 39–59** (the high end only in fill months) | |

Variants:

- ALB in place of Cloudflare LB: + $16.43 hours + 2 IPv4 $7.30 + LCU
  (small, the images do not pass it) ≈ **+ $24**, so about $63–67.
- Cloudflare Pro (managed ruleset, 2 rate rules): + $25.
- The log grows each month: at 1 M searches, + 15 GB × $0.023 = about
  $0.35 more per month, each month.
- t4g.medium if the JVM needs more than 2 GiB: + $24.53.

### 12.3 Design A and B for comparison [E]

From the research agent's arithmetic (its assumptions: 5 images at
275 KB per search, 0 % image cache hit, 42 KB per log record, images
through CloudFront and the ALB):

| Design | 10k | 100k | 1M | Main lines |
|---|---|---|---|---|
| A. All AWS (2 × t4g.small, ALB, WAF 1 ACL + 5 rules, CloudFront, S3) | ≈ 68 | ≈ 72 | ≈ 141 (≈ 124 with CloudFront flat-rate Pro) | EC2 24.53, ALB 16.43 + LCU, IPv4 14.60, WAF 10–14, CloudFront 0–32 |
| B. All Cloudflare (Workers Paid + Durable Objects + R2) | ≈ 5 | ≈ 5 | ≈ 6–10 | Workers $5; the rest inside included amounts |
| C. Mixed (12.2) | ≈ 39–42 | ≈ 39–46 | ≈ 39–59 | EC2, IPv4, image-fill egress |

B is the cheapest by far. It is not recommended because it breaks two
user decisions (Java/Quarkus; a broker that the user writes and runs in
AWS) and its single Durable Object is not multi-instance HA. If cost
becomes the main driver, B is the fallback to reopen.

## 13. Open decisions for the user

| # | Decision | Recommendation |
|---|---|---|
| D1 | Public path: the 2026-10-23 network decision (Cloudflare Tunnel to a LAB service, Access login) or this plan (agent to an AWS broker, Cloudflare edge in front) | **closed 2026-12-15 (user):** AWS edge, no Cloudflare edge or hosting. The UI is S3 + CloudFront (the roman pattern); page images and the broker entry are AWS as well (design A family, §6, §12.3; details in P5). Cloudflare holds DNS only (grey-cloud records, managed with the `cf` CLI), as for roman. |
| D2 | Phase 0 capacity fix: page-cache warm, GPU (where is the A4500?), NVMe, or big-dumb replicas | test the page-cache warm first (no purchase), then a GPU for the sidecar |
| D3 | Agent channel: WebSocket or gRPC | WebSocket |
| D4 | Auth: anonymous, keys, or both | both |
| D5 | Interface: REST + UI, MCP, or both | both, MCP in phase 5 |
| D6 | Load balancer for the two brokers: Cloudflare Load Balancing or ALB | Cloudflare LB (about $24 a month less), after its price is confirmed in the dashboard |
| D7 | Log retention and the public notice text | section 4.7 |
| D8 | Comcast AUP | **closed 2026-12-04 (user):** the home services serve only the user's own AWS service; that service serves the public. Design rule: home data goes only to the brokers (T15) |
| D9 | Image storage: lazy fill only (decided 2026-12-04, no pre-fill); optional R2 expiry after N days; home upload bandwidth | expiry off at launch; turn it on if R2 passes the 10 GB free tier; measure the home upload in phase 0 |
| D10 | Check DTIC distribution statements before images and text go public | **closed 2026-12-15 (user):** the documents are fully public (all public documents); no check before images and text go public |
| D11 | Broker and agent in this repo or a new repo | this repo, new modules (shared request types) |
| D12 | Qdrant API key + JWT on vector-store (production change) | yes, in phase 1, with a go |

## 14. Sources

- Measurements 2026-11-01 on vector-store: sidecar `/info`,
  `/embed_query` timings, `search_documents` timings over MCP,
  llama-server `/v1/embeddings` timings, `free -g`, `df` of
  `tank/page-images`.
- [query-path.md](../components/query-path.md),
  [prefetch-service-contract.md](../accelerators/prefetch-service-contract.md),
  [qdrant-upgrade-1.19-v1.md](qdrant-upgrade-1.19-v1.md) (step 6 log).
- Network project: `network_hardening_implementation/16_cloudflare_tunnel_ingress.md`,
  `decisions.md` (2026-10-15, 2026-10-23).
- Claude Doc "Vector-space map and Xeon Phi search strategies",
  Strategy E (read 2026-11-01).
- Xfinity Acceptable Use Policy, revised and effective 2021-02-01:
  https://www.xfinity.com/corporate/customers/policies/highspeedinternetaup
  (fetched 2026-11-01).
- Prices (fetched 2026-11-01; page dates where the page gives one):
  - EC2 on-demand: https://aws.amazon.com/ec2/pricing/on-demand/ (price-list JSON 2026-10-29)
  - ALB: https://aws.amazon.com/elasticloadbalancing/pricing/
  - API Gateway: https://aws.amazon.com/api-gateway/pricing/ ;
    HTTP vs REST features: https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-vs-rest.html
  - AWS WAF: https://aws.amazon.com/waf/pricing/
  - CloudFront: https://aws.amazon.com/cloudfront/pricing/pay-as-you-go/ ;
    flat-rate: https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html
  - S3: https://aws.amazon.com/s3/pricing/ (JSON 2026-10-15)
  - VPC (IPv4, inter-AZ): https://aws.amazon.com/vpc/pricing/
  - Firehose: https://aws.amazon.com/firehose/pricing/
  - Cloudflare plans: https://www.cloudflare.com/plans/
  - WAF custom rules: https://developers.cloudflare.com/waf/custom-rules/ (2026-10-16);
    rate limiting: https://developers.cloudflare.com/waf/rate-limiting-rules/ (2026-08-25)
  - Tunnel: https://developers.cloudflare.com/tunnel/ (2026-09-11)
  - Turnstile: https://developers.cloudflare.com/turnstile/plans/ (2026-08-14)
  - Pages: https://developers.cloudflare.com/pages/platform/limits/ (2026-09-05)
  - Workers: https://developers.cloudflare.com/workers/platform/pricing/ (2026-10-02)
  - Durable Objects: https://developers.cloudflare.com/durable-objects/platform/pricing/ (2026-10-18)
  - R2: https://developers.cloudflare.com/r2/pricing/ (2026-10-30)
  - Analytics Engine limits: https://developers.cloudflare.com/analytics/analytics-engine/limits/
  - Service-specific terms: https://www.cloudflare.com/service-specific-terms-application-services/ ;
    https://blog.cloudflare.com/updated-tos/ (2023-05-16)
  - Cloudflare Load Balancing: no official price page found;
    third-party figure https://www.costbench.com/software/load-balancers/cloudflare-load-balancing/ (unconfirmed)
- Qdrant read-only key and JWT RBAC: Qdrant security docs
  (https://qdrant.tech/documentation/guides/security/), not re-read for
  this plan; verify before phase 1.
