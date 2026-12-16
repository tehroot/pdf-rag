# Run doc: corpus-map labels, step 1 (page type or subject, measured on g1)

Date: 2026-12-16. Requested by the user through the coordinator ("Lets go with step 1").
Generation: **g1** (`/tank/map/current` = `g1`), build run `/tank/map/work/g1/gpu`.

## What and why

The user sees region labels on the corpus map that name the page type, not the subject.
Examples: "end, file, int, begin, return, print" (code listings) and "vol, ieee, york, phys,
proceedings" (reference lists). Step 1 measures how much of the map this affects. It does
not change the map.

- (a) All 40 regions: id, the 10 label terms, the page count, the % of 934,834 pages.
- (b) A class for each region and each topic: page-type, mixed or subject, with written rules.
- (c) Totals: pages in page-type regions, and pages in page-type topics in other regions.
- (d) For each page-type region, 5 sample pages (file and page number) to open and check.

## Effect on data and on the host

None. Step 1 is read only.

- No change to `/tank/map` (no write to `current`, `g1` or `work`), to Qdrant or to `tank`.
- Copied to the Mac (scratchpad): `g1/meta.json`, `work/g1/gpu/cluster.npz` and
  `labels.json`, the export files `doc.u128`, `pageno.u32`, `docs.jsonl`. The sha256 of
  `meta.json` and `cluster.npz` matched on both sides.
- Two Python jobs ran on the host as the user, with `ulimit -v` (2 GB and 4 GB), `nice 19`
  and `ionice -c3`. They streamed `work/g1/chunks/chunks.jsonl` (1.5 GB) and printed to
  stdout. The first job used two small files in `/tmp` (the key list and the script). The
  job deleted them at the end. The second job got its script on stdin and wrote no file.
  `ulimit -v` replaces `systemd-run -p MemoryMax`: it needs no sudo and makes no unit.
- Six page images were read with `sudo cat` to stdout (the image store is root only).

## 1. Where the labels come from

```mermaid
flowchart LR
  P["page: pooled_rows (32 x 320)"] --> S["summary: mean, L2-normalized (M1)"]
  S --> K1["k-means: 967 topics"]
  K1 --> K2["k-means of the topic centroids: 40 regions"]
  C["chunk text (2,012,201 chunks)"] --> J["chunk -> topic of (doc_id, page_start)"]
  K1 --> J
  J --> L["c-TF-IDF top 10 terms, sklearn 'english' stop words"]
  L --> TL["topic label"]
  L --> RL["region label"]
  K2 --> RL
  TL -. "TAP B: topic word rule" .-> M["this run doc"]
  RL -. "TAP A: label word rule" .-> M
  C -. "TAP C: chars of text per page" .-> M
```

The clusters come from the visual vectors. Pages that look the same (code listings,
reference lists, forms, blank pages, plots) fall in the same topic, whatever their subject.
The label is the text of those pages, so it names their page type. A page with no text
gives no words to the label: the label of a region of blank or image pages comes from the
few pages in it that have text.

## 2. Method

### 2.1 Label word rule (signal A, for regions and topics)

`classify.py` gives each of the 10 label terms one class:

| Term class | Rule | Examples |
|---|---|---|
| code | word list | begin end int return print printf subroutine goto continue format void char entity downto pragma setq file |
| references | word list | vol pp proc proceedings journal conference ieee acm phys appl lett press wiley mcgraw-hill york http www accessed month names monterey |
| forms | word list (report documentation page, DD 1473, distribution and notice pages, contract pages, mailing lists) | unclassified distribution approved release public attn security abstract report contract ntis dtic omb burden sponsoring corp box street |
| front matter | word list (title and approval pages, contents, lists, acknowledgments, blank pages) | thesis advisor fulfillment faculty introduction summary conclusions appendix list contents acronyms thank wife intentionally blank page microcopy vii viii |
| figures | word list | figure fig plot plots shown shows versus histogram photograph left right curve |
| tables | word list | table total values sec deg yes item cumulative mean sigma min max |
| equations | word list | equation eqs sin cos exp integral substituting yields gives given term form solution let proof theorem lemma |
| noise (OCR) | pattern | letters with 2 or fewer distinct characters and length 3 or more (`ooo`, `nnnn`, `ooe`, `lll`); 1–2 letter parts split by hyphens (`s-i`, `f--s`, `t-t`); a token that ends in `-` (`ad-`, `oe-`). Not: `add`, `odd`, `egg` |
| filler | word list (neither type nor subject) | data used using use results time number new based high low test research technical information system program development study work |
| subject | all other terms | |

The full word lists are in `classify.py`. The first matching list wins, in the order of the
table. Then, with T = the number of terms in a page-type class (code to noise):

| T | Class |
|---|---|
| 5 or more | page-type; category = the most frequent page-type class |
| 3 or 4 | mixed |
| 2 or less | subject |

The word lists were made by hand from the g1 labels (967 topic labels, 40 region labels).
They fit this corpus; they are not a general classifier.

### 2.2 Topic composition (signal B, regions only)

The % of the region's pages that are in topics of class page-type (rule 2.1 on the topic
labels). The region labels average over many topics; the topic labels are sharper.

### 2.3 Low-text pages (signal C, regions and topics)

`textcov.py` counts, for each page, the characters of the chunks that start on that page.
A low-text page has less than 200 characters. Caveat: 692,787 of the 2,012,201 chunks span
two or more pages. A page with only a short text can be covered by a chunk that started on
the page before; it then counts as low text. So signal C is "little or no text on the page",
not "no text at all". Separately, 137,175 pages (14.7 %) are inside no chunk at all.

### 2.4 Final class of a region

Page-type if A or B or C:

- A: the label word rule gives page-type;
- B: 40 % or more of the region's pages are in page-type topics;
- C: 50 % or more of the region's pages are low-text.

Else mixed if the label rule gives mixed, else subject. `final.py` applies this rule.

The category of a region that passes only on B or C, or where the page images contradict
the label rule, is set by hand from the topic composition and the checked images:

| Region | Label rule says | Final category | Evidence |
|---:|---|---|---|
| 0 | subject | code listings + OCR noise | B 41 %: topic 448 (Fortran), noise topics 19, 145, 397, 440, 467, 759; image of DTIC_ADA144216.pdf p112: a Fortran subroutine, no text layer |
| 1 | page-type, front matter | blank pages | C 87 %; images of DTIC_ADB207090.pdf p16 (empty page) and DTIC_ADA556715.pdf p8 ("THIS PAGE INTENTIONALLY LEFT BLANK") |
| 12 | mixed, figures | plots | C 58 %; image of DTIC_ADA068660.pdf p48: an x-y plot with a caption |
| 15 | subject | circuit diagrams | C 54 % (no image checked) |
| 16 | page-type, forms | photos / scanned figures | C 70 %; image of DTIC_ADA118076.pdf p224: a scanned figure. "confidential" and "unclassified" are the security stamps on each page, not a form |
| 32 | page-type, figures | photos / figures | C 55 %; image of DTIC_ADA1044409.pdf p203: two micrographs with a caption |

### 2.5 Sample pages

`sample.py`: for each region, the rows of the region in random order (numpy
`default_rng(1234)`), the first 5 rows from 5 different documents. The text column of the
sample table is the start of the first chunk that starts on the page (it can start in the
middle of a sentence). The page number is the PDF page (1-based), the same as in the page
image store (`/tank/page-images/dtic_archive/<doc_id>/<page:06d>.png`).

## 3. Results

### 3.1 (a) and (b): the 40 regions

Sorted by region id. "Label rule (A)" shows the class and, in brackets, the number of
page-type terms in the label.

| Region | Label (top 10 terms; **bold** = page-type term) | Pages | % of pages | Label rule (A) | Page-type topics (B) | Low-text pages (C) | Final class | Final category |
|---:|---|---:|---:|---|---:|---:|---|---|
| 0 | **file** **rcs** data initial turnover xrod cm-adst description revision bit | 25,015 | 2.68 | subject (2) | 41 % | 25 % | **page-type** | code listings + OCR noise |
| 1 | **report** **page** **appendix** air research test **copy** data **microcopy** force | 21,092 | 2.26 | page-type (5) | 27 % | 87 % | **page-type** | blank pages |
| 2 | function noise filter signal **given** matrix probability transform image **equation** | 22,476 | 2.40 | subject (2) | 0 % | 21 % | subject | - |
| 3 | **vol** **ieee** **york** **phys** **conference** **proc** new **proceedings** **journal** **society** | 32,269 | 3.45 | page-type (9) | 65 % | 24 % | **page-type** | references |
| 4 | **figure** **fig** frequency noise time **shown** data signal error temperature | 24,029 | 2.57 | mixed (3) | 0 % | 40 % | mixed | figures |
| 5 | **figure** data time error results **table** **shown** **shows** measured using | 17,883 | 1.91 | mixed (4) | 0 % | 9 % | mixed | figures |
| 6 | **figure** **fig** wavelength frequency spectral time temperature data target **shown** | 21,745 | 2.33 | mixed (3) | 13 % | 36 % | mixed | figures |
| 7 | contrast results motion used stimulus data visual model perception effect | 29,304 | 3.13 | subject (0) | 4 % | 13 % | subject | - |
| 8 | image edge object points images algorithm objects features point feature | 22,916 | 2.45 | subject (0) | 0 % | 21 % | subject | - |
| 9 | test power control shall pressure failure motor tests voltage temperature | 29,308 | 3.14 | subject (0) | 0 % | 12 % | subject | - |
| 10 | **figure** image data **shown** used control camera images using window | 6,385 | 0.68 | subject (2) | 0 % | 32 % | subject | - |
| 11 | **figure** systems research **http** technology **www** haiti air data image | 13,123 | 1.40 | mixed (3) | 39 % | 7 % | mixed | references |
| 12 | **figure** error time **sec** **fig** **plot** frequency data seconds filter | 56,825 | 6.08 | mixed (4) | 10 % | 58 % | **page-type** | plots |
| 13 | **report** **attn** **number** **unclassified** **distribution** research **abstract** **approved** **public** **security** | 57,752 | 6.18 | page-type (9) | 63 % | 23 % | **page-type** | forms |
| 14 | image images data target resolution used **figure** display pixel imaging | 30,518 | 3.26 | subject (1) | 0 % | 24 % | subject | - |
| 15 | **figure** **fig** output circuit power signal input schematic diagram control | 18,575 | 1.99 | subject (2) | 0 % | 54 % | **page-type** | circuit diagrams |
| 16 | **figure** **fig** image target test **confidential** **iii** range area **unclassified** | 24,555 | 2.63 | page-type (5) | 8 % | 70 % | **page-type** | photos / scanned figures |
| 17 | aircraft systems test training program development equipment flight support requirements | 29,411 | 3.15 | subject (0) | 0 % | 17 % | subject | - |
| 18 | **equation** noise **given** temperature surface detector angle constant radiation power | 17,367 | 1.86 | subject (2) | 11 % | 19 % | subject | - |
| 19 | **fig** **figure** used target beam detector signal optical **shown** image | 18,210 | 1.95 | mixed (3) | 0 % | 21 % | mixed | figures |
| 20 | laser growth temperature energy **fig** gaas layer surface substrate grown | 22,783 | 2.44 | subject (1) | 0 % | 28 % | subject | - |
| 21 | nonperiodic-templates **figure** data signal fpga output board block used power | 6,208 | 0.66 | subject (1) | 0 % | 10 % | subject | - |
| 22 | **end** **file** **int** **begin** **return** **print** test input **write** data | 43,557 | 4.66 | page-type (7) | 40 % | 22 % | **page-type** | code |
| 23 | **figure** sched data output input diagram control bit block memory | 24,306 | 2.60 | subject (1) | 0 % | 45 % | subject | - |
| 24 | **table** **sec** **total** nca time data error **deg** **values** test | 39,202 | 4.19 | page-type (5) | 31 % | 23 % | **page-type** | tables |
| 25 | **equation** matrix vector **sin** **cos** function **given** **equations** state measurement | 11,234 | 1.20 | page-type (5) | 6 % | 9 % | **page-type** | equations |
| 26 | **equation** velocity **cos** **sin** frame axis **equations** error vector angle | 18,479 | 1.98 | mixed (4) | 0 % | 13 % | mixed | equations |
| 27 | **list** **appendix** **figure** **page** **introduction** diagram **summary** **table** test data | 23,732 | 2.54 | page-type (7) | 94 % | 18 % | **page-type** | front matter |
| 28 | air engineering united **fulfillment** **faculty** **department** force education **government** **graduate** | 309 | 0.03 | page-type (5) | 100 % | 16 % | **page-type** | front matter |
| 29 | fpga design data software memory hardware bit used using bits | 12,373 | 1.32 | subject (0) | 0 % | 6 % | subject | - |
| 30 | temperature material stress surface pressure test used **figure** shock tests | 17,616 | 1.88 | subject (1) | 0 % | 12 % | subject | - |
| 31 | data water surface atmospheric cloud measurements spectral **figure** time area | 18,336 | 1.96 | subject (1) | 0 % | 18 % | subject | - |
| 32 | **figure** image images **fig** **shown** edge area **shows** **left** **right** | 19,143 | 2.05 | page-type (6) | 17 % | 55 % | **page-type** | photos / figures |
| 33 | control systems software model data information problem storage computer use | 16,944 | 1.81 | subject (0) | 0 % | 19 % | subject | - |
| 34 | cells **figure** temperature using layer material cell used materials high | 8,021 | 0.86 | subject (1) | 0 % | 12 % | subject | - |
| 35 | error errors navigation filter position gps inertial velocity time accuracy | 10,548 | 1.13 | subject (0) | 0 % | 14 % | subject | - |
| 36 | **equation** **equations** **cos** **sin** matrix function **given** **exp** **form** **solution** | 27,940 | 2.99 | page-type (8) | 58 % | 15 % | **page-type** | equations |
| 37 | data memory processor bit input output time bus used design | 32,723 | 3.50 | subject (0) | 4 % | 22 % | subject | - |
| 38 | data target using used sensor algorithm image **figure** detection signal | 22,403 | 2.40 | subject (1) | 0 % | 8 % | subject | - |
| 39 | frequency signal noise output phase **figure** input power used **fig** | 40,219 | 4.30 | subject (2) | 0 % | 18 % | subject | - |

### 3.2 (b): the 967 topics

| Class (topic word rule) | Topics | Pages |
|---|---:|---:|
| page-type | 131 | 165,276 (17.68 %) |
| mixed | 93 | 96,365 (10.31 %) |
| subject | 743 | 673,193 (72.01 %) |

Page-type topics by category, and the final class of the region that holds them:

| Category | Topics | Pages | % of pages | In page-type regions | In mixed regions | In subject regions |
|---|---:|---:|---:|---:|---:|---:|
| forms | 31 | 38,629 | 4.13 | 38,629 | 0 | 0 |
| noise (OCR) | 27 | 32,496 | 3.48 | 31,431 | 1,065 | 0 |
| front matter | 21 | 24,931 | 2.67 | 22,043 | 2,168 | 720 |
| references | 15 | 22,668 | 2.42 | 21,416 | 1,252 | 0 |
| code | 17 | 19,780 | 2.12 | 18,573 | 0 | 1,207 |
| equations | 14 | 17,292 | 1.85 | 16,035 | 0 | 1,257 |
| figures | 5 | 7,808 | 0.84 | 3,232 | 3,327 | 1,249 |
| tables | 1 | 1,672 | 0.18 | 1,672 | 0 | 0 |
| **all** | 131 | 165,276 | 17.68 | 153,031 | 7,812 | 4,433 |

All topics with their class, category, low-text % and terms: [`topics-g1.tsv`](topics-g1.tsv).

### 3.3 (c): totals

| Item | Regions | Pages | % of 934,834 |
|---|---:|---:|---:|
| Pages in page-type regions (final class) | 14 | 401,200 | 42.9 |
| Pages in mixed regions | 6 | 113,469 | 12.1 |
| Pages in subject regions | 20 | 420,165 | 44.9 |
| Pages in page-type topics inside subject regions | | 4,433 | 0.47 |
| Pages in page-type topics inside mixed regions | | 7,812 | 0.84 |
| Pages in a page-type region or a page-type topic | | 413,445 | 44.2 |
| Pages in subject topics inside page-type regions | | 176,605 | 18.9 |
| Pages inside no chunk (no text) | | 137,175 | 14.7 |

With the label rule alone (signal A), 11 regions are page-type (300,785 pages, 32.2 %),
7 are mixed (170,294, 18.2 %) and 22 are subject (463,755, 49.6 %).

### 3.4 (d): sample pages of the page-type regions

| Region (final category) | File | Page | Topic | Start of the first chunk that starts on the page |
|---|---|---:|---:|---|
| 0 (code listings + OCR noise) | DTIC_ADA144216.pdf | 112 | 448 | (no chunk starts on this page) |
| 0 (code listings + OCR noise) | DTIC_ADA1026934.pdf | 441 | 264 | .. VIP ~ "4 34 IQ i 0..-be U 0 ZM4 b . 30 0-41 1q00 4 04a N 4 ca N ,a Nu 40 0 a M. Q9@ W3  … |
| 0 (code listings + OCR noise) | DTIC_ADA582678.pdf | 17 | 575 | ked loop PNR pseudo-random noise radar PSD power spectral density PSU Pennsylvania State U … |
| 0 (code listings + OCR noise) | DTIC_ADA081584.pdf | 46 | 342 | irror Motor Single Step I Command CSP2 Spare Input Command I COMR Return for all Commands  … |
| 0 (code listings + OCR noise) | DTIC_ADA101544.pdf | 23 | 591 | (no chunk starts on this page) |
| 1 (blank pages) | DTIC_ADB207090.pdf | 16 | 166 | (no chunk starts on this page) |
| 1 (blank pages) | DTIC_ADA556715.pdf | 8 | 738 | (no chunk starts on this page) |
| 1 (blank pages) | DTIC_ADA280797.pdf | 12 | 807 | (no chunk starts on this page) |
| 1 (blank pages) | DTIC_ADA420585.pdf | 20 | 78 | (no chunk starts on this page) |
| 1 (blank pages) | DTIC_ADA118943.pdf | 12 | 878 | (no chunk starts on this page) |
| 3 (references) | DTIC_ADA279914.pdf | 631 | 810 | fore at least four noncoplanar ob- ject points and their corresponding image points are re … |
| 3 (references) | DTIC_ADA280422.pdf | 198 | 615 | t, in Techniques in Laser £ Chemistry, ed. T. Rizzo and A. Myers, Wiley-Interscience, in p … |
| 3 (references) | DTIC_ADA1022734.pdf | 58 | 85 | Stable and Efficient Lattice Methods for Linear Prediction," IEEE Trans. on ASSP, October  … |
| 3 (references) | DTIC_ADA061840.pdf | 129 | 111 | (no chunk starts on this page) |
| 3 (references) | DTIC_ADA187906.pdf | 143 | 105 | Clarksburg, Md.: 1980. Greensite, Arthur L., Analysis and Design of Space Vehicle Flight C … |
| 12 (plots) | DTIC_ADA068660.pdf | 48 | 785 | (no chunk starts on this page) |
| 12 (plots) | DTIC_ADA226771.pdf | 109 | 107 | (no chunk starts on this page) |
| 12 (plots) | DTIC_ADA274181.pdf | 422 | 310 | Filter Reudual Quantities; Computed Without Liding Coefficient or At(td) (Truth = 0.44W8.2 … |
| 12 (plots) | DTIC_ADA267884.pdf | 25 | 489 | 8 IS 20 PERIOD (seconds) Figure 7b. Rectilinear-motion envelopes for all surface combatant … |
| 12 (plots) | DTIC_ADA091692.pdf | 68 | 680 | (no chunk starts on this page) |
| 13 (forms) | DTIC_ADA346080.pdf | 15 | 344 | cksburg VA 24061-0111 Dir for MANPRINT Ofc of the Deputy Chief of Staff for Prsnnl AttnJ H … |
| 13 (forms) | DTIC_AD0692540.pdf | 136 | 683 | (no chunk starts on this page) |
| 13 (forms) | DTIC_AD0008433.pdf | 1 | 938 | UNCLASSIFIED AD DEFENSE DOCUMENTATION CENTER FOR SCIENTIFIC AND TECHNICAL INFORMATION CAME … |
| 13 (forms) | DTIC_ADA425327.pdf | 49 | 682 | (no chunk starts on this page) |
| 13 (forms) | DTIC_ADA050499.pdf | 3 | 34 | \_ \_ \_ \_ \_ \_ \_ CDRL No: AO1D, AO1E, AO 1F Title of CDRL : Compu~~~r Pr ngr\*ii flPk1 ga~ Sp’ … |
| 15 (circuit diagrams) | DTIC_AD0006841.pdf | 681 | 408 | (no chunk starts on this page) |
| 15 (circuit diagrams) | DTIC_ADA066148.pdf | 61 | 959 | MEDIUM (b) 7tM 14 -►E2(w3-w1)-E, (w^) ■> E, M Figure 25. Three-wave mixing schemes. 59 Tab … |
| 15 (circuit diagrams) | DTIC_ADA202667.pdf | 34 | 354 | (Chopped Signal) . I .. . Figure 3. Redirection of the IR Blackbody Output. could not be o … |
| 15 (circuit diagrams) | DTIC_ADA278039.pdf | 70 | 567 | o provide islands of silicon for fabricating individual FETs to be combined in a MICROX IC … |
| 15 (circuit diagrams) | DTIC_AD0010755.pdf | 63 | 687 | ood quality. A detailed of the guidance, servo, and propulsion systems of analysis of each … |
| 16 (photos / scanned figures) | DTIC_ADA118076.pdf | 224 | 956 | (no chunk starts on this page) |
| 16 (photos / scanned figures) | DTIC_ADA386570.pdf | 27 | 37 | (no chunk starts on this page) |
| 16 (photos / scanned figures) | DTIC_ADA094767.pdf | 45 | 540 | (no chunk starts on this page) |
| 16 (photos / scanned figures) | DTIC_ADA549464.pdf | 59 | 661 | (no chunk starts on this page) |
| 16 (photos / scanned figures) | DTIC_ADA234267.pdf | 13 | 449 | l point toward the south. Mast of the flow into and 23 which we havc already presented as  … |
| 22 (code) | DTIC_ADA392540.pdf | 89 | 492 | (no chunk starts on this page) |
| 22 (code) | DTIC_ADA252494.pdf | 119 | 833 | ove-.cursor(line,startcol); inverse..videoo; for(i-startcol ; i< stopcol ; i++){ printf (" … |
| 22 (code) | DTIC_ADA297051.pdf | 125 | 828 | (no chunk starts on this page) |
| 22 (code) | DTIC_ADA217947.pdf | 80 | 83 | est)" build "test(test)" echo sim -full test sim -full test vls del -all -ker test vls del … |
| 22 (code) | DTIC_ADA165696.pdf | 43 | 613 | (n): (word(n): a b) -> word(n) This is equivalent to (n) WIREDOR's. PULLUP(n): (word(n): a … |
| 24 (tables) | DTIC_ADA310142.pdf | 202 | 14 | (no chunk starts on this page) |
| 24 (tables) | DTIC_ADA134280.pdf | 92 | 471 | B 1715 1900 1 0020101 B 2015 2245 1 0030015 B 1810 2015 1 0031403 B 1700 2100 1 0040013 B  … |
| 24 (tables) | DTIC_ADA104857.pdf | 54 | 30 | .877 53 .758 -22 4400.000 .808 -70 .925 109 .079 52 .754 -23 4600.000 .804 -73 .914 107 .0 … |
| 24 (tables) | DTIC_AD0006236.pdf | 84 | 400 | 0 45.1 5o.4 43.4 49.1 58.9 42.4 43.9 34.2 12 229.0 34,9 20.1 16.4 10.5 153.4 38.8 19.7 30. … |
| 24 (tables) | DTIC_ADA063823.pdf | 41 | 16 | (no chunk starts on this page) |
| 25 (equations) | DTIC_AD0711307.pdf | 9 | 750 | ) (u\*(r2)) . iKr^U (r2) In deriving Eq. (1) it has been assumed that \* Is not a function n … |
| 25 (equations) | DTIC_ADA559841.pdf | 32 | 395 |  B is the angular frequency of the magnetic field. For the case when Q 1 and  r   B … |
| 25 (equations) | DTIC_ADA616081.pdf | 202 | 562 | sformed differential measurement uncertainty in the observer’s image plane is calculated u … |
| 25 (equations) | DTIC_ADA449983.pdf | 55 | 662 | d conditions. The results and analysis of these exercises are presented in the following c … |
| 25 (equations) | DTIC_ADA436381.pdf | 29 | 562 | ⎟ ⎟ ⎠ ⎞ ⎜ ⎜ ⎝ ⎛ ⎥ ⎦ ⎤ ⎢ ⎣ ⎡ ⎥ ⎦ ⎤ ⎢ ⎣ ⎡ = − 2 1 T 2 1 1 2 1 T 2 1 m m g g g g g g X WWˆ .  … |
| 27 (front matter) | DTIC_ADA040621.pdf | 6 | 386 | SIGNAL-TO-NOISE RATIO FOR LIM-PASS FILTE EE D COHERENT IMAGES 32 / 1 - -S L - \_ \_ \_ \_ \_ \_  … |
| 27 (front matter) | DTIC_ADA1032163.pdf | 9 | 462 | ........... ... 37 4.3.1 Serial combinations (LAGC+MED, MED+LAGC, AVG-HIST ) (Figures 4.44 … |
| 27 (front matter) | DTIC_ADA509252.pdf | 8 | 596 | URATIONS ...............................21 1. No Host .................................... … |
| 27 (front matter) | DTIC_ADA1041636.pdf | 9 | 340 | 7 6 Scale of Doppler Group Number for Doppler-Split lonograms 37 7 Record Format on MAIRPS … |
| 27 (front matter) | DTIC_AD0740185.pdf | 9 | 131 | cont'd) 5.2-3 Examples of Images Processed by VICAR 5.2-4 Example of VICAR Subroutine - V  … |
| 28 (front matter) | DTIC_ADA478729.pdf | 2 | 749 | policy or position of the United States Air Force, Department of Defense, or the U.S. Gove … |
| 28 (front matter) | DTIC_ADA487006.pdf | 2 | 749 | r position of the United States Air Force, Department of Defense, or the United States Gov … |
| 28 (front matter) | DTIC_ADA309940.pdf | 3 | 749 | not reflect the official policy or position of the Department of Defense or the U. S. Gove … |
| 28 (front matter) | DTIC_ADA426479.pdf | 2 | 749 | position of the United States Air Force, Department of Defense, or the United States Gover … |
| 28 (front matter) | DTIC_ADA611349.pdf | 2 | 749 | red a work of the U.S. Government and is not subject to copyright protection in the United … |
| 32 (photos / figures) | DTIC_ADA1044409.pdf | 203 | 265 | (no chunk starts on this page) |
| 32 (photos / figures) | DTIC_ADA194533.pdf | 40 | 437 | (no chunk starts on this page) |
| 32 (photos / figures) | DTIC_ADA095864.pdf | 75 | 730 | (no chunk starts on this page) |
| 32 (photos / figures) | DTIC_ADA330963.pdf | 18 | 768 | (no chunk starts on this page) |
| 32 (photos / figures) | DTIC_ADA1013219.pdf | 155 | 730 | (no chunk starts on this page) |
| 36 (equations) | DTIC_ADA169882.pdf | 121 | 170 | independent of n. On the otherhand, QDI is eigenvalue dependent. AP is a problem related a … |
| 36 (equations) | DTIC_ADA040594.pdf | 68 | 863 | I 19 ~~~~~ \_ \_ - --- --------,--- - - - - - ———---- - - - -~~~~~~ -- ~~~~~~~~ - - - - - -  … |
| 36 (equations) | DTIC_AD0674526.pdf | 15 | 917 | notes matrix transposition and E is the expectatiun operator. In general, w(t) and v(t) ha … |
| 36 (equations) | DTIC_ADA209397.pdf | 18 | 638 | e two transform pairs will be of particular interest in explaining the contrast threshold  … |
| 36 (equations) | DTIC_ADA004663.pdf | 408 | 411 | ns (5.12), (5.9) and the equalities r r r l (5.32) to which relations (5.24) reduce. If tr … |

## 4. Findings

1. **14 of 40 regions (42.9 % of the pages) are page-type regions.** Their labels name a
   page type: forms (6.2 %), plots (6.1 %), code (4.7 %), tables (4.2 %), equations (4.2 %),
   references (3.5 %), code listings + OCR noise (2.7 %), photos and scanned figures (2.6 %),
   front matter (2.6 %), blank pages (2.3 %), photos and figures (2.0 %), circuit diagrams
   (2.0 %). Only 20 regions (44.9 %) have a subject label.
2. **The page type is mostly a region-level effect.** Inside the 20 subject regions, only
   4,433 pages (0.47 %) are in page-type topics. The page-type topics are almost all
   (153,031 of 165,276 pages) inside page-type regions.
3. **Page-type regions also hold subject topics.** 176,605 pages (18.9 %) are in subject
   topics inside page-type regions (for example, region 24 "tables": 31 % page-type topics).
   A new label alone does not fix these regions: their pages are grouped by look.
4. **The label cannot show blank and image pages.** Regions 1, 16 and 32 are mostly pages
   with little or no text (87 %, 70 %, 55 %). Their labels come from the few text pages in
   them. Region 1 has the label "report, page, appendix, ... microcopy" but holds blank pages.
5. **OCR noise is its own page type.** 27 topics (32,496 pages) have labels of OCR
   fragments (`oooo`, `s-i f-s`, `nnnn xxxx`): scanned tables, listings and figures with a
   bad text layer.
6. 137,175 pages (14.7 %) are inside no chunk. They have a position on the map but give
   no words to any label.

## 5. Limits

- The word lists are made by hand on the g1 labels. A few topics are borderline (for
  example topic 228 "values curve curves experimental ... theoretical agreement" counts as
  figures; topic 869 "nomenclature ... radiant flux irradiance" counts as front matter).
- The thresholds (5 terms, 40 %, 50 %) are judgment, not fitted values. The region table
  shows the three signals, so a different threshold can be read from it.
- 5 samples per region is a small check. Six page images were checked, one or two per
  overridden region; region 15 has no checked image.
- Signal C counts a page with a short text as low text when a chunk from the page before
  covers it (section 2.3).

## 6. Commands (reproduce)

On the Mac, in a scratch folder with copies of `meta.json`, `cluster.npz`, `doc.u128`,
`pageno.u32`, `docs.jsonl` (paths in "Effect on data and on the host"):

```bash
python3 classify.py meta.json cls.json                      # rule 2.1 -> cls.json
J='-o BatchMode=yes -J root@10.30.0.1 -o HostKeyAlias=192.168.1.166'
ssh $J markcardish@10.40.0.167 'ulimit -v 4000000; cd /tmp && ionice -c3 nice -n 19 \
  /srv/pdf-corpus/ingest/tq/.venv/bin/python -I -' < textcov.py > textcov.json   # ~40 s
python3 final.py                                            # rule 2.4 -> final.json
uv run --no-project --python /usr/bin/python3 --with numpy python -I sample.py  # samples.json
# chunk text of the samples: stream chunks.jsonl on the host for the (doc, page) keys
python3 tables.py                                           # tables + topics-g1.tsv
```

## 7. Not in step 1

The user wants a map by subject as a second view, not as a replacement. Step 1 gives the
size of the problem for that design; it proposes no change.

## 8. Decision after step 1 (user, 2026-12-16)

The page-type regions are **not** dimmed or hidden. The user's words: "page types are
still important, especially since they do contain information searchable that's visually
indexed". Plots, circuit diagrams and tables are often the pages that the visual index
finds.

New direction: the page type becomes a **field of each page**, not only a region name.

| Use | What |
|---|---|
| 1 | Region names on the visual map = the page-type category (for page-type regions). |
| 2 | Inside a page-type region, topic names = the subject, shown at zoom. This covers the 176,605 pages (18.9 %) in subject topics inside page-type regions. |
| 3 | Page type as a filter on the map, and later in search. |
| 4 | The subject view (a second map from the text vectors, not a replacement) keeps the page type as a mark on each page. |

Step 2 is the plan for the field: [`docs/plans/page-type-v1.md`](../../plans/page-type-v1.md).
