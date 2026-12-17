# Search by page type (v1): parked for later

**Status (2026-12-16):** not started. Parked by the user to revisit later. No decision is
made yet. This note records the explanation and the open decisions, so the work can start
again from here.

Parent plan: [page-type-v1.md](page-type-v1.md) (§3.7 recall check, §5.3 Qdrant payload,
§7 search filter). Field v1 and its accuracy: [docs/runs/page-type/](../runs/page-type/README.md).

## 1. Summary

Today the page type is only in the map files (`pagetypes/`, `pagescores/`, `names.json`
under `map/g1/`). Only the browser reads them. To filter *search* by page type, Qdrant
itself must hold the type on every page point and every chunk point. That needs:

- a write to production Qdrant data on 3 collections (decision **D2**), and
- a per-type accuracy check (gate **G3**) that decides which types can be filters.

## 2. Where the type must go

New parts have the "new" label. Tap points (TAP) show where a decision attaches.

```mermaid
flowchart TD
    subgraph today["Today"]
        MF["map files on S3<br/>pagetypes/ pagescores/ names.json"] --> BR["browser (map only)"]
    end

    WEB["web search form<br/>page-type chips (new)"] -->|"page_types=[...] (new)"| SS["server-search<br/>contract draft 7 (new)"]
    SS -->|"filter: page_type in [...] (new)"| CH
    SS -->|"filter (new)"| PO
    SS -->|"filter (new)"| PG

    CH["dtic_archive<br/>text chunks, 2,012,201<br/>+ page_type (new): type of page_start"]
    PO["dtic_archive_pages_pooled<br/>NVMe, split-query prefetch, 934,834<br/>+ page_type (new)"]
    PG["dtic_archive_pages<br/>tank, rerank of the candidates<br/>+ page_type (new)"]

    PO --> PG
    CH --> FU["fusion (RRF)"]
    PG --> FU
    FU --> HI["hits + page_type, page_flags (new)"]

    ING["ingest: new page"] --> CL["classifier r2<br/>page vector + text features (new)"]
    CL -->|"type (new)"| PG
    CL -->|"type (new)"| PO
    CL -->|"type (new)"| CH

    TAP1(["TAP D2: payload write on 3 collections"]) -.-> CH
    TAP1 -.-> PO
    TAP1 -.-> PG
    TAP2(["TAP: without the field on the pooled collection,<br/>every filtered search falls back to the slow HDD path"]) -.-> PO
    TAP3(["TAP D2 / PT8: ingest typing"]) -.-> CL
    TAP4(["TAP G3: which types the chips offer"]) -.-> WEB
```

## 3. The parts

| Part | What it needs | Exists today? | Effort (estimate) |
|---|---|---|---|
| **D2: Qdrant payload** | `page_type` (keyword, indexed) and `page_flags` (keyword list, for example `equations`) on 3 collections: about 3.9 M points, about 3,900 batched calls of 1,000 ids. Disk writes only (`on_disk_payload` is true on all 3), no vector or HNSW rebuild. Test on a copy first. Rollback: payload delete of the 2 keys and a delete of the index | no; user decision | ~1 day + run time |
| Contract (`openapi/search-v1.yaml`, draft 7) | request `page_types: [...]`; hit `page_type`, `page_flags` | no | part of ~2 days |
| server-search + core | pass the filter; `match: {any: [...]}` in the `QdrantClient` filter builder; add the fields to `ColPaliPipeline.POOLED_PAYLOAD_FIELDS` (else no split query); the same filter in `ChunkPipeline` | no | part of ~2 days |
| Web | page-type chips on the search form (the same chips as the map); the type on each hit | the chips exist on the map | small |
| Ingest | a type for every new page: a Java port of the classifier, or a backfill job after each batch; write it to **both** page collections and the chunks | no | ~1 day |
| **G3: accuracy gate** | for each type offered as a filter: 30-page precision ≥ 0.85, and recall ≥ 0.90 (27 of 30, Wilson lower bound ≥ 0.75; method in page-type-v1.md §3.7). Latency on the rarest type (Qdrant can use a slower plain search for a small filter): p50 ≤ 2 s at top_k 100, split query still on | no | ~400 labels (~8 subagent batches) |

## 4. Why recall decides it

On the map, a wrong type only gives a dot the wrong colour. In search, a filter **silently
drops** every page with a wrong type. The user does not see the missing pages.

- Precision per type today: 0.67–0.92 (12-page samples per stratum, field v1).
- Recall per type: not measured yet.
- So some types can fail G3. Figure and code are the likely passes. Equations is a flag,
  not a type. Tables and references are uncertain.

## 5. Two search modes

| Mode | Behavior | Risk |
|---|---|---|
| **Only** (hard filter) | only pages of the chosen types | a misclassified page is gone |
| **Prefer** (boost) | all pages; the chosen types rank higher | no page is lost; weaker focus |

## 6. Open decisions for the user

| # | Decision | Options | Recommendation |
|---|---|---|---|
| 1 | **D2** | write the type into production Qdrant on the 3 collections (copy test first), or not | decide after G3, with the numbers |
| 2 | Mode | "only", "prefer", or both | not yet given |
| 3 | Types to offer | only those that pass G3 | not yet given |
| 4 | Ingest | Java port of the classifier, or a backfill job | not yet given |

Without D2, the hits can still show the type from a lookup file (page-type-v1.md §5.2,
option S2), but the filter stays map-only.

## 7. Recommended order when this restarts

1. Run G3 first. It is read only and costs only labels. It shows which types can be
   filters before any production write.
2. Decide D2 with the G3 numbers.
3. Then the contract, server-search/core, web, and ingest work (§3).

## 8. Change to the parent plan

Plan §5.3 stores the flags as one integer, `page_type_bits`. Qdrant cannot filter on single
bits. For search, use a keyword list `page_flags` (for example `["equations", "tables"]`)
instead. Update page-type-v1.md §5.3 and §7 when the work restarts.
