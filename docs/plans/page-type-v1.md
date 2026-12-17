# Plan: a page-type field for each page (draft 1)

Date: 2026-12-16. Status: **plan for the user's review. No code, no host change.**
Input: run doc [`docs/runs/corpus-map-labels/README.md`](../runs/corpus-map-labels/README.md)
(step 1, g1), §8 (the user's decision). Related: [corpus-map-heatmap-v1.md](corpus-map-heatmap-v1.md)
(M1–M7), [public-search-v2.md](public-search-v2.md), `openapi/search-v1.yaml` (draft 6).

## 1. Goal and decisions so far

Step 1 found that 14 of the 40 g1 regions (42.9 % of the pages) are grouped by page type
(forms, plots, code, tables, ...). The user decided (2026-12-16):

- The page-type regions stay on the map. They are not dimmed and not hidden. Plots,
  circuit diagrams and tables are often the pages that the visual index finds.
- The page type becomes a **field of each page**, not only a region name.

| Use | What | Where in this plan |
|---|---|---|
| U1 | Region names on the visual map = the page-type category (page-type regions) | §6.1 |
| U2 | Inside a page-type region, topic names = the subject, shown at zoom (the 176,605 pages, 18.9 %, in subject topics inside page-type regions) | §6.2 |
| U3 | Page type as a filter on the map, later in search | §6.3, §7 |
| U4 | The subject view (a second map from the text vectors) keeps the page type as a mark on each page | §8 |

```mermaid
flowchart LR
  subgraph IN["inputs (read only)"]
    CH["chunk text per page<br/>(chunks.jsonl, 2,012,201 chunks)"]
    PL["page payload<br/>text_quality, page_image_size_bytes,<br/>page_width, page_height"]
    VC["visual clusters of g1<br/>(topic class, region category, step 1)"]
    SV["page summary vector<br/>(320-dim, export)"]
  end
  CH --> F["features per page (§3.2)"]
  PL --> F
  VC --> F
  SV -- "visual classifier (§3.4, PT9)" --> F
  F --> R["rules (§3.3)"]
  R --> PT["page_type u16<br/>primary type + flags (§4)"]
  PT --> MAP["TAP U1–U3: map add-on files<br/>pagetypes/ + pagescores/ + names.json (§5.1, §6)"]
  PT -. "decision D2" .-> QD["TAP U3 search: Qdrant payload<br/>page_type (§5.3, §7)"]
  PT --> SUB["TAP U4: subject view mark (§8)"]
  MAP --> WEB["web map"]
  QD --> SS["server-search filter"]
```

## 2. The category list

> **As decided after G1 (2026-12-16, run doc `docs/runs/page-type/README.md`):** the
> published field v1 has 7 primary types: 1 subject text, 2 forms / front matter,
> 3 references, 4 code, 5 tables, 6 figure (plots, circuits/diagrams, photos), 7 blank;
> 0 unknown.
>
> - "Equations" is a flag (bit 11), not a primary type.
> - "OCR noise" is the flag "bad text layer" (bit 15).
> - "Mixed" is not a type: a page with several types carries flags.
> - The type comes from a classifier trained on labeled pages (model r2), not from the
>   rules of §3.3.
> - The 12 score bytes keep the fine classes.
>
> The rest of this section is the first draft.

One primary type per page (4 bits) plus a flag for each type that the rules also find on
the page (12 bits). Together they are one `u16`.

| Code | Primary type | Typical page | Main signal |
|---:|---|---|---|
| 0 | unknown | not classified (no rule fires and no visual signal) | none |
| 1 | subject text | body text: prose about a subject | text, no type rule fires |
| 2 | forms | report documentation page (SF 298, DD 1473), distribution statement, notices, distribution and mailing lists, DTIC/DDC cover | text |
| 3 | front matter | title and approval pages, contents, lists of figures and tables, acknowledgments, abstract page of a thesis | text |
| 4 | references | reference lists, bibliographies, URL lists | text |
| 5 | code | program listings (Fortran, C, Ada, VHDL, Lisp, shell) | text |
| 6 | equations | pages that are mostly mathematics | text |
| 7 | tables | numeric tables, data listings | text |
| 8 | plots | x-y plots, curves, histograms with a caption | low text + visual |
| 9 | circuits / diagrams | schematics, block and timing diagrams | low text + visual |
| 10 | photos / figures | photographs, micrographs, scanned images | low text + visual |
| 11 | blank | empty pages, "this page intentionally left blank" | low text + small image |
| 12 | OCR noise | scanned pages with a bad text layer | text (noise ratio) |
| 13 | mixed | two or more types with near scores, no clear primary | scores |

Flags: bit $k + 3$ is set for each type code $k$ in 2–12 whose rule score is above its
flag threshold (11 flags, bits 5–15). A page can be "subject text" with the flag "equations",
or "plots" with the flag "tables". Code 13 is used only when the top two scores are within
a margin (§3.3).

$$
\text{page\_type} = \underbrace{t}_{\text{bits 0–3}} \;+\; \sum_{k \in F} 2^{\,k+3},
\qquad t \in \{0,\dots,13\},\; F \subseteq \{2,\dots,12\}
$$

## 3. How each page gets its type

### 3.1 Coverage

| Page group | Pages (g1) | How it is classified |
|---|---:|---|
| with chunk text, `text_quality` 1 or 2 | ≈ 788,000 | text rules (§3.3 A) |
| `text_quality` 0 (no usable text layer) | 146,707 (15.7 %) | low-text rules (§3.3 B) |
| inside no chunk at all | 137,175 (14.7 %) | low-text rules (§3.3 B) |

The two low-text groups overlap mostly (`text_quality` is set at ingest from the character
count; the chunk count comes from the chunker). The rules use both.

**Estimate of type 0 unknown (from the step-1 data, before PT9).** Step 1 counted 251,186
low-text pages (26.9 %, fewer than 200 characters of chunk text start on the page; this
count is high because a chunk that spans pages counts only on its first page). Of these:

| Low-text pages by visual signal (rule B, §3.3) | Pages | % of all pages |
|---|---:|---:|
| in a page-type topic (the topic category gives the type) | 41,820 | 4.5 |
| in a subject or mixed topic inside a page-type region (the region category gives the type) | 105,438 | 11.3 |
| in a subject or mixed topic inside a subject or mixed region (no visual signal) | 103,928 | 11.1 |

So 41 % of the low-text pages have no visual signal. With the real low-text set of about
146,707 pages (`text_quality` 0), this gives about 60,000 pages (6.5 %). The blank rule
removes the blank pages among them; the share of blank pages there is not known. The
estimate is 6–11 % unknown: **above the 5 % mark of G1**. These pages are the plots,
photos and diagrams inside subject regions (largest in regions 23, 4, 14, 39, 37), the
pages that the visual index finds and the user wants typed. So the plan does not raise the
mark: **PT9 (the visual classifier, §3.4) is a normal step**, before G1 (§10).

### 3.2 Features per page

| Feature | Source | Cost |
|---|---|---|
| chars, words | chunk text of the page (chunks that start on the page, plus a share of chunks that span it) | stream of chunks.jsonl, ≈ 40 s (step 1) |
| digit ratio, symbol ratio, line-length statistics | chunk text | same stream |
| code-token rate (`begin end int return printf goto ; { }` ...) | chunk text, word lists of step 1 `classify.py` + punctuation | same stream |
| reference rate (`vol.`, `pp.`, `et al.`, `(19xx)`, journal words, URLs) | chunk text | same stream |
| form phrases ("REPORT DOCUMENTATION PAGE", "DD FORM 1473", "Approved for public release", "DISTRIBUTION STATEMENT", "ATTN") | chunk text | same stream |
| front-matter phrases (dot leaders `....` + page numbers, "TABLE OF CONTENTS", "ACKNOWLEDGMENTS", "intentionally left blank") | chunk text | same stream |
| math rate (`= + − ∫ ∑`, Greek letters, "Eq.") | chunk text | same stream |
| noise rate: share of tokens not in a corpus vocabulary of the 50,000 most frequent words | chunk text | same stream |
| `text_quality`, `page_image_size_bytes`, `page_width`, `page_height` | page payload in Qdrant (scroll with the read-only key, payload only) | one scroll; less than the 80 min of the M1 export, which also read the vectors (to be measured) |
| topic class and region category | step 1 (`topics-g1.tsv`, `final.py`) | none |

### 3.3 Rules

```mermaid
flowchart TD
  S([page]) --> Q{"chars ≥ 200<br/>and text_quality ≥ 1?"}
  Q -- yes --> A["A: text rules<br/>score s_k for k = forms … OCR noise"]
  A --> M{"max s_k ≥ τ_k?"}
  M -- no --> T1["1 subject text"]
  M -- yes --> G{"top two within margin δ?"}
  G -- yes --> T13["13 mixed"]
  G -- no --> TK["primary = argmax s_k"]
  Q -- no --> B["B: low-text rules"]
  B --> BL{"image bytes per pixel < β<br/>and chars < 40?"}
  BL -- yes --> T11["11 blank"]
  BL -- no --> V{"visual signal:<br/>topic / region category,<br/>else classifier (§3.4)"}
  V -- plots --> T8["8 plots"]
  V -- circuits --> T9["9 circuits / diagrams"]
  V -- photos --> T10["10 photos / figures"]
  V -- "none" --> T0["0 unknown"]
  TK --> FL["flags: every k with s_k ≥ φ_k"]
  T1 --> FL
  T13 --> FL
```

- **A, text rules.** Each type $k$ gets a score $s_k \in [0, 1]$ from its features (for
  example, code: the share of lines with code tokens). The thresholds $\tau_k$ (primary),
  $\varphi_k < \tau_k$ (flag) and the margin $\delta$ are set on the labeled sample (§3.5).
  The forms and front-matter phrases are strong: one hit of a full phrase gives
  $s_k \ge \tau_k$.
- **B, low-text rules.** The page has little or no text, so the text cannot tell a plot from
  a photo.
  - Blank: a small PNG for the page size (a near-white page compresses well). The bytes per
    pixel $\beta$ come from the sample: the step-1 blank pages had 13–14 KB images at
    800 px, against 100–280 KB for figures.
  - Else the visual signal: the category of the page's visual topic when it is a
    page-type topic (any category: a Fortran listing without a text layer gets "code",
    as seen in step 1), else the final category of the region when it is a page-type
    region. Else the visual classifier (§3.4). If none applies, the type is 0 unknown.
- A short caption ("Figure 12. ...") on a low-text page does not make it subject text. The
  caption words go to the flags only.

### 3.4 A visual classifier for low-text pages (PT9, a normal step: see §3.1)

A linear classifier (logistic regression) on the 320-dim page summary vectors (M1, already
exported per generation). It is trained on pages with high-confidence rule labels plus the
hand-labeled sample. It needs no GPU and reads no images. It gives a type to the low-text
pages from what the visual model "sees", mainly the 6–11 % that have no other visual signal
(§3.1). It runs in PT9, before the sample of PT2 is labeled, so G1 measures it.

### 3.5 Check method: a labeled sample

- **Sample.** 200 pages, seed fixed:
  - 156 pages stratified by the predicted primary type (12 for each of the 13 types 1–13;
    all pages of a type when it has fewer than 12);
  - 44 pages uniform at random over all pages (to estimate the primary-type accuracy and
    the share of unknown). 44 pages cannot measure the recall of each type: code is
    2.1 % of the pages, so 44 pages hold about 1 code page. The recall of a type is
    measured in G3, only for the types offered as a search filter (§3.7).
- **Labels.** Claude labels each page from its page image (read with `sudo cat`, as in
  step 1) with the §2 list. The user checks 50 of them (25 random, 25 that Claude marks as
  unsure). The agreement of Claude and the user on those 50 is reported (Cohen's $\kappa$).
- **How the user checks.** A local HTML contact sheet (one file in the scratchpad, not
  published): for each of the 50 pages, the page image, the file and page number,
  Claude's label, and a field for the user's label. A button saves the labels as JSON,
  which goes into the run doc.
- **Metrics.** For each type $k$, with TP, FP and FN on the sample:

$$
P_k = \frac{TP_k}{TP_k + FP_k}, \qquad R_k = \frac{TP_k}{TP_k + FN_k}
$$

  The 95 % interval of a precision measured on $n$ pages is the Wilson interval:

$$
\frac{\hat p + \frac{z^2}{2n} \pm z\sqrt{\frac{\hat p(1-\hat p)}{n} + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}},
\qquad z = 1.96
$$

  With 12 pages per type the interval is wide: $\hat p = 0.9$, $n = 12$ gives
  $[0.63, 0.98]$. With 30 pages, $[0.74, 0.97]$. For the accuracy on the 44 random pages,
  $\hat p = 0.8$ gives $[0.66, 0.89]$. So the 200-page sample decides go or no-go for the
  rules as a whole. Before a type is offered as a **search** filter (§7), its stratum
  grows to 30 pages.

### 3.7 Recall check for a search-filter type (G3)

A page that the filter misses is silently gone from the filtered results. So each type
$k$ offered as a search filter gets a recall check of the **classifier** (G3's ANN recall
check does not measure it).

- The filter matches a page when its primary type is $k$ **or** its flag $k$ is set.
- Candidate pool for $k$: the pages of the topics and regions with category $k$ (step 1),
  plus the pages predicted "subject text" or "mixed" with the flag $k$, plus the pages
  with $\varphi_k / 2 \le s_k < \varphi_k$ (just below the flag threshold).
- Draw from the pool until 30 pages are labeled $k$ by hand (Claude labels, as in §3.5).
  The recall is the share of these 30 that the filter matches.
- Pass: $R_k \ge 0.90$ (27 of 30), Wilson lower bound $\ge 0.75$.
- Limit: true $k$ pages outside the pool are not counted, so $R_k$ is an upper bound. The
  44 random pages of G1 give a rough check of the pages outside all pools.

### 3.6 Expected accuracy (estimates, to be measured)

| Type group | Expected precision | Reason |
|---|---|---|
| forms, front matter, references, code | 0.90–0.97 | strong and distinctive words; step 1 topic labels were clean |
| blank | ≥ 0.95 | image size + no text |
| tables, equations, OCR noise | 0.75–0.90 | overlap: numeric tables vs OCR noise, math vs tables |
| subject text | ≥ 0.90 | the default for text pages; errors are missed types |
| plots, circuits, photos (low text) | 0.60–0.80 | only the visual cluster tells them apart; better with §3.4 |
| mixed | not a target | a page in "mixed" is not an error |

These numbers are estimates from step 1, not measurements. G1 (§11) sets the pass marks.

## 4. Field format

`page_type` is a `u16` per page (§2): bits 0–3 the primary type, bits 5–15 the flags, bit 4
reserved (0). The type list has a version: `page_type_version = 1`. A change of the list or
of the rules makes a new version.

Where the version is stored:

- The CMPT header holds only the **format** version (the record layout).
- The **type-list** version is in `names.json` (`page_type_version`) and in the
  `relations.json` entry of the `pagetypes` kind (field `type_version`). Both must be the
  same.
- In Qdrant (S3), the collection gets no metadata field. The version is in the run doc of
  the payload write, and `page_type_bits` is written only for version 1.
- A reader (web, mapbuild, server-search) refuses a type-list version it does not know: the
  web then shows no page-type names, filter or marks, and logs the version.

## 5. Where the field is stored

### 5.1 Option S1: map add-on files per generation (recommended first)

- **What.** A new file kind `pagetypes` (format CMPT v1):
  - a 16-byte header (magic `CMPT`, u16 version 1, u16 record size 2, u32 first, u32 count);
  - a `u16` per page in page-index order (the order of `pages/` and of the tile records);
  - shards of 65,536 pages.
  - Size: $934{,}834 \times 2 = 1{,}869{,}668$ B (1.9 MB) before gzip.
- **Names.** A second new kind `names` (`names.json`, `cmnames` v1), with:
  - the region names and categories;
  - the topic subject terms (§6.2);
  - the type list with version and colors;
  - the order of the score bytes of `pagescores` (below);
  - the counts per type.
- **Scores (display only).** A third new kind `pagescores` (format CMPS v1). The user wants
  to see the per-type scores $s_k$ of a page.
  - a 16-byte header (magic `CMPS`, u16 version 1, u16 record size 12, u32 first, u32 count);
  - 12 × `u8` per page in page-index order: one byte for each scored type $k = 2 \dots 12$
    (11 types) plus one for subject text, in the fixed order that `names.json` lists;
  - the value is $\operatorname{round}(255 \cdot s_k)$. `u8`, not `f16`: the scores are
    for display (and for a later threshold slider), and 1/255 steps are enough for that;
  - shards of 65,536 pages, as CMPT;
  - Size: $934{,}834 \times 12 = 11{,}218{,}008$ B (11.2 MB) before gzip.
  - The same `pagetype` step (PT1) writes the scores with the types, so both have the same
    `page_type_version`. The `relations.json` entry of `pagescores` carries `type_version`
    too, and the version check of §4 applies to it.
- **Publish.** The three kinds are listed in `relations.json`, which is the mutable manifest
  for files added to a generation after its build (M7 precedent, m7.py:563-611).
  `meta.json` and the other g1 files do not change, so g1 stays immutable. The next
  generation writes the three kinds in its normal build.
- **Effect.** Map only. No change to Qdrant, to search or to server-search.
- **Why not the reserved `u16` in the tile records.** The reserved `u16` in the tile, position
  and docpath records could hold the field. But it needs a full rebuild of `tiles/` into a
  new generation, and the readers do not check reserved bytes (an old reader would show
  wrong data without an error). Keep it free; maybe later, with a format version bump.

### 5.2 Option S2: a lookup file for server-search

A file `pagetypes.bin` keyed like `lookup.bin` (key V16 → `u16`), read by
`MapLookupHolder` next to `lookup.bin`. server-search can then:
- add `page_type` to each hit (cheap, no Qdrant change);
- post-filter hits by type. Post-filtering loses recall: a filter on a rare type
  (for example code, 2.1 % of pages) needs about $1/0.021 \approx 48\times$ more candidates
  for the same `top_k`. So S2 is for the hit field, not for the search filter.

### 5.3 Option S3: a Qdrant payload field (production data change: decision D2)

- **What.** The keyword field `page_type` (primary type as a string, for example `"code"`)
  and the integer field `page_type_bits` (the `u16`), with a keyword payload index on
  `page_type`.
- **Collections:**

| Collection | Instance | Points | Why |
|---|---|---:|---|
| `dtic_archive_pages` | main (tank) | 934,834 | visual pipeline filter |
| `dtic_archive_pages_pooled` | qdrant-pooled (NVMe) | 934,834 | the split query runs only when every filter key is in `POOLED_PAYLOAD_FIELDS` (ColPaliPipeline.java:132); without the field there, every filtered search takes the slow single-instance HDD path |
| `dtic_archive` (chunks) | main (tank) | 2,012,201 | the same filter goes to the text pipeline (ChunkPipeline.java:198); a chunk gets the type of its `page_start` |

- **Cost.**
  - `POST /collections/<c>/points/payload` with lists of ids grouped by value, 1,000 ids
    per call: ≈ 935 + 935 + 2,013 calls.
  - The payload is on disk: `on_disk_payload` is true on all three collections (read
    2026-12-16 from the collection config: `dtic_archive`, `dtic_archive_pages`,
    `dtic_archive_pages_pooled`). Each call writes payload storage and the WAL (on `tank`
    for the main instance, on the NVMe mirror for the pooled one). No vector or HNSW
    rebuild.
  - The keyword index: one entry per point. Estimate: of the order of 10 MB of RAM per
    pages collection, to be measured on a copy.
  - Time: to be measured on a copy first. While it runs, searches stay up, at a higher
    latency.
- **Rollback.** `POST /collections/<c>/points/payload/delete` of the two keys, and a delete
  of the index.
- **Ingest.** New pages get no type unless the ingest sets it. Choose one:
  - a port of the rules to Java in `ColPaliPipeline` (the text is already there, next to
    `TextLayerProbe`);
  - a backfill job after each ingest batch.

  Either way, the type goes to **both** page collections: the main one and the pooled one
  (the `INGEST_COLPALI_POOLED_WRITE` dual-write path, `toPooledPoints`). If the pooled copy
  lacks the key, a new page drops out of a filtered split query. The chunks of the page get
  the type of their `page_start`.
- **Decision.** This is a production data change on three collections. It is a
  **separate user decision (D2)**, after G1 and after the map uses the field.

## 6. Map changes (U1–U3)

### 6.1 Region names (U1)

- Each region gets a name in `names.json`. For a page-type region (final class of
  step 1), the name is the category ("code", "plots", ...). For a subject region, the name
  is its first 3 subject terms (label without page-type words).
- Today the map draws no region or topic text (MapView.tsx: only the mark numbers have a
  `TextLayer`). New: a `TextLayer` of region names at the region centers for zoom < 2.
  `names.json` holds the centers: the mean of the topic centers, weighted by size.

### 6.2 Topic names at zoom (U2)

- **mapbuild.** A second label pass, `labels(..., stop=PAGE_TYPE_WORDS)`. Its stop list is
  the sklearn English list plus the step-1 word lists and the OCR-noise pattern. For each
  topic, this pass gives the subject terms without the page-type words. Example: a code
  topic can show "kalman filter tracking" in place of "print end int". The pass stores the
  terms in `names.json` as `topics[].subject_terms`. If fewer than 3 subject terms are
  left, the topic keeps only its page-type name.
- **web.**
  - `topicLabel()` (data.ts:158-165) shows "subject terms · page type" when `names.json`
    is present, and the old terms when it is not.
  - A topic `TextLayer` at the topic centers for zoom ≥ 2 (`TOPIC_ZOOM`, MapView.tsx:47).
  - The hover label and the selection card ("Topic: …", MapPane.tsx:319) use the same
    function.

### 6.3 Page-type filter on the map (U3)

- **web.**
  - A new panel section "Page type" with one chip per type and the page count.
  - URL state `pt=<codes>` (comma list), the same pattern as `tq`/`treg` (topicFilter.ts).
  - The filter is client-side, like the topic filter: `dotColors` and `dotRadii`
    (colors.ts:37-56) read the page type by the tile record's page index from the
    `pagetypes` shards. A page that fails the filter is drawn faint (the same alpha as the
    topic filter). It is not removed, so the user sees where the type sits on the map.
- **Data load.** The shards are loaded lazily, not with the tiles. A tile holds records
  from all over the page index (the index is in Hilbert order, the tiles cut space), so
  loading "the shard of the tile" would load about all 15 shards at the first view.
  The web loads:
  - all shards (1.9 MB before gzip) only when `pt=` is set or the "Page type" panel opens;
  - one shard for a selection card (the page type of one page).
  The first view of the map loads no shard. This protects G2.

### 6.3a Scores on the selection card

- **web.** The selection card of a page shows its scores $s_k$ as a small bar list: one bar
  per scored type (the 12 bytes of CMPS, divided by 255), in the `names.json` order, with
  the primary type and the flags marked. Example: "code 0.91 ▮▮▮▮▮▮▮▮▮, tables 0.40 ▮▮▮▮".
- **Data load.** Only the one CMPS shard of the selected page loads, at selection
  (≤ 65,536 × 12 B = 786 KB before gzip). The scores do not load at the first view or for
  the filter (the filter reads only CMPT).

### 6.4 Changes per file

| Component | File | Change |
|---|---|---|
| mapbuild | `export_pages.py` | optional extra payload fields `text_quality`, `page_image_size_bytes`, `page_width`, `page_height` → `pageinfo` file in the export |
| mapbuild | new `pagetype.py` | features (§3.2), rules (§3.3), `page_type` and the 12 scores per export row; word lists from step-1 `classify.py` |
| mapbuild | `steps.py` | step `pagetype` (run dir → `pagetype.u16`, `pagescores.u8`); `labels()` gets the `stop` argument (§6.2); `assemble()` writes `pagetypes/`, `pagescores/` and `names.json` for new generations |
| mapbuild | `formats.py` | encode/decode CMPT v1 and CMPS v1 |
| mapbuild | `m7.py` | add-on writer for an existing generation: `pagetypes/` + `pagescores/` + `names.json`, then the `relations.json` entries (kinds `pagetypes`, `pagescores`, `names`) |
| mapbuild | `cli.py` | subcommands `pagetype`, `pagetype-publish` |
| mapbuild | `tests/test_formats.py`, `tests/test_m7.py`, `tests/test_pipeline.py` | CMPT and CMPS round trip, golden vectors, rule tests on fixed texts |
| web | `src/map/m7formats.ts` | `PageTypeShard` and `PageScoreShard` decoders (version and record size checked) |
| web | `src/map/data.ts` | `KNOWN` kinds + `pagetypes`, `pagescores`, `names`; lazy shard load (CMPT only when `pt=` is set, the panel opens, or for one selection card; CMPS only for one selection card; §6.3, §6.3a); type-list version check (§4); `topicLabel()` |
| web | `src/map/MapView.tsx` | region `TextLayer` (zoom < 2), topic `TextLayer` (zoom ≥ 2), page-type alpha in `renderSubLayers` updateTriggers |
| web | `src/map/colors.ts` | page-type filter in `dotColors` / `dotRadii` |
| web | new `src/map/pageTypeFilter.ts` + panel in `TopicsPanel.tsx` | chips, URL `pt=` |
| web | `src/map/selection.ts`, `MapPane.tsx` | page type and the score bar list on the selection card (§6.3a) |
| web | `tests/m7Formats.test.ts`, new `tests/pageTypeFilter.test.ts`, `e2e/mocked.spec.ts`, `e2e/fixtures/map/t0` | golden CMPT and CMPS, filter, names at zoom, score bars on the card (one CMPS shard fetched at selection, none at the first view); t0 gets `pagetypes/` + `pagescores/` + `names.json` |
| infra | `infra/README.md` (publish) | the add-on files go to S3 `map/<gen>/` with `relations.json` (no-cache) |

## 7. Search filter (later: decision D2)

Parked 2026-12-16 for a later revisit: the explanation, the open decisions and the
recommended order are in [page-type-search-v1.md](page-type-search-v1.md).

| Component | Change |
|---|---|
| `openapi/search-v1.yaml` | **draft 7**: `info.version: 1.0.0-draft.7` + a "Draft 7" paragraph (and fix the stale "DRAFT 2" on line 7). `PublicSearchRequest` and `SearchRequest` get the optional `page_types: [enum]` (the §2 names, `minItems 1`, `maxItems 13`, unique). `Hit` gets `page_type` (string) and `page_type_flags` (array of strings). |
| server-search | `SearchRequestBody` + validation; `PublicSearchService` passes the filter (today `filter = null`, line 97). `PublicHitMapper` sets `page_type` (from the S3 payload, or from S2 before D2). |
| core | `QdrantClient` filter builder: today a flat map becomes `must[{key, match:{value}}]` (QdrantClient.java:868-876). New: `match: {any: [...]}` for a list. `ColPaliPipeline.POOLED_PAYLOAD_FIELDS` + `page_type` (else the filter forces the HDD path). `ChunkPipeline`: the same filter on chunks. |
| tests | `ContractTest`, `RouteListTest`, cloud `tools/build_schemas.py` → `request_schemas.json` (test_schema.py fails on drift), `npm run gen:api`, web `e2e/fixtures.test.ts` |
| web | the search form gets the page-type chips; hits show the type |

Without S3 (decision D2 = no), the hits can still show the type (S2), but the filter stays
map-only.

## 8. Fit with the subject view (U4)

The subject view is a second map built from the text vectors (bge, 384-dim): one point per
page, the mean of the chunk vectors of the page. It does not replace the visual map.

- The page-type field comes from the same `pagetype` step, keyed by the page key. The
  subject map has its own page index, so its assemble writes its own `pagetypes/` shards
  in its order. The type list and `names.json` types are the same.
- On the subject map, the type is a mark on each dot (a color channel or a ring), and the
  `pt=` filter works the same way. A subject cluster that holds "plots" and "subject text"
  pages of one subject shows both.
- Pages with no text (14.7 %) have no text vector. Proposal: they are not points on the
  subject map; the document's other pages carry them (the selection card lists "n pages
  without text: plots 3, photos 2"). This is a decision for the subject-view plan.

## 9. Effort

| Step | Content | Effort |
|---|---|---|
| PT1 | features + rules, a run over g1 on the host (read only, memory limit), the distribution per type; the same run keeps the 12 scores per page | 1 day |
| PT2 | labeled sample (200 pages), metrics, gate G1, rule fixes | 1 day |
| PT2b | names preview: the subject-term labels pass (§6.2) on g1; the 40 region names and about 20 topic names (the step-1 examples "end, file, int, begin" and "york, mcgraw-hill, monterey, vol" among them) in a run doc for the user, before any web work | 0.5 day |
| PT3 | mapbuild: CMPT, CMPS, names.json, the subject-term labels, add-on writer, tests | 1.5 days (CMPS is a small part) |
| PT4 | publish the add-on files for g1 (host write `/tank/map/g1/` add-ons + `relations.json`; S3 upload) | 0.5 day |
| PT5 | web: names at zoom, page-type filter, score bars on the selection card, tests, e2e | 2 days (the score card is a small part) |
| PT6 | **D2**: test on a copy, then the payload on the three collections, `POOLED_PAYLOAD_FIELDS`, filter builder | 1 day + the run time |
| PT7 | server-search + openapi draft 7 + cloud schema + web search chips | 2 days |
| PT8 | ingest: the type for new pages (Java rules or backfill job) | 1 day |
| PT9 | the visual classifier for low-text pages (§3.4); runs before the PT2 labels | 1–2 days |

Total: PT1–PT9 = 11.5–12.5 days (PT6 plus the run time of the payload write).

## 10. Order

```mermaid
flowchart LR
  PT1 --> PT9 --> PT2 --> G1{G1}
  G1 -- "fail: rule fixes" --> PT1
  G1 -- pass --> PT2b --> N{"user OK<br/>on the names"}
  N -- "no: label fixes" --> PT2b
  N -- yes --> PT3 --> PT4 --> PT5 --> G2{G2}
  G2 -- pass --> D2{"D2: user decision<br/>Qdrant payload"}
  D2 -- yes --> PT6 --> PT7 --> PT8 --> G3{G3}
  D2 -- no --> S2["hit field only (S2)"]
```

## 11. Gates

| Gate | When | Pass |
|---|---|---|
| G1 rules | after PT2 (with PT9) | precision over the 200 pages ≥ 0.85; each of forms, front matter, references, code, blank ≥ 11/12 (10/12 = 0.83 fails); primary-type accuracy on the 44 random pages ≥ 0.80 (interval about [0.66, 0.89] at 0.80); unknown ≤ 5 % of all pages (needs PT9, §3.1); κ (Claude vs user, 50 pages) ≥ 0.7 |
| G1b names | after PT2b | the user accepts the 40 region names and the sample of topic names |
| G2 map | after PT5 | the full map loads with the add-ons in ≤ +10 % of today's load time; the score bars do not change the load time (no CMPS fetch at the first view or for the filter, checked in e2e); filter, names and score card in e2e; the user checks the names at zoom on 10 regions |
| G3 search | after PT8 | for each type offered as a filter: precision on 30 pages ≥ 0.85 (Wilson lower bound ≥ 0.70) and classifier recall $R_k \ge 0.90$ on 30 pages (§3.7). Latency and ANN recall measured on the **rarest** type offered (Qdrant can choose a plain, non-HNSW search for a filter that matches few points, so an average type hides the worst case), and on the most common one: the filtered visual search stays on the split path (`split_query` "on"), p50 ≤ 2 s at top_k 100; recall of the filtered search vs an exact filtered reference ≥ 0.95 |

## 12. Risks

| Risk | Effect | Mitigation |
|---|---|---|
| The rules fit g1 and fail on new documents | wrong types after ingest | version the rules; G1 sample from all pages; re-check on each new generation |
| A page holds several types | one primary type is too coarse | flags (§2); `mixed` |
| Tables vs OCR noise, math vs tables | low precision for these types | flags; G1 per type; offer only types that pass G3 as search filters |
| Low-text pages in subject topics | plots/photos/circuits not told apart | type 0 unknown, then §3.4 |
| The add-ons change a published generation | a reader sees g1 with or without the add-ons | `relations.json` is already mutable and no-cache; the web treats missing kinds as absent (M7 precedent) |
| A payload write on production (D2) | slower searches during the write; a fault leaves part of the points without the field | test on a copy first; batches of 1,000; a count per value after the run; rollback = payload delete |
| A rare type as a filter | Qdrant chooses a plain (non-HNSW) search for a low-cardinality filter; latency differs from the average type | G3 measures the rarest type offered |
| A filter key that is not in the pooled collection | every filtered search on the HDD path (seconds when cold) | `page_type` in the pooled collection and in `POOLED_PAYLOAD_FIELDS` in the same change |

## 13. Decisions for the user

| ID | Decision | Proposal |
|---|---|---|
| D1 | the category list (§2) and the 16-bit format | as in §2 |
| D2 | the Qdrant payload field on three collections (§5.3) | after G1 and G2, as a separate go |
| D3 | who labels the sample | Claude labels 200; the user checks 50 in a local HTML contact sheet (page image, Claude's label, a field for the user's label; §3.5) |
| D4 | pages without text on the subject map (§8) | not points; carried by their document |
