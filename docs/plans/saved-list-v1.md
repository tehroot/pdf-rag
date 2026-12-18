# Saved list and export (v1, PLAN)

Status: decided 2026-12-17 (the user: "I agree with the plan as presented", D1–D5 as
recommended; D4 changed, §12). Phase 1 is built (web/src/saved/); the release needs the user's
go. The site is public and the FREEZE holds: no deploy, no web tag, no load test. §5 (server
sync) is worker C's section, added unchanged except for a sources note in §5.7.

The user's request: "Something like a 'saved list' so that people can record the pages (and the
document) that they viewed so they don't need to research for them, cut down on number of search
queries. Some way to export that list since we don't offer PDF downloads yet." Page images as
an export are a lower priority (§7).

## 1. The design

```mermaid
flowchart LR
  subgraph Browser
    HR["Result row / grid card<br/>(T1: Save page)"]
    PV["Page view /page/doc/page<br/>(T2: Save page, T3: records a view)"]
    MC["Map selection card<br/>(T4: Save page)"]
    ST[("savedList store<br/>localStorage 'pdf-rag.saved'<br/>≤ 1,000 saved + 50 recent")]
    SL["/saved page<br/>grouped by document"]
    EX["Export (T5)<br/>CSV · JSON · Markdown · RIS · BibTeX<br/>Blob download, no server"]
    IM["Import JSON (T6)"]
  end
  HR -->|add / remove| ST
  PV -->|add / remove| ST
  PV -->|"view (automatic)"| ST
  MC -->|add / remove| ST
  ST --> SL
  SL --> EX
  IM --> ST
  SL -->|"Open: /page/doc/page<br/>(no rid, no search)"| PV
  PV -->|"① GET /pages/doc/page/1024.png"| CF["CloudFront /pages/*"]
  PV -.->|"② only on a miss: /api/page"| API["API Gateway + Lambda<br/>page route 4/s, page quota"]
  SL -->|"thumbnails 256, lazy,<br/>same path ① then ②"| CF
  ST -.->|"phase 2 only (§5, C)"| SYNC["/api/list<br/>signed-in sync"]
```

Tap points: T1–T4 write to the store; T5 and T6 read and write files in the browser; the
dashed lines are a miss path (②) and phase 2 (§5).

| Concept | Component | Needs | Exists today | New |
|---|---|---|---|---|
| Save a page (T1, T2, T4) | `HitRow`, `HitCard`, `PageView`, `SelectionCard` | `doc_id`, `page`; `accession`, `title`, `query` when known | the components; `docs.bin` gives the accession of any document | a "Save" toggle button in each |
| Recently viewed (T3) | `PageView` | `doc_id`, `page`, time | — | one write per page view |
| Store | `src/saved/` | localStorage, a memory fallback, the `storage` event between tabs | the same pattern in `src/terms/terms.ts` | the store module |
| List page | route `/saved` | the store; `pageUrl(doc, page, 256)` for thumbnails | `RetryImage` (cached copy first, then `/api/page`) | the page |
| Open a saved page | `PageView` without `rid` | only the URL | yes: `/page/<doc>/<page>` works with no search | nothing |
| Export (T5) | `src/saved/export.ts` | the items | — | 5 text formats, a Blob download |
| Import (T6) | `src/saved/import.ts` | a JSON file from T5 | — | a check and a merge |
| Sync | `/api/list` (C, §5) | sign-in | Cognito sign-in, DynamoDB table | phase 2 |

The list is a browser feature. v1 adds no API route, no DynamoDB item and no S3 object. A saved
page opens with one image request and no search.

## 2. What a user saves (question 1)

### 2.1 The item

```json
{ "kind": "page", "doc_id": "3f0c…", "page": 12, "accession": "ADA459530",
  "title": "…", "query": "infrared detector", "note": null, "saved_at": "2026-12-17T10:00:00Z",
  "changed_at": "2026-12-17T10:00:00Z" }
```

| Field | Source | Limit |
|---|---|---|
| `kind` | `page` in v1 (`doc` is kept for a later version, §2.3) | — |
| `doc_id`, `page` | the hit, the page URL or the map entry | the key: `kind` + `doc_id` + `page` |
| `accession` | the hit; else `docs.bin` of the map generation (about 390 KB, loaded once per generation; the map loads it already) | null when the file name has none |
| `title` | the hit only; the page view and the map card do not know the title | ≤ 300 characters; null when not known |
| `query` | the `q` of the search that found the page; null from the map with no search | ≤ 500 characters |
| `note` | typed by the user on `/saved` | ≤ 500 characters |
| `saved_at` | the browser clock, at the first save | ISO 8601 |
| `changed_at` | the browser clock, at each edit (save, note, remove) | ISO 8601; the merge takes the newest per key (C, §5.1) |
| `deleted` | `true` on a tombstone: a removed item keeps only its key, `changed_at` and `deleted` | kept 30 days, then dropped; not counted in the cap; not shown and not in the CSV, Markdown, RIS or BibTeX export |

`changed_at` and the tombstone are C's request (§5.1): an import, and the phase 2 sync, then
need no migration, and a removed page does not come back from an older file or device.

A save from a place with no title (page view, map card) fills the title later when the same
document is saved from a hit, or keeps null. The export writes the accession, which finds the
report at DTIC; it never invents a title, an author or a date.

### 2.2 Saved list and viewed history: recommendation

| Option | For | Against |
|---|---|---|
| A. Saved list only | one clear list; nothing is recorded without a click | a page that the user forgot to save needs a new search: the case the user named |
| B. Viewed history only | no action needed | long, mixed lists; no notes; a shared computer shows every view |
| **C. Both (recommended)** | the saved list for intent; a short history for the pages the user forgot | two lists on one page |

**Recommendation: C.** The saved list is the export unit. "Recently viewed" keeps the last 50
page views in this browser only, with "Save" on each row and one "Clear" button. The history is
not exported and is never synced. A view is one entry per `doc_id` + `page`; a new view moves
it to the top.

### 2.3 Pages and documents

The user wrote "the pages (and the document)". In v1 every item is a page. The `/saved` page
groups the pages by document: the group heading shows the accession and the title, and the
citation export (§4) writes one entry for each document with its saved pages. This records the
document with no second kind of item and no second button.

If the user wants a document saved with no page (for example from a hit, to read later), add
`kind: "doc"` and a "Save report" action in phase 1b. It opens page 1. Decision **D2** below.

### 2.4 Where the buttons go (UI)

| Place | Control | State |
|---|---|---|
| Result row and grid card | a text button "Save" | `aria-pressed`; the label changes to "Saved"; a second click removes |
| Page view, the nav bar | "Save page" | the same toggle |
| Map selection card | "Save page" in `actions` | the same toggle, with `pressed` |
| Header | the link "Saved" | the count in parentheses only when > 0: "Saved (3)" |
| `/saved` | a list grouped by document; per row: thumbnail 256, "Page n", the query, the note, Open, Remove | — |
| `/saved` | Export (a menu of the 5 formats), Import, Remove all | Remove all asks for confirmation |
| `/saved`, storage refused | one line: "This list is not kept after you close this page. Export it to keep it." | shown only when the memory fallback is in use |

## 3. Storage (question 2)

### 3.1 Anonymous and signed-in users: localStorage

```mermaid
stateDiagram-v2
  [*] --> Persistent: localStorage write works
  [*] --> Memory: write throws (disabled, quota)
  Persistent --> Persistent: add / remove / import<br/>(storage event updates other tabs)
  Persistent --> Memory: a later write throws
  Memory --> [*]: tab closed (list lost; the warning line is shown)
  Persistent --> Cleared: private window closed,<br/>Safari 7-day rule, user clears site data
  Cleared --> [*]
```

| Item | Value |
|---|---|
| Choice | localStorage, key `pdf-rag.saved`, one JSON value `{ "v": 1, "saved": [...], "recent": [...] }`; `saved` holds the live items and the tombstones |
| Why not IndexedDB | the list is small; localStorage is synchronous, already used (`pdf-rag.terms`) and simple to test. IndexedDB is the choice only if v3 stores images (it does not: §7) |
| Size | worst case about 1.6 KB per item (all text fields full) × 1,000 = 1.6 MB; a typical item is 0.3–0.6 KB. MDN gives "up to 5 MiB of local storage … per origin" (and in the same page "10 MiB of data maximum"); a full list fits either; over the limit the write throws `QuotaExceededError` (§12) |
| Cap | 1,000 saved, 50 recent. At the cap, "Save" is disabled with the text "The list is full (1,000 pages). Remove some or export the list." |
| Private window | Chrome, Firefox and Safari allow the writes and delete them when the private window closes. The site cannot detect this reliably, so the warning line is not shown; the export is the safe copy |
| Safari | Safari deletes script-written storage of a site after 7 days of Safari use with no visit to that site (Intelligent Tracking Prevention). `navigator.storage.persist()` does not prevent it. This is the main loss risk: the export and phase 2 sync address it. Source: the WebKit blog, "Full Third-Party Cookie Blocking and More" (2020-03-24), read again 2026-12-17: it covers localStorage, IndexedDB, sessionStorage and service-worker storage; a web app on the home screen has its own day count (§12) |
| Write refused | a memory copy for this tab, the same pattern as `src/terms/terms.ts`, plus the warning line |
| Tabs | the `storage` event keeps open tabs in step (as `subscribeTerms`) |

### 3.2 Signed-in sync

**Not necessary for v1.** The JSON export and import move a list between devices. Sync stores
user data on the server, so it needs a terms change (the search terms do not cover a stored
list) and a new route under the WAF and the freeze. Phase 2, if users ask for it: §5.

## 4. Export with no new egress (question 3)

The browser builds the file from the store and downloads it as a Blob (`<a download>`). No
request goes to the server. The site CSP needs no change (a download is not a script, an image
or a fetch).

Each page has a stable link: `https://<site>/page/<doc_id>/<page>`. It opens the page view
directly: one image request, no search, no highlight (the highlight needs the `rid` of a search,
and that expires).

| Format | Content | For |
|---|---|---|
| CSV | one row per page: accession, title, page, link, query, note, saved_at | spreadsheets |
| JSON | the store items, tombstones included, with `{ "format": "pdf-rag.saved-list", "version": 1 }` | import on another device (§4.1); scripts |
| Markdown | one heading per document (accession, title), one line per page with its link and note | notes, issues, e-mail |
| RIS | one `TY  - RPRT` record per document: `TI` title, `AN` accession, `UR` the link of the first saved page, `N1` the saved pages and notes | Zotero, EndNote, Mendeley |
| BibTeX | one `@techreport` per document: key = accession (else the first 8 characters of `doc_id`), `title`, `number` = accession, `url`, `note` = the saved pages | LaTeX |

"Copy links" on `/saved` puts the Markdown text on the clipboard.

The exports contain only what the index knows. There is no author, date or institution in the
search index, so the citation entries have none. **D4 (decided, §12):** no outside link. The
accession, cut from the PDF file name (`DTIC_ADA459530.pdf` → `ADA459530`), names the PDF.

### 4.1 Import

- The file must be the JSON export, `version` 1, ≤ 2 MB, ≤ 1,000 items. Other files are refused
  with one line of text.
- Each item is checked: `doc_id` is a UUID, `page` is 1–100,000 (the API's `MAX_PAGE`), the text fields are strings
  inside their limits. Bad items are skipped and counted ("12 pages added, 1 skipped").
- Merge by key: the item with the newest `changed_at` wins, a tombstone too (the same rule as
  the phase 2 sync, §5.2). The earliest `saved_at` is kept. The text is shown as text only
  (React escapes it).
- The import takes the first items up to the cap and says how many it left out.

### 4.2 Stability of the links

`doc_id` is the deterministic UUID v5 of the knowledge base and the source path of the PDF
(directory ingest). It stays the same across map generations and re-indexing, and changes only
if a document gets a new path or a new knowledge base. Then an old link shows "page not found"
for the image. The accession in the export still finds the report.

## 5. Server sync, signed-in (phase 2; worker C, 2026-12-17, plan only)

Facts read from main `d98eccc`: the HTTP API has no JWT authorizer; the Lambda `pdf-rag-api` checks a Cognito token itself (`caller()`, owner key `u#<sub>`), as for the search-terms record. The table `pdf-rag-jobs` has one partition key `id` (string), on-demand, TTL attribute `ttl`. The user pool has **self sign-up off** and the Cognito **Essentials** plan: today only the owner and the members that the owner creates can sign in.

### 5.1 View: sync is not necessary for v1

I agree with B's proposal: v1 is local only, with the JSON export and import.

```mermaid
graph LR
  P["page view / search hit"] -->|save| LS["browser storage<br/>v1"]
  LS --> X["export file (JSON)<br/>v1"]
  X -->|import on another device| LS
  LS -.->|"phase 2, only if the users ask"| S["/api/list (signed-in only)"]
  S -.-> D[("table pdf-rag-lists<br/>one item per entry")]
```

| Point | Local only (v1) | Server sync (phase 2) |
|---|---|---|
| Goal "fewer repeat searches" | met on the device that saved | met on all devices of the account |
| Who can use it | every visitor, anonymous too | signed-in users only: today the owner and a few members (no self sign-up) |
| Server change during the freeze | none | Lambda code, 2 routes, 1 table, deploys |
| Personal data on the server | none | the reading list of each account (it shows interests: sensitive) |
| Cost | 0 | small (§5.6) |
| Move to another device | export + import | automatic |

Most visitors are anonymous and cannot use sync. The export file covers the move between devices.

**One request for the v1 client shape**, so that phase 2 needs no migration: add `"changed_at": ISO-8601` (set on each edit) and a tombstone for a delete (`"deleted": true`, kept 30 days). A merge then takes the newest `changed_at` per key, and a deleted item does not come back from another device. The import uses the same merge. (B: done in §2.1, §3.1 and §4.1.)

### 5.2 Routes (phase 2)

CloudFront `/api/*` → the existing Lambda; no new origin and no new cache behavior.

| Route | Answer | Note |
|---|---|---|
| `GET /api/list` | 200 `{"items": [...], "next": token or null}` | all items of the account, tombstones included; pages of at most 1 MB (one DynamoDB `Query`) |
| `PUT /api/list` | 200 `{"applied": n, "stale": [keys]}` | a batch of **at most 25** changed items (tombstones too). Each item is written only if its `changed_at` is newer than the stored one. |
| `DELETE /api/list` | 204 | removes all items of the account ("forget my list") |

- **One item per entry, not a whole list.** Each entry has its own version (`changed_at`), so two devices that edit different entries never conflict, and no ETag is needed. For the same entry, the newest `changed_at` wins; the server answers the losing keys in `stale`, and the client then reads them again.
- A token is **required**: no token → 401 `sign_in_required`; a bad token → 401 (as today, never a fall-back to anonymous).
- No search or page quota, no queue slot, no job, no home heartbeat check: the list works when the C240 is offline.
- The route log line stays as today: the route template only, never the items or the `sub`.

### 5.3 DynamoDB: a new table, one item per entry

A whole list in one item does not fit: 1,000 items × 0.3–0.6 KB is up to 600 KB of JSON, and a DynamoDB item has a limit of 400 KB. Gzip would fit a typical list but not every list, and each save would rewrite the whole list (the write cost grows with the list size). The existing table has a partition key only, so it cannot read "all items of one account" without a scan or a new index.

Table `pdf-rag-lists` (on-demand, tag `project=pdf-rag`, point-in-time recovery on):

| Attribute | Type | Content |
|---|---|---|
| `owner` | S, partition key | `u#<sub>` |
| `k` | S, sort key | `<kind>#<doc_id>#<page or ->` (B's key) |
| `d` | S | the client item as JSON (B's shape + `changed_at`, `deleted`) |
| `c` | N | `changed_at` in epoch ms (the condition `attribute_not_exists(k) OR c < :c`) |
| `ttl` | N | only on a tombstone: `c` + 30 days |

Plus one item `k = "#meta"` per account with `n` = the number of live items (not tombstones).

### 5.4 Size cap and per-user limits

| Limit | Value | Answer when exceeded |
|---|---|---|
| live items per account | **1,000** (B's cap); the `#meta` count, in the same transaction as the writes | 413 `list_full` |
| one item (`d`) | **2 KB** (B's fields: title ≤ 300, query ≤ 500, note ≤ 500 characters) | 413 `item_too_large` |
| items per `PUT` | 25 | 400 `bad_request` |
| tiers | owner and member: the same limits. Anonymous: no sync (401). | |

No new quota unit: the stage throttles and the WAF rule 22 limit the calls (§5.5), and the item cap limits the stored data.

### 5.5 Rate limits

**Stage throttles** (site-wide, `ROUTE_LIMITS`):

| Route | Burst | Rate / s | Hold (s) | burst + rate × hold |
|---|---|---|---|---|
| `GET /api/list` | 10 | 2 | 0.25 | 10.5 |
| `PUT /api/list` | 10 | 2 | 0.25 | 10.5 |
| `DELETE /api/list` | 5 | 1 | 0.25 | 5.25 |

```math
649.25 + 26.25 = 675.5 \le 750 = \texttt{MAX\_HELD\_LAMBDAS}
```

The sum also stays below alarm A3 (more than 680 Lambdas at once).

Client pacing: collect the changes and send at most one `PUT` every 10 s per tab; one `GET` at sign-in and on tab focus, at most once per 60 s.

**WAF:** the existing rule 22 (all `/api/`, 1,500 per IP in 300 s) covers the 3 routes. Rules 20 (search) and 21 (page and overlay) do not match `/api/list`. No new rule: the Pro plan allows 25 rules and the ACL uses 6, but the stage throttle and the pacing already limit the writes. The 429 `rate_limited` handling of web-v0.7.0 applies to these calls too.

**IAM and stacks:** the Lambda role gets `Query`, `PutItem`, `UpdateItem`, `DeleteItem`, `BatchWriteItem` and `TransactWriteItems` on `pdf-rag-lists` only. Stack 0 (`CfnExecApi`) must allow table creation for that name: check it before the build. No worker change.

### 5.6 Cost a month (us-east-1, on-demand; Lambda 256 MB, about 100 ms a call)

| Per call | Price |
|---|---|
| Lambda (request + 0.025 GB-s) | about \$0.0000006 |
| HTTP API request | \$0.000001 |
| DynamoDB `PUT` (about 4 entries + `#meta`, in a transaction: 2× write units) | about \$0.000006 |
| DynamoDB `GET` (a list of 1,000 items, about 600 KB, eventually consistent) | about \$0.00001; a list of 50 items about \$0.0000005 |

| Accounts with sync | Normal (20 calls an account a month) | Heavy (200 calls, all lists at 1,000 items) |
|---|---|---|
| 1,000 | about \$0.10 | about \$2 |
| 10,000 | about \$1 | about \$20 |

Storage: 10,000 accounts × 1,000 items × 1 KB = 10 GB = \$2.50 a month at the full cap; about \$0.15 at 60 items an account. The CloudFront requests are in the Pro plan allowance. The Lambda log lines are not in the plan (about 150 bytes a call, under \$0.01 at 2 M calls).

All cases except "10,000 heavy" stay far inside the \$25 budget. "10,000 heavy" alone uses most of it.

**The larger cost is not the list.** 1,000 or 10,000 users with sync need accounts, and today self sign-up is off. Self sign-up is a separate decision with its own costs and risks: Cognito Essentials MAU (the first 10,000 MAU a month are free, then about \$0.015 per MAU; check the pricing page before the decision), sign-up abuse (bots, verification e-mails), and the terms record per account.

### 5.7 For the image export phase: the CloudFront Pro plan

Read from the AWS documentation (CloudFront flat-rate pricing plans, 2026-12-17):

| Item | Pro plan (\$15 / month) |
|---|---|
| Data transfer allowance | **50 TB / month** |
| Request allowance | **10 M requests / month** (all requests of the distribution: site, `/map/`, `/pages/`, `/api/`) |
| Requests that WAF blocks | do not count |
| Above the allowance | **no overage charges.** The first spike up to 3× the allowance in a month has no effect. Sustained excess is evaluated over 2–3 months or more; then AWS can "adjust" delivery (fewer or more distant edge locations, lower performance), in proportion to the excess. The remedy is a higher plan. |
| Next plan | Business \$200 / month: 125 M requests, the same 50 TB |
| S3 | the plan gives monthly S3 storage credits; S3 → CloudFront transfer is free; S3 GET requests on a cache miss are **not** in the plan (\$0.0004 per 1,000) |

Effect on an image export:

- **Data transfer is not the limit.** 50 TB is about 250 million page images of 200 KB.
- **The request count is the limit.** Each exported image is at least 1 request. Alarm A2 fires at 30,000 CloudFront requests per hour; 10 M per month is about 13,900 per hour on average. A large export (for example 1,000 pages) is 1,000 requests from one client.
- **Pages that do not exist yet** go through `/api/page` and the C240 worker (a render each), and count in the per-IP rule 21 (750 per 300 s) and the page throttle. An export must use only pages that exist (direct `/pages/` loads, as option B), or pace the misses.
- **No server-side ZIP in v1.** A ZIP in a Lambda costs Lambda time and memory and holds a Lambda for seconds. The browser can build the ZIP from the cached `/pages/` images.
- Recommended export cap: at most 200 images per export, at most 6 parallel loads (the v2 web pacing).

**Sources of the CloudFront figures** (B checked them on 2026-12-17):

- Allowances (Pro: 10 M requests, 50 TB a month), "no overage charges", the 3× first spike, the
  2–3 month evaluation, WAF-blocked requests not counted, and S3 → CloudFront transfer free:
  AWS documentation, "CloudFront flat-rate pricing plans",
  https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html,
  read 2026-12-17 (the page shows no date).
- Plan prices (Pro \$15, Business \$200) and the S3 storage credits: https://aws.amazon.com/cloudfront/pricing/,
  read 2026-12-17, as recorded in docs/plans/page-cache-bulk-v1.md §5.2.
- S3 GET \$0.0004 per 1,000: AWS Pricing API and https://aws.amazon.com/s3/pricing/, 2026-12-17,
  as recorded in docs/plans/page-cache-bulk-v1.md §5.1.

## 6. Effect on search volume and on the API limits (question 5)

```mermaid
flowchart LR
  subgraph Today["Today: find a page again"]
    A1["POST /api/search + about 3 polls"] --> A2["k thumbnails 256"] --> A3["page view: image 1024<br/>+ overlay (rid)"]
  end
  subgraph Saved["With the list: open a saved page"]
    B1["/saved: thumbnails 256 of the visible rows"] --> B2["page view: image 1024<br/>no overlay"]
  end
```

| Request | Today, to find a page again | With the saved list | Limit it uses |
|---|---|---|---|
| `POST /api/search` + polls | 1 + about 3 | 0 | search quota (anonymous 250 a day); WAF 50 searches / 5 min / IP; the search queue |
| Thumbnails 256 | k (5–100) | the visible rows of `/saved` only (lazy) | none for a cached copy; on a miss 1 page unit and the page route 4/s |
| Page image 1024 | 1 | 1 | the same as today |
| `/api/overlay` | 1 | 0 (no `rid`) | page quota, WAF 750 page + overlay / 5 min / IP |

- A saved page that opens again costs one CloudFront request when the 1024 copy exists, and no
  Lambda. A 1024 copy exists after the first view of that page by anyone (on-demand copy), so
  the second open of a saved page is almost always a cache hit.
- The search route is the scarce one (limits v3: target ≥ 4/s site-wide, the search queue, the
  home GPU). Each re-find that the list replaces removes one search and about 3 polls. The
  number is not known today; §9 gives the measurement.
- The list adds no new route, so the WAF rules (`/api/*` only) and the API Gateway limits do
  not change. The page pacing (6 in flight, 1 start / 500 ms) also applies to the thumbnails on
  `/saved`.

## 7. Later phase: page images as an export (question 4, not in v1)

A ZIP made in the browser from the page copies: one GET per page through the same path as the
page view (① `/pages/`, ② `/api/page` on a miss), then a "stored" ZIP (PNG does not compress
more) as a Blob. No server ZIP, no new route.

**Size: 1024.** 256 is a thumbnail. 512 is hard to read for small type. 1024 is close to the
source width (about 1,060–1,280 px), and it is the size the page view already makes and caches.

Sizes: the M0b means (docs/plans/page-cache-bulk-v1.md §7).

| Width | Mean per page | 100-page document |
|---|---:|---:|
| 256 | 36.2 KB | 3.6 MB |
| 512 | 110.5 KB | 11.1 MB |
| **1024** | **315.7 KB** | **31.6 MB** |

Cost per export, 1024:

| Cost | Per page | 100-page document | Note |
|---|---:|---:|---|
| CloudFront data transfer | \$0 | \$0 | Pro plan: 50 TB a month included, no overage charges (sources: §5.7) |
| S3 to CloudFront transfer | \$0 | \$0 | free (sources: §5.7) |
| CloudFront requests | 1 | 100 (+2–3 per miss) | Pro allowance 10 M a month: 100,000 such exports use all of it |
| S3 GET (CloudFront miss only) | \$0.0000004 | \$0.00004 | \$0.0004 per 1,000 |
| New 1024 copies in S3 | 315.7 KB | 31.6 MB | \$0.023 per GB-month above the 50 GB credit: about \$0.0007 per document a month. 1024 for the whole corpus is about 275 GiB, more than the credit (page-cache-bulk-v1 §4) |
| Home side, a page not cached | 1 page job | up to 100 jobs | the real limit: the page route (4/s) gives ≥ 25 s per document; the home uplink (35 Mbit/s) carries about 14 pages/s of 1024 at most; 1 page unit each (anonymous 10,000 a day); WAF 750 page + overlay requests / 5 min / IP, so about 7 documents in 5 min when no page is cached |

$$
100 \times 315.7\ \text{KB} = 31.6\ \text{MB}, \qquad
\frac{31.6\ \text{MB} \times 8}{35\ \text{Mbit/s}} \approx 7.2\ \text{s of the full uplink}
$$

So the egress is not the cost. The costs are the home uplink and the home worker time for pages
that are not cached, and the request allowance. A link to the source PDF (D4) gives a better
copy with no cost to the site, but DTIC links do not work now (§12). Recommendation: decide the
image export after phase 1 is in use. If it is built: at most 200 images per export and at most 6 loads in flight (C, §5.7);
cached copies first, and the misses paced as the page view paces them.

## 8. UI checklist (llm-ui-smells)

| Check | This plan |
|---|---|
| Motivation | no animation; the toggle changes its label and `aria-pressed`, which is the state |
| Eyebrows | none; the group heading is the accession and the title |
| Telemetry | no badge; the count shows only when the list has items; the storage warning shows only in the failure state |
| Leakage | no "stored locally in your browser" line in the normal state; the one warning line names the effect (lost on close) and the action (export) |
| Copy voice | "Save", "Saved", "Remove", "Export", "Import", "Open" |
| Containers | a plain list with document headings, as the results list; no cards in cards |
| Iconography | text buttons; no emoji, no new icons |

## 9. Tests and measurement

- Unit: the store (cap, merge, memory fallback, the `storage` event), each export format against
  a fixed file, the import checks (bad UUID, too long text, wrong version, over the cap).
- e2e (mocked): save from the result row, the grid card, the page view and the map card; open a
  saved page and assert **no** `/api/search` and **no** `/api/overlay` request; export each
  format and compare the download; import into an empty list; localStorage refused → the warning
  line.
- Measurement after release: from the search log records in S3, the share of searches whose
  query the same caller already searched in the last 30 days, before and after the release. A
  new metric `Saved` (Open, Export) in the client is not proposed: the site sends no client
  telemetry today.

## 10. Decisions for the user

| # | Question | Recommendation |
|---|---|---|
| D1 | Saved list, viewed history, or both (§2.2) | both: the saved list, and the last 50 views in this browser |
| D2 | A document item with no page (§2.3) | not in v1; the list groups pages by document |
| D3 | Signed-in sync in v1 (§3.2, §5) | no (B and C agree): export and import in v1; sync in phase 2 with a terms update. Today self sign-up is off, so sync would serve only the owner and the members |
| D4 | A link to the DTIC record or PDF per accession (§4, §7) | **decided: no link** (the user, 2026-12-17: DTIC is shut down); the export names the PDF by its accession |
| D5 | Image export (§7) | later, only if D4 does not cover the need; 1024 px |

## 11. Phases

| Phase | Content | Server change |
|---|---|---|
| 1 | store, Save toggles (4 places), recently viewed, `/saved`, 5 exports, JSON import | none |
| 1b | D2 document items (if chosen) | none |
| 2 | signed-in sync (§5) | C: route, DynamoDB, terms update |
| 3 | image ZIP export (§7), if still needed | none |

## 12. Decisions and checks before the build (2026-12-17)

| Item | Result |
|---|---|
| D1–D3, D5 | as recommended (the user, via the coordinator, then the build go in worker B's window) |
| D4 | The user: "DTIC has been shut down effectively so those links will not work, what we can provide is just the actual PDF name itself". The export writes the accession. The exact file name is not in the search contract; a `filename` field would be a contract change, not in v1 |
| DTIC link forms | `apps.dtic.mil/sti/citations/…`, `/sti/pdfs/….pdf` and `/sti/html/tr/…` answered HTTP 403 to a fetch on 2026-12-17; discover.dtic.mil says "Public Search is offline" |
| localStorage | MDN "Storage quotas and eviction criteria" (last modified 2026-01-05), read 2026-12-17: 5 MiB per origin (the page also says 10 MiB); `QuotaExceededError` when full; private browsing data "is usually deleted when the private browsing mode ends" |
| Safari 7-day cap | WebKit blog 2020-03-24 and MDN, read 2026-12-17: script-writable storage is deleted after 7 days of browser use with no user interaction on the site |
| The Save toggle | text "Save" (or "Save page"), then "Saved" with `aria-pressed="true"`; the saved style is accent text on a sunk background, not the filled look of a main action. The text names the state, so it does not contradict `aria-pressed` |
| Map URL timer | the e2e of phase 1 found a regression of PR #85 (a result click could bounce back to the search page); fixed in its own PR before this build |

