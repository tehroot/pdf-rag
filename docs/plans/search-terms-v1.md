# Search terms of use: a gate before the first search (v1, PLAN)

Status: rev 2, decided 2026-12-17; build go given. PR A: contract draft 7, `cloud/`, the
Lambda env (steps 1-2). PR B: web (step 3). Each deploy needs the user's go.

Rev 2 (the user's decisions): signed-in users accept **once per account** (T4); the web page
gates anonymous callers and the API refuses a search that is not marked, with the mark **in
the request body** (T5 = b). Then: S1, T1, T6, T7 as recommended; T3 = no fixed deletion date for all searches (the 90-day rule goes). T2: §2 as reviewed. All decided.

The user's request: "add a EULA that an IP must accept before searching that specifically
states that all searches are logged and retained for improvement purposes and
developmental utilization, and to not expect IP privacy for what you search for".

The site licenses no software that a person installs, so this document calls the text
"terms of use" (a EULA is a software licence). Decision T1 can change the name.

**We are not lawyers.** The text in §2 is a DRAFT. The user reviews it, and a lawyer too if
the user wants.

## 1. What is stored today (main 3e8474a)

The text must say what is really stored, no more and no less. The facts, from the code:

```mermaid
flowchart LR
  B[Browser] -->|"POST /api/search<br/>(query text)"| CF[CloudFront + WAF]
  CF -->|"CloudFront-Viewer-Address<br/>(IP:port)"| L[API Lambda]
  L -->|"job item: owner key, query spec<br/>(no IP)"| D[(DynamoDB pdf-rag-jobs<br/>expires 1 day after the end)]
  D --> W[Home worker]
  W -->|"POST /v1/search"| S[Home server-search<br/>does not log the query]
  W -->|"one JSON record per search"| LOG[(site bucket log/<br/>anonymous/: 90 days<br/>account/: no expiry)]
  CF -.->|"WAF sampled requests<br/>(IP, headers), 3 h"| WS[(AWS WAF console)]
  L -.->|"route, status, ms<br/>(no IP, no query)"| CW[(Lambda log, 1 month)]
```

| Where | What | Has the IP? | Kept |
|---|---|---|---|
| Search log record (`worker.log_record`) | `request_id`, receive and end times, tier, `client_key`, `query_raw`, `kb`, `top_k`, `mode`, generations, models, timings, the hits (doc, page, score), `internal` = the query vectors | No | `log/anonymous/`: 90 days (S3 rule `anonymous-query-log-90d`, decision Q5). `log/account/`: no expiry |
| `client_key` in that record | `sha256(owner)[:24]`. Anonymous owner = `HMAC(secret, UTC day + network)`; network = the IPv4 address (/32) or the IPv6 /64. Signed-in owner = the Cognito `sub` | No, but searches from one network on one UTC day share one key | as the record |
| DynamoDB job item | the owner key and the query spec | No | 1 day after the job ends |
| Daily quota counter | keyed by the owner key | No | 2 days |
| Lambda log | route, status, run time, request id | No (`log_request` never logs it) | 1 month |
| AWS WAF sampled requests | a sample of recent requests with the client IP and headers | **Yes** | 3 hours (AWS) |
| CloudFront, API Gateway access logs | none are configured | — | — |
| Bucket `pdf-rag-query-log` (stack `QueryLog`) | exists, no expiry rule (D7), but **no code writes to it today** | — | — |

Two corrections to the request brief:

- The live search log is in the **site bucket** (`log/`), not in the `pdf-rag-query-log`
  bucket. Anonymous records expire after **90 days**. The page today says so: "Anonymous
  searches are kept for 90 days; signed-in searches are kept with the account." Decision
  T3: keep the 90 days (the text says so) or remove the rule (the text says "no fixed
  deletion date"). **Decided: remove the rule** (§6 step 0).
- No raw IP goes into the search log. A record can be linked to a network for one UTC day
  only by whoever holds `ANON_KEY_SECRET`. The text may say "do not expect privacy"; it
  must not say that the log stores IP addresses.

## 2. The text (`terms-v1`, reviewed by the user; we are not lawyers)

The short form on the gate:

> **Search terms**
>
> All searches are logged. The log keeps the search text, the time, the settings, the
> results, and a coded key of your network (or of your account, if you sign in). We keep
> the log to improve and develop this service. Do not expect privacy for what you search
> for. Do not search for anything that you must keep private.
>
> [Read the full terms] [Accept]

The full text (route `/terms`):

> **Terms of use: search logging (version terms-v1)**
>
> 1. **All searches are logged.** For each search we keep: the search text; the time; the
>    search settings (mode, number of results); the results that we returned; the numeric
>    form of the search text that the search engine makes from it; whether you were signed
>    in; and a coded key of the caller.
> 2. **The caller key.** If you are not signed in, the key is a one-way code made from your
>    network address (the IPv4 address, or the first half of an IPv6 address) and the date.
>    The key changes each day. Your searches from one network on one day have the same key.
>    If you are signed in, the key is a one-way code of your account.
> 3. **IP addresses.** The search log does not keep your IP address. The services that
>    carry the request see it, and the site's firewall keeps a sample of recent requests,
>    with addresses, for up to 3 hours.
> 4. **Use.** We keep and use the log to improve and develop this service: for example to
>    measure and tune search quality, to test changes, to develop new features, and to
>    train and evaluate search models. People who develop this service can read the log.
> 5. **Retention.** We keep all searches, with or without sign-in, with no fixed deletion
>    date.
> 6. **No expectation of privacy.** Do not expect privacy for what you search for. Do not
>    search for personal, confidential, or classified information, or for anything that
>    you must keep private.
> 7. **Your acceptance is recorded.** Each search record keeps the version of these terms
>    that you accepted. If you are signed in, we also record your acceptance once with your
>    account, so it covers your searches from any browser.
> 8. **Changes.** A new version of these terms has a new version number. You must accept
>    each new version before your next search.
>
> By selecting Accept, you agree to these terms for your searches on this site.

Rules for the text: no number that changes with a map generation; no promise that the code
does not keep (for example "never shared"); every stored field in §1 is named.

## 3. Where each part attaches

```mermaid
flowchart LR
  G["① Gate (web)<br/>panel in place of the search form"] -->|Accept| LS[("localStorage<br/>pdf-rag.terms = terms-v1")]
  H["GET /api/health<br/>terms_accepted (signed in)"] -->|account accepted| SB
  LS --> SB[Search form]
  SB -->|"② POST /api/search<br/>{query, ..., terms: terms-v1}"| CF[CloudFront]
  CF --> L["③ API Lambda<br/>marked, or account record current?<br/>no → 403 terms_required"]
  L -->|"one transaction: quota + queue + job<br/>(+ account record, signed in, first time)"| D[("pdf-rag-jobs<br/>job item: spec.terms<br/>terms#u#&lt;sub&gt;#&lt;version&gt;: time")]
  D --> W["④ Home worker<br/>log record: terms, terms_source"]
  D --> H
  L -.->|403 terms_required| G
```

| Tap point | Needs | Exists today | New |
|---|---|---|---|
| ① Gate | the version id, the short text, the `/terms` route | the logging notice line under the search box | the panel, the `/terms` page, the stored acceptance in the browser |
| ② Mark | the accepted version | `PublicSearchRequest` = `query`, `kb`, `top_k`, `mode` (`additionalProperties: false`) | the body field `terms` |
| ③ API check | the accepted versions; the account record | the request schema check, the submit transaction, `health` | env `TERMS_VERSIONS`, `TERMS_REQUIRED`; error `terms_required` (403); the account record write inside the submit transaction; `terms_accepted` in the health answer |
| Account record | a key per account and version | the table `pdf-rag-jobs` (key `id`), owner key `u#<sub>` | item `terms#u#<sub>#<version>` = `{version, accepted_at}`, no TTL; `accepted_at` set once (`if_not_exists`) |
| ④ Evidence | the version in the job spec | `log_record` | the fields `terms` and `terms_source` (`request` or `account`) in each log record |

## 4. Web (worker B)

**The gate.** A panel takes the place of the search form until the caller has accepted. The
panel holds the short text (§2), a link to `/terms`, and one button, **Accept**.

- Before acceptance, the page has no search box and no Search button, so there is no
  disabled control that explains itself. The map still works: browsing the map is not a
  search.
- A link with `?q=` (a shared search) shows the gate first. After Accept, the search runs.
  No `POST /api/search` is sent before Accept (an e2e test proves it).
- Focus: the panel is a `<section>` with `aria-labelledby` on its heading. On load, focus
  stays at the top of the page as now. After Accept, focus moves to the search box. The
  button is a real `<button>`; Tab reaches the link and the button; Enter and Space work.
- `/terms` is a client route (the full text, a "Back to search" link). It is in the bundle,
  so there is no new origin and no CSP change.
- The logging notice line under the search box ("Anonymous searches are kept for 90 days;
  signed-in searches are kept with the account.") changes in the same release to: "All
  searches are logged and kept with no fixed deletion date. Terms of use" (a link to
  `/terms`). A unit test fails if any web text still says "90 days".
- llm-ui-smells check: no modal over the map, no badge, no icon, no eyebrow, plain words.
  The panel uses the existing notice and button styles.

**When the gate shows.**

| Caller | Gate shows when | After Accept |
|---|---|---|
| Anonymous | the browser has no stored acceptance of the current version | the browser stores it; each search carries `terms` |
| Signed in | the health answer has no `terms_accepted` of the current version, and the browser has no stored acceptance | the browser stores it; the next search carries `terms`; the API records the account acceptance with that search |
| Signed in, account already accepted | never (any browser) | — |

- While the health answer for a signed-in caller is loading, the page shows the search
  form only if the browser already has a stored acceptance; otherwise it waits for the
  answer (the status line already loads it on each page load).
- The browser store: `localStorage['pdf-rag.terms'] = 'terms-v1'`. If `localStorage` fails,
  the acceptance holds in memory for the tab.
- The web sends `terms` on every search when the browser has a stored acceptance, signed in
  or not. A signed-in caller with an account record and no browser store sends no `terms`;
  the API uses the account record.

**A 403 `terms_required`** (an old tab after a version change, a cleared store, or an
account record of an old version): the web removes the stored acceptance and shows the
gate again; the search runs after Accept.

## 5. The API (option b, rev 2)

### 5.1 The mark: a body field, not a header

The user asked for "a parameter as part of the request". Rev 2 puts it in the JSON body of
`POST /api/search`: `{"query": "...", "terms": "terms-v1"}`.

| | Body field `terms` (rev 2) | Header `X-Terms-Version` (rev 1) |
|---|---|---|
| Contract | one more property of `PublicSearchRequest`; the existing schema check (`additionalProperties: false`) validates it | a header parameter; a separate check |
| API callers | visible in the request body, as the other search settings | easy to miss |
| CloudFront | the body passes as now | forwarded too (`AllViewerExceptHostHeader`) |
| Deploy order | the API must accept the field before the web sends it (today an unknown field gives 400) | no order problem |

The body field is better: it is where a caller sets the other search settings, and the
existing schema check covers it. The deploy order (§6) handles the one cost.

### 5.2 The rule for each caller

| Caller | `terms` in the body | Account record | Result |
|---|---|---|---|
| Anonymous | a version in `TERMS_VERSIONS` | — | search runs; `terms_source = request` |
| Anonymous | absent or other | — | 403 `terms_required` |
| Signed in | a version in `TERMS_VERSIONS` | none or older | search runs; the account record is written in the same transaction; `terms_source = request` |
| Signed in | a version in `TERMS_VERSIONS` | current | search runs; record unchanged; `terms_source = request` |
| Signed in | absent | current | search runs; `terms = <record version>`, `terms_source = account` |
| Signed in | absent | none or older | 403 `terms_required` |
| Any | a version not in `TERMS_VERSIONS` | any | 403 `terms_required` |

So a signed-in caller whose account has accepted does **not** need the field on each
request: the API checks the account record. If the field is present, it is checked and
used. Anonymous callers need the field on every search: there is no per-network record
(rev 1 option c is out).

- A refusal: HTTP 403, `{"error": {"code": "terms_required", "message": "Accept the
  search terms first."}}`. The check runs before the quota, so a refusal uses no quota and
  makes no job.
- `TERMS_VERSIONS` (env, comma list): the versions that the API accepts; the first is the
  current one. `TERMS_REQUIRED` (env, `true`/`false`): refuse unmarked searches.
- Cost: one consistent `GetItem` of `terms#u#<sub>#<version>` per signed-in search and per signed-in
  health call. Anonymous calls read nothing new.

### 5.3 Where the account acceptance is stored (options)

| Option | Where | Who writes, how | How the web reads it | Cost, weak points |
|---|---|---|---|---|
| **S1 (recommended)** | item `terms#u#<sub>#<version>` in `pdf-rag-jobs` (`{version, accepted_at}`, no TTL; one per version, so an old acceptance is kept; `accepted_at` = the first time, `if_not_exists`) | the API, inside the submit transaction of the first marked search; refused search = nothing written | `GET /api/health` adds `terms_accepted` | no new route, no route-budget change, no new table; the Lambda role already writes the table |
| S2 | the same item | a new route `POST /api/terms` (accept without a search) | the same health field | a share of the route budget (Σ 38.6 ≤ 40, api-limits-v2), infra (C), contract; an acceptance can exist with no search |
| S3 | a Cognito custom attribute `custom:terms_version` | the Lambda (`AdminUpdateUserAttributes`) or the browser (needs the `aws.cognito.signin.user.admin` scope) | the ID token after a refresh | a user pool schema change (a custom attribute cannot be removed); the access token that the API reads does not carry custom attributes, so the API needs `AdminGetUser` per search; more IAM |

Recommendation: **S1**. The acceptance is recorded together with the first search that it
covers, in the same transaction, so an account record never exists without a gated
search, and a refused search leaves nothing. The Accept button itself writes only the
browser store; the account record follows with the next search. If the user wants the
account record at the moment of Accept, without a search, S2 does that at the cost of a
new route.

A version change: the account record of an older version does not count. The gate shows
again, and the next marked search updates the record.

### 5.4 Contract

`openapi/search-v1.yaml` draft 7: `terms` in `PublicSearchRequest` (pattern
`^terms-v[0-9]+$`); `terms_accepted` (string or null) in the broker health body; the error
code `terms_required` (403). `cloud/tools/build_schemas.py` regenerates
`request_schemas.json`.

## 6. Order of the deploys

The API must accept the field before the web sends it, and a web build that sends it must
be live before the API refuses searches without it:

0. Site bucket (infra `pdf-rag-site`, C): remove the S3 rule `anonymous-query-log-90d`
   (and its jest test). It must be live **before or with** step 3, so the page never says
   "no fixed deletion date" while a rule deletes records. The first anonymous records
   (site live 2026-12-16) would expire about 2027-03-16, so no record is lost if step 0 is
   live before then. The `log_key` docstring in `worker.py` changes with step 2.
1. API (cloud/ + infra `pdf-rag-api`): accept `terms`, the account record, the health
   field, `TERMS_REQUIRED=false`.
2. Home worker: `terms` and `terms_source` in the log record (a host step; the user's go).
3. Web tag: the gate, the field, the health read.
4. API: `TERMS_REQUIRED=true` (an infra deploy, aws-production).

Each step has a test before the next. After step 4, an old tab gets 403
`terms_required`; a reload loads the new web with the gate.

## 7. Tests

| Part | Tests |
|---|---|
| Web unit | the store (read, write, other version, no storage); `terms` in the search body; the gate rule table of §4 (anonymous, signed in with and without an account record); 403 `terms_required` clears the store |
| Web e2e (mocked, production CSP) | no `POST /api/search` before Accept; Accept → the search body has `terms`; a `?q=` link waits for Accept; a stored old version shows the gate; 403 shows the gate; signed in with `terms_accepted` → no gate in a fresh browser, search without `terms`; keyboard: Tab to Accept, Enter, focus in the search box; `/terms` renders; the map works before Accept; 0 CSP violations |
| Text | the version id in the full text equals `TERMS_VERSION`; no counts in the short text |
| cloud pytest | every row of the §5.2 table; a refused search writes nothing (no job, no quota, no account record); the account record is in the same transaction as the job; health `terms_accepted`; `log_record` has `terms` and `terms_source` |
| infra jest | the Lambda env has `TERMS_VERSIONS` and `TERMS_REQUIRED`; no new route (S1); the site bucket has no expiration rule on `log/` (step 0) |
| Contract | the fixtures test validates the new body field, health field and error body |
| Release | before step 3: the live site bucket lifecycle has no `anonymous-query-log-90d` rule (read-only check); the dist scan; live checks after steps 3 and 4: an unmarked anonymous search → 403; a marked one runs; the log record has `terms`; a signed-in account accepts once, then searches from a fresh browser with no gate |

## 8. Decisions

| # | Decision | Options | State |
|---|---|---|---|
| T1 | Name of the text | "Search terms" / "Terms of use" / "EULA" | **decided**: "Search terms" on the gate, "Terms of use" on `/terms` |
| T2 | The draft text (§2) | accept / change / lawyer review first | **decided** (2026-12-17): §2 with item 4 extended (models; who can read the log) |
| T3 | Retention of anonymous searches | keep the 90-day S3 rule / remove the rule | **decided: remove the rule**; no fixed deletion date for all searches (user, 2026-12-17: "Everything is unlimited retention") |
| T4 | Signed-in users | per browser / once per account | **decided: once per account** (user, rev 2) |
| T4a | Where the account acceptance is stored | S1 / S2 / S3 (§5.3) | **decided: S1** |
| T5 | Server side | (a) / (b) / (c) | **decided: (b)**, the mark in the request body (user, rev 2) |
| T6 | Gate form | a panel in place of the search form / a modal dialog | **decided**: the panel |
| T7 | Ask again | at each new version only / each day | **decided**: each new version only |

## 9. Owners and release

- Web (B): the gate, `/terms`, the field, the health read, the tests; a web tag (user's go,
  aws-production).
- API, worker, contract, infra env (the coordinator assigns: C for infra, B or C for
  `cloud/`): steps 1, 2 and 4. S1 adds no route, so the route budget does not change.
- No new origin, no CSP change, no dist-scan change. Commits carry no session line.
