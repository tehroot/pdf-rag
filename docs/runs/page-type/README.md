# Run doc: page type, PT1 → PT9 → PT2 (gate G1) on g1

Date: 2026-12-16. Plan: [`docs/plans/page-type-v1.md`](../../plans/page-type-v1.md).
The user's go was typed in this window (scope PT1, PT9, PT2, PT2b, PT3, PT5; PT4 needs its
own go; no Qdrant writes). **Result: G1 fails.** The work stops at the gate for the user's
review.

## Effect on data and on the host

- No change to Qdrant, to `/tank` or to a container.
- Two jobs ran on the C240 as transient systemd units, as the admin user. The user
  saw both scripts before they ran. Both wrote only to `~/pt1/` (the user's home, 94 MB).
  - `pt1-features`: MemoryMax 12G, CPUQuota 800 %, Nice 19, IO class idle. It read the g1
    export and `chunks.jsonl`. Run time: 4 min. It ran twice; the second run had the fixed
    dot-leader count and the new short-token feature.
  - `pt1-payload`: MemoryMax 4G, Nice 19. It ran a payload-only scroll of
    `dtic_archive_pages` with the read-only key, from `EnvironmentFile=/srv/pdf-rag/.env`
    (the key was never on a command line). 935 calls in 86 s; all 934,834 points read.
- 200 page images were read with one `sudo tar` to stdout. No file was written on the host.
- Everything else ran on the Mac.

## PT1: features and rules

`mapbuild/src/mapbuild/pagetype.py` (new) does three things:

- `text_features()`: 22 counts per chunk text. A chunk adds its counts to each page in
  `[p, q]`, divided by the number of pages it spans.
- `text_scores()`: the scores $s_k$.
- `classify()`: the primary type, the flags and the 12 score bytes (plan §2, §3.3).

The thresholds were set from the step-1 topic categories (`calib.py`). For each rate,
the table compares the median in topics of the category with the 95th percentile in
subject topics. Pages with ≥ 200 characters: 742,997.

| Rate | Subject topics, median / p95 | Category topics, median |
|---|---|---|
| code lines / lines | 0.000 / 0.056 | code 0.125 |
| reference hits / line | 0.000 / 0.043 | references 0.263 |
| form-phrase hits | 0 / 0.3 | forms 0.87 |
| numeric lines / lines | 0.000 / 0.147 | tables 0.292 |
| 1–2-letter tokens / tokens | 0.25 / 0.66 | OCR noise 0.70 |
| math characters / characters | 0.000 / 0.011 | equations 0.010 (does not separate) |

Image bytes per pixel (payload) separate blank pages:

| Pages | Bytes per pixel |
|---|---|
| region 1 (blank pages), median | 0.014 |
| region 1 (blank pages), 25th percentile | 0.008 |
| other regions, 5th percentile | ≥ 0.022 |

The first threshold is 0.013.

Result of the rules alone: unknown 88,743 pages (9.5 %). This is inside the estimate of
the plan (6–11 %).

## PT9: visual classifier

`pt9_probe.py` trains a logistic regression on the 320-dim page summaries, with weak labels:

- text pages with a confident rule label ($s_k \ge 0.8$);
- blank pages from the image rule;
- for low-text pages, the cluster types plots, circuits and photos.

There are 20,000 pages at most per class, with an 80/20 split.

- Accuracy on the held-out weak labels: 0.81.
- Recall by class on those labels: plots 0.92, circuits 0.94, blank 0.96, references 0.91,
  code 0.90, forms 0.84, subject text 0.78, tables 0.75, equations 0.72, front matter 0.68,
  OCR noise 0.61.
- With the classifier, unknown falls to 31,075 pages (3.3 %).

| Type | Pages | % |
|---|---:|---:|
| unknown | 31,075 | 3.32 |
| subject text | 513,311 | 54.91 |
| forms | 41,958 | 4.49 |
| front matter | 38,998 | 4.17 |
| references | 35,552 | 3.80 |
| code | 35,029 | 3.75 |
| equations | 53,697 | 5.74 |
| tables | 36,942 | 3.95 |
| plots | 13,946 | 1.49 |
| circuits / diagrams | 7,961 | 0.85 |
| photos / figures | 17,138 | 1.83 |
| blank | 8,441 | 0.90 |
| OCR noise | 74,072 | 7.92 |
| mixed | 26,714 | 2.86 |

## PT2: labeled sample and G1

- **Sample** (`pt2_sample.py`, seed 1234): 156 pages stratified by predicted type (12 for
  each of types 1–13) plus 44 pages uniform. The pages are in a mixed, blind order.
- **Labels:** four Claude subagents labeled 50 pages each from the page images and
  [`label_guide.md`](label_guide.md) only. They did not see the predictions. 34 of 200 are
  marked unsure. The labels are in [`pt2_labels.jsonl`](pt2_labels.jsonl).
- **User check:** the 50-page user check (§3.5, κ) was **not** done in this round. G1 fails
  on precision, and the next round needs a new sample, so the check moves to that round.

| Predicted type | n | Correct | Precision | Wilson 95 % | Labels given |
|---|---:|---:|---:|---|---|
| subject text | 12 | 8 | 0.67 | [0.39, 0.86] | subject text 8, tables 2, front matter 1, circuits 1 |
| forms | 12 | 6 | 0.50 | [0.25, 0.75] | forms 6, subject text 4, front matter 2 |
| front matter | 12 | 8 | 0.67 | [0.39, 0.86] | front matter 8, subject text 3, blank 1 |
| references | 12 | 7 | 0.58 | [0.32, 0.81] | references 7, subject text 2, mixed 2, blank 1 |
| code | 12 | 8 | 0.67 | [0.39, 0.86] | code 8, subject text 3, tables 1 |
| equations | 12 | 5 | 0.42 | [0.19, 0.68] | equations 5, subject text 3, plots 2, blank 1 |
| tables | 12 | 4 | 0.33 | [0.14, 0.61] | tables 4, photos 2, front matter 2, plots 2 |
| plots | 12 | 11 | 0.92 | [0.65, 0.99] | plots 11, photos 1 |
| circuits / diagrams | 12 | 12 | 1.00 | [0.76, 1.00] | circuits 12 |
| photos / figures | 12 | 7 | 0.58 | [0.32, 0.81] | photos 7, circuits 4, front matter 1 |
| blank | 12 | 8 | 0.67 | [0.39, 0.86] | blank 8, forms 2, front matter 1, subject text 1 |
| OCR noise | 12 | 0 | 0.00 | [0.00, 0.24] | plots 3, code 2, subject text 2, tables 2, ... |
| mixed | 12 | 1 | 0.08 | [0.01, 0.35] | tables 4, front matter 4, ... |

| G1 item | Mark | Result | Pass |
|---|---|---|---|
| precision over the strata | ≥ 0.85 | 85/156 = 0.55 [0.47, 0.62] | no |
| forms, front matter, references, code, blank | ≥ 11/12 each | 6, 8, 7, 8, 8 of 12 | no |
| primary-type accuracy, 44 uniform pages | ≥ 0.80 | 20/44 = 0.45 [0.32, 0.60] | no |
| unknown, all pages | ≤ 5 % | 3.3 % | yes |
| κ (Claude vs user, 50 pages) | ≥ 0.7 | not measured | – |

### Why the rules fail

1. **"OCR noise" is not a page type.** It is a property of the text layer. All 12 pages
   predicted "OCR noise" show a plot, code, a table or text with a bad text layer. It
   must be a flag ("bad text layer"), and the type must come from the image.
2. **The text rules fire on parts of a page.** A distribution statement in a footer gives
   "forms". Axis numbers give "tables". Symbols in a plot give "equations". The chunk text
   also spans pages (692,787 of 2,012,201 chunks), so text from the next page counts too.
3. **"mixed" from the top-two margin is noise:** 1/12.
4. **Photos vs circuits:** the step-1 region "photos / figures" holds many drawings.

### What the image signal does (direction only, tuned on the same 200 pages)

`variants.py` compares other decision orders on the same labels. These numbers are
optimistic: a choice tuned on a sample must be re-tested on a new sample.

| Decision | All 200 | 44 uniform |
|---|---:|---:|
| current rules (PT1 + PT9 as unknown-filler) | 0.525 | 0.455 |
| visual classifier only (argmax) | 0.705 | 0.591 |
| visual if p ≥ 0.5, else rules | 0.695 | 0.636 |
| strong text rule (s ≥ 0.8: forms, front, refs, code), else visual if p ≥ 0.5, else rules | 0.695 | 0.659 |

The page image is the stronger signal. The visual classifier was trained on weak labels,
which hold the rule errors. No variant reaches the G1 marks.

## Options for the next round (user decision)

| Option | What | Cost | Expected effect |
|---|---|---|---|
| R1 | label about 1,000 more pages (blind subagents, as here); train the classifier on the 320-dim vectors **plus** the text rates, with real labels; "OCR noise" becomes a flag; "mixed" only from labels; re-test G1 on a **new** 200-page sample, with the user's 50-page check | about 20 subagent batches (≈ 2.4 M tokens), 1 day | the largest gain: real labels against weak labels |
| R2 | fewer, coarser types for v1: text, front matter / forms, references, code, table, figure (plots + diagrams + photos), blank | small | higher precision; less detail on the map |
| R3 | lower the G1 marks | none | hides the problem; not proposed |

Recommendation: R1, with R2 as the fall-back if R1 stays below the marks.

## Files

| File | What |
|---|---|
| `pt1_features.py`, `pt1_payload.py` | host jobs (above) |
| `calib.py` | rates by step-1 category |
| `pt1_run.py` | classification on the Mac (`--visual` with the PT9 output) |
| `pt9_probe.py` | the visual classifier |
| `pt2_sample.py`, `label_guide.md`, `pt2_labels.jsonl` | sample, guide, labels |
| `pt2_eval.py`, `variants.py` | G1 metrics, decision variants |
| `contact_sheet.py` | the local HTML sheet for the user's 50-page check (next round) |

The scripts on the Mac read their inputs from a scratch folder (copies of the g1 export,
the step-1 files, `~/pt1/` from the host) and `mapbuild/src` from this repository.

---

## Round 2 (R1, the user's choice, 2026-12-16): real labels

### What changed

| Item | Round 1 | R1 |
|---|---|---|
| labels for training | none (weak labels from the rules) | 1,000 new pages + the 200 G1 pages, blind subagent labels ([`r1_labels.jsonl`](r1_labels.jsonl)) |
| training sample | – | 560 stratified by the round-1 type (40 per type 0–13) + 440 uniform, seed 4321 (`r1_sample.py`) |
| model | rules, then PT9 for unknown pages | logistic regression (C 0.5, balanced classes) on the 320-dim summary + 20 text and payload features (`r1_train.py`); unsure labels with weight 0.5 |
| types | 13 primary types | 11 primary types (1–11). "OCR noise" is the flag "bad text layer" (bit 15), from the text score. "mixed" is not a class (21 labels; CV precision 0.26); pages with several types carry flags |
| field | `classify()` | `combine()` in `pagetype.py`: primary = most probable type (unknown if p < 0.3); flags = other types with p ≥ 0.25 |
| label guide | `label_guide.md` | [`label_guide_r1.md`](label_guide_r1.md): "OCR noise" replaced by "unreadable" (not used by any labeler) |

Host: one more read-only `sudo tar` of 1,200 page images (1,000 training, 200 test), to
stdout. No other host action.

### Cross-validation (5-fold, 1,179 labels)

| Model | All | Uniform pages |
|---|---:|---:|
| logistic regression (chosen) | 0.873 | 0.832 |
| gradient boosting (PCA 32 + features) | 0.850 | 0.836 |

The predicted type shares on all pages match the label shares of the 477 uniform labeled
pages within 3 points (plots: 14.9 % labels, 12.1 % predicted).

| Type | Pages | % |
|---|---:|---:|
| unknown | 847 | 0.09 |
| subject text | 392,641 | 42.00 |
| forms | 37,254 | 3.99 |
| front matter | 66,212 | 7.08 |
| references | 39,703 | 4.25 |
| code | 45,589 | 4.88 |
| equations | 45,653 | 4.88 |
| tables | 68,306 | 7.31 |
| plots | 112,933 | 12.08 |
| circuits / diagrams | 64,256 | 6.87 |
| photos / figures | 48,567 | 5.20 |
| blank | 12,873 | 1.38 |
| flag "bad text layer" | 88,159 | 9.43 |

### G1 on a new sample

New sample (`g1b_sample.py`, seed 777, no page from the training labels):
- 132 pages stratified (12 per predicted type 1–11);
- 68 pages uniform.

Labels: four blind subagent batches ([`g1b_labels.jsonl`](g1b_labels.jsonl), 41 of 200
unsure).

| Predicted type | n | Correct | Precision | Wilson 95 % | Labels given |
|---|---:|---:|---:|---|---|
| subject text | 12 | 11 | 0.92 | [0.65, 0.99] | subject text 11, front matter 1 |
| forms | 12 | 10 | 0.83 | [0.55, 0.95] | forms 10, front matter 2 |
| front matter | 12 | 12 | 1.00 | [0.76, 1.00] | front matter 12 |
| references | 12 | 10 | 0.83 | [0.55, 0.95] | references 10, subject text 1, mixed 1 |
| code | 12 | 10 | 0.83 | [0.55, 0.95] | code 10, tables 1, subject text 1 |
| equations | 12 | 8 | 0.67 | [0.39, 0.86] | equations 8, subject text 4 |
| tables | 12 | 7 | 0.58 | [0.32, 0.81] | tables 7, subject text 2, front matter 1, photos 1 |
| plots | 12 | 11 | 0.92 | [0.65, 0.99] | plots 11, mixed 1 |
| circuits / diagrams | 12 | 10 | 0.83 | [0.55, 0.95] | circuits 10, photos 1, plots 1 |
| photos / figures | 12 | 10 | 0.83 | [0.55, 0.95] | photos 10, subject text 1, plots 1 |
| blank | 12 | 11 | 0.92 | [0.65, 0.99] | blank 11, front matter 1 |

| G1 item | Mark | Round 1 | R1 | Pass |
|---|---|---|---|---|
| precision over the strata | ≥ 0.85 | 0.55 | 110/132 = **0.833** [0.76, 0.89] | no (by 0.017) |
| forms, front matter, references, code, blank | ≥ 11/12 each | 6, 8, 7, 8, 8 | 10, 12, 10, 10, 11 | no: forms, references, code |
| primary-type accuracy, uniform pages | ≥ 0.80 | 0.45 (44) | 57/68 = **0.838** [0.73, 0.91] | yes |
| unknown, all pages | ≤ 5 % | 3.3 % | 0.09 % | yes |
| κ (labels vs the user, 50 pages) | ≥ 0.7 | – | pending: contact sheet | – |

Of the 11 uniform errors, 3 are pages labeled "mixed", which the model cannot predict. The
largest confusions are equations → subject text (4 of 12) and tables → subject text (2 of 12).

### The user's check

`g1b_contact_sheet.py` builds a local HTML page (scratchpad, not published) with 50 of the
200 test pages: 26 that the labeler marked unsure and 24 at random. For each page it shows
the image, the labeler's type, and a field for the user's type. The page saves the result
as `g1b_user_labels.json`. With the user's labels, κ is computed, and the user's type
replaces the labeler's type where they differ.

## Round 3: the user's check and the label re-check

### The user's check (κ)

The user checked 50 test pages in the contact sheet (`g1b_user_labels.json`): 43 agree,
**κ = 0.839** (mark 0.7: pass). On the 24 pages that the labelers were sure of, 23 agree.
Most changes make a page "subject text" when prose carries the page and an equation or a
figure sits inside it. The user's rule (2026-12-16): equations embedded in subject text =
subject text.

### Re-check with the sharper guide

[`label_guide_r2.md`](label_guide_r2.md) states the rule: prose with equations, a small
figure or a small table inside it is subject text. Six blind subagent batches re-labeled
the 273 pages with the labels equations, tables, photos / figures or mixed (training and
test; not the user's 50). Result ([`rc_labels.jsonl`](rc_labels.jsonl)): 243 unchanged,
30 changed (equations → subject text 12, photos → mixed 4, mixed → subject text 3,
photos → subject text 3, ...).

### Retrained (r2) and re-scored on the same 200 test pages

Labels: the user's label, else the re-checked label, else the first label (`r2_eval.py`).

| Model | Strata (132) | Uniform (68) | All 200 |
|---|---|---|---|
| r1 | 0.795 [0.72, 0.86] | 0.853 [0.75, 0.92] | 0.815 |
| r2 | **0.818** [0.74, 0.87] | **0.838** [0.73, 0.91] | 0.825 |

CV of r2 (1,178 labels): 0.866, uniform 0.847.

Precision of r2 by predicted type, all 200 pages:

| Type | Correct | Precision |
|---|---:|---:|
| front matter | 16/16 | 1.00 |
| blank | 14/15 | 0.93 |
| plots | 15/17 | 0.88 |
| circuits / diagrams | 15/17 | 0.88 |
| code | 11/13 | 0.85 |
| subject text | 39/47 | 0.83 |
| references | 11/14 | 0.79 |
| forms | 10/13 | 0.77 (3 are front matter) |
| equations | 9/12 | 0.75 |
| photos / figures | 12/16 | 0.75 |
| tables | 13/20 | 0.65 |

### Ceiling

The user and the labelers agree on 86 % of the pages (p_o 0.86, κ 0.84). A classifier
trained and scored on these labels cannot be much above that. G1's 0.85 precision mark is
at that ceiling. More labels of the same kind give small gains (r1 → r2: +0.02).

Coarser types on the same pages and predictions (indicative only: the strata were drawn by
the fine types):

| Merge | Strata | Uniform |
|---|---:|---:|
| none (11 types) | 0.818 | 0.838 |
| forms + front matter | 0.841 | 0.838 |
| + plots, circuits, photos = figure | 0.871 | 0.838 |
| + equations into subject text (flag only) | 0.886 | 0.868 |

## Round 4: merged types (field v1) on a fresh sample

The user chose the merge (2026-12-16): forms + front matter, and plots + circuits + photos
= figure. `pagetype.combine()` now gives the field v1:

| Code | Primary type |
|---:|---|
| 0 | unknown |
| 1 | subject text |
| 2 | forms / front matter |
| 3 | references |
| 4 | code |
| 5 | equations |
| 6 | tables |
| 7 | figure |
| 8 | blank |

The decision is the group with the largest summed probability of the r2 classifier. The
fine probabilities stay in the 12 score bytes.

`u16` layout:

| Bits | Content |
|---|---|
| 0–3 | primary type (0–8) |
| 4 | reserved |
| 5–11 | flags for the primary types 2–8 (bit = type + 3) |
| 12–14 | reserved |
| 15 | bad text layer |

| Type (v1) | Pages | % |
|---|---:|---:|
| unknown | 331 | 0.04 |
| subject text | 402,863 | 43.09 |
| forms / front matter | 105,319 | 11.27 |
| references | 39,927 | 4.27 |
| code | 46,162 | 4.94 |
| equations | 35,645 | 3.81 |
| tables | 67,623 | 7.23 |
| figure | 224,271 | 23.99 |
| blank | 12,693 | 1.36 |

Fresh sample `g1c_sample.py` (seed 999; no page labeled before; 12 per type 1–8 + 104
uniform), four blind batches with `label_guide_r2.md` ([`g1c_labels.jsonl`](g1c_labels.jsonl),
38 of 200 unsure):

| Predicted type | Correct of 12 | Precision | Wilson 95 % | Labels given |
|---|---:|---:|---|---|
| subject text | 10 | 0.83 | [0.55, 0.95] | subject 10, plots 1, front 1 |
| forms / front matter | 9 | 0.75 | [0.47, 0.91] | forms 8, subject 2, front 1, references 1 |
| references | 8 | 0.67 | [0.39, 0.86] | references 8, subject 2, forms 2 |
| code | 11 | 0.92 | [0.65, 0.99] | code 11, subject 1 |
| equations | 8 | 0.67 | [0.39, 0.86] | equations 8, subject 3, circuits 1 |
| tables | 9 | 0.75 | [0.47, 0.91] | tables 9, code 2, front 1 |
| figure | 12 | 1.00 | [0.76, 1.00] | plots 5, circuits 4, photos 3 |
| blank | 9 | 0.75 | [0.47, 0.91] | blank 9, front 2, subject 1 |

| G1 item | Mark | Result | Pass |
|---|---|---|---|
| precision over the strata | ≥ 0.85 | 76/96 = **0.792** [0.70, 0.86] | no |
| forms/front, references, code, blank | ≥ 11/12 | 9, 8, 11, 9 | no (code yes) |
| primary-type accuracy, uniform pages | ≥ 0.80 | 95/104 = **0.913** [0.84, 0.95] (0.931 without the 2 "mixed" labels) | yes |
| unknown | ≤ 5 % | 0.04 % | yes |
| κ (user check, round 3) | ≥ 0.7 | 0.839 | yes |

The merge result of round 3 (0.871) was tuned on that sample; the fresh sample does not
confirm it. Reading:

- On a random page, the field is right 9 times in 10. That is what the map shows.
- The precision of the rare types (references, equations, blank, tables at 0.67–0.75) is
  lower. A filter on one of them shows about 1 wrong page in 3–4.
- With 12 pages per type, the intervals are wide. For example, references was 10/12 on the
  round-2 sample and is 8/12 here.

## Round 5: one focused label round (the user's choice)

- **Selection** (`r3_select.py`, seed 31): 300 pages, 60 for each weak v1 type (forms/front,
  references, equations, tables, blank). The type is first or second in the r2 group
  probabilities, with a top-two margin < 0.4.
- **Labels:** six blind batches ([`r3_focus_labels.jsonl`](r3_focus_labels.jsonl)); 158 of
  300 unsure, 123 subject text.
- **r3** (`r3_train.py`) trains on 1,665 labels: R1 + round 1 + g1b (with the user's and the
  re-checked labels) + the 300 focused pages. Its uniform CV is 0.856.
- **Fresh check g1d** (`g1d_sample.py`, seed 2024, no page labeled before): 96 pages, 12 per
  r3 type, two blind batches ([`g1d_labels.jsonl`](g1d_labels.jsonl), 21 unsure).

| r3 predicted type | Correct of 12 | Precision | Labels given |
|---|---:|---:|---|
| subject text | 12 | 1.00 | subject 12 |
| forms / front matter | 9 | 0.75 | front 6, subject 3, forms 3 |
| references | 10 | 0.83 | references 10, subject 2 |
| code | 11 | 0.92 | code 11, subject 1 |
| equations | 6 | 0.50 | equations 6, subject 6 |
| tables | 9 | 0.75 | tables 9, subject 1, front 1, code 1 |
| figure | 10 | 0.83 | plots 5, photos 3, circuits 2, subject 1 |
| blank | 11 | 0.92 | blank 11, front 1 |
| **all strata** | **78/96** | **0.812** [0.72, 0.88] | |

r2 and r3 on the same unseen pages:

| Model | g1d, 96 pages | g1c uniform, 104 pages |
|---|---:|---:|
| r2 | **0.833** | **0.913** |
| r3 | 0.812 | 0.885 |
| r2, equations → subject text (flag only) | 0.875 | 0.933 |
| r3, equations → subject text (flag only) | – | 0.904 |

Stratified precision without the equations type:

| Model | Sample | Result |
|---|---|---|
| r3 | g1d | 72/84 = 0.857 |
| r2 | g1c | 68/84 = 0.810 |

**Reading:**

- The focused round did not improve the model. r3 is a little worse than r2 on the same
  unseen pages; the hard labels are half unsure.
- The result has a plateau. The stratified precision is 0.79–0.86, and it changes between
  samples of 84–96 pages. The uniform accuracy is 0.89–0.93.
- The largest single error source is the boundary between equations and subject text
  (r3 equations 6/12). The user drew that boundary in round 3.

## G1 decision (user, 2026-12-16): field v1 = model r2, 7 primary types, equations as a flag

The user chose: keep r2. Equations is a flag on subject text, not a primary type. G1 is
accepted **for the map**. The search filters still need G3 (30-page strata per type,
plan §3.7).

| Code | Primary type | Pages | % |
|---:|---|---:|---:|
| 0 | unknown | 219 | 0.02 |
| 1 | subject text | 439,498 | 47.01 |
| 2 | forms / front matter | 105,181 | 11.25 |
| 3 | references | 39,895 | 4.27 |
| 4 | code | 46,093 | 4.93 |
| 5 | tables | 67,388 | 7.21 |
| 6 | figure | 223,873 | 23.95 |
| 7 | blank | 12,687 | 1.36 |

`u16` layout:

| Bits | Content |
|---|---|
| 0–3 | primary type |
| 4 | reserved |
| 5–10 | flags for the types 2–7 (bit = type + 3) |
| 11 | equations |
| 12–14 | reserved |
| 15 | bad text layer |

Flag counts: equations 43,839; bad text layer 88,159; figure 15,678; forms / front
matter 15,254; tables 9,832; references 5,700; code 3,225; blank 1,619.

Measured on pages that no training run saw (r2, equations as a flag):

| Sample | Accuracy |
|---|---|
| g1c uniform (104 pages) | **0.933** |
| g1d (96 pages, stratified by r3) | **0.875** |
| g1c strata without equations (84 pages) | 0.810 |

κ between the labelers and the user: 0.839.

Next: PT2b (the names preview, gate G1b).

## PT2b: the names preview (gate G1b)

### How the names are made

1. **Subject labels** (`pt2b_labels.py`): the g1 label pass of mapbuild (`steps.labels()`)
   with the new `drop` argument. It removes the page-type terms (the step-1 word lists +
   filler words, `pagetype.PAGE_TYPE_TERMS`) and the OCR-noise pattern from the
   vocabulary (13,832 terms). 90 s on the Mac.
2. **Document-subject labels** (`pt2b_docsubject.py`): for each topic, c-TF-IDF over the
   **subject-text pages of the documents** that hold the topic's pages, weighted by the
   topic's pages per document (1,347,686 chunks).
   - Reason: the text of a code listing gives identifiers ("xval, gosub, istatus"), and
     the text of a reference list gives publishers and places. The report around those
     pages gives the subject.
3. **Names** (`pt2b_names.py`, from field v1):
   - **Type part.** One non-subject type has ≥ 50 % of the pages, or two types have ≥ 25 %
     each and ≥ 50 % together ("code / tables"). "figure" is replaced by its dominant fine
     kind: plots, circuits / diagrams or photos / figures (from the score bytes).
   - **Region name.** Type part + 2 subject terms. A region with no type part takes its
     first 3 subject terms. Forms / front matter and blank take the type alone.
   - **Topic name.** Type part + the first 3 **document-subject** terms. A subject topic
     takes its own first 3 subject terms. Forms / front matter and blank topics take the
     type alone: these pages are boilerplate, and the subject of their documents is not
     theirs.

All names: [`pt2b_names_g1.json`](pt2b_names_g1.json) (40 regions, 967 topics).

### The 40 regions

| Region | Pages | Old label (first 6 terms) | Page types | New name |
|---:|---:|---|---|---|
| 0 | 25,015 | file rcs data initial turnover xrod | code 41 %, tables 40 %, forms / front matter 8 % | **code / tables · initial, turnover** |
| 1 | 21,092 | report page appendix air research test | blank 57 %, forms / front matter 28 %, figure 11 % | **blank** |
| 2 | 22,476 | function noise filter signal given matrix | subject text 95 % | **function, noise, filter** |
| 3 | 32,269 | vol ieee york phys conference proc | references 92 %, forms / front matter 5 % | **references · university, international** |
| 4 | 24,029 | figure fig frequency noise time shown | figure 92 %, subject text 7 % | **plots · frequency, noise** |
| 5 | 17,883 | figure data time error results table | figure 53 %, subject text 35 %, tables 11 % | **plots · error, measured** |
| 6 | 21,745 | figure fig wavelength frequency spectral time | figure 96 % | **plots · wavelength, frequency** |
| 7 | 29,304 | contrast results motion used stimulus data | subject text 80 %, forms / front matter 9 %, references 5 % | **contrast, motion, stimulus** |
| 8 | 22,916 | image edge object points images algorithm | subject text 90 %, figure 6 % | **image, edge, object** |
| 9 | 29,308 | test power control shall pressure failure | subject text 86 %, tables 8 % | **power, shall, control** |
| 10 | 6,385 | figure image data shown used control | figure 73 %, subject text 22 % | **photos / figures · image, control** |
| 11 | 13,123 | figure systems research http technology www | subject text 45 %, forms / front matter 29 %, figure 13 % | **technology, haiti, air** |
| 12 | 56,825 | figure error time sec fig plot | figure 99 % | **plots · error, frequency** |
| 13 | 57,752 | report attn number unclassified distribution research | forms / front matter 92 % | **forms / front matter** |
| 14 | 30,518 | image images data target resolution used | subject text 89 %, figure 6 % | **image, images, target** |
| 15 | 18,575 | figure fig output circuit power signal | figure 94 %, subject text 5 % | **circuits / diagrams · circuit, output** |
| 16 | 24,555 | figure fig image target test confidential | figure 98 % | **photos / figures · image, target** |
| 17 | 29,411 | aircraft systems test training program development | subject text 81 %, forms / front matter 11 % | **aircraft, training, equipment** |
| 18 | 17,367 | equation noise given temperature surface detector | subject text 89 %, tables 7 % | **noise, temperature, surface** |
| 19 | 18,210 | fig figure used target beam detector | subject text 74 %, figure 15 %, tables 5 % | **target, beam, detector** |
| 20 | 22,783 | laser growth temperature energy fig gaas | subject text 86 %, figure 6 % | **laser, growth, temperature** |
| 21 | 6,208 | nonperiodic-templates figure data signal fpga output | subject text 44 %, figure 39 %, tables 13 % | **nonperiodic-templates, signal, fpga** |
| 22 | 43,557 | end file int begin return print | code 78 %, subject text 17 % | **code · input, set** |
| 23 | 24,306 | figure sched data output input diagram | figure 93 %, subject text 5 % | **circuits / diagrams · sched, output** |
| 24 | 39,202 | table sec total nca time data | tables 92 %, subject text 5 % | **tables · nca, error** |
| 25 | 11,234 | equation matrix vector sin cos function | subject text 96 % | **matrix, vector, function** |
| 26 | 18,479 | equation velocity cos sin frame axis | subject text 86 %, figure 6 %, tables 6 % | **velocity, frame, axis** |
| 27 | 23,732 | list appendix figure page introduction diagram | forms / front matter 91 % | **forms / front matter** |
| 28 | 309 | air engineering united fulfillment faculty department | forms / front matter 100 % | **forms / front matter** |
| 29 | 12,373 | fpga design data software memory hardware | subject text 91 % | **fpga, design, software** |
| 30 | 17,616 | temperature material stress surface pressure test | subject text 91 % | **temperature, material, stress** |
| 31 | 18,336 | data water surface atmospheric cloud measurements | subject text 79 %, forms / front matter 7 %, tables 6 % | **water, atmospheric, surface** |
| 32 | 19,143 | figure image images fig shown edge | figure 92 % | **photos / figures · image, images** |
| 33 | 16,944 | control systems software model data information | subject text 91 %, forms / front matter 5 % | **control, software, model** |
| 34 | 8,021 | cells figure temperature using layer material | subject text 87 %, figure 5 % | **cells, temperature, layer** |
| 35 | 10,548 | error errors navigation filter position gps | subject text 96 % | **error, errors, navigation** |
| 36 | 27,940 | equation equations cos sin matrix function | subject text 96 % | **matrix, function, case** |
| 37 | 32,723 | data memory processor bit input output | subject text 87 %, figure 7 % | **memory, processor, bit** |
| 38 | 22,403 | data target using used sensor algorithm | subject text 94 % | **target, sensor, algorithm** |
| 39 | 40,219 | frequency signal noise output phase figure | subject text 90 %, figure 5 % | **frequency, signal, noise** |

### 20 topics from the page-type regions (old label → new name)

The step-1 examples are in this table:
- "end, file, int, begin, return, print" is region 22, topics 953–833;
- "york, mcgraw-hill, monterey, vol" is topic 105.

| Topic | Region | Old label (first 6 terms) | New name |
|---:|---:|---|---|
| 953 | 22 | mat print continue euler bvn goto | **code · stars, star, catalog** |
| 199 | 22 | print xval goto write gosub istatus | **code · disk, irig, menu** |
| 711 | 22 | continue spec s-i print write format | **code · apodization, random, optics** |
| 377 | 22 | printf fprintf int char unsigned strcat | **code · interferogram, template, vga** |
| 833 | 22 | void int char define extern printf | **code · calvin, vhdl, adf** |
| 688 | 3 | ecom- asl-tr- afb december york april | **references · atmospheric, weather, air** |
| 85 | 3 | ieee vol trans proc york theory | **references · ani, nonlinear, transform** |
| 663 | 3 | ieee conference international proceedings vol transactions | **references · fpga, algorithm, estimation** |
| 105 | 3 | york mcgraw-hill monterey vol school postgraduate | **references · transform, noise, frequency** |
| 603 | 13 | approved public government dtic unlimited report | **forms / front matter** |
| 761 | 13 | government approved public unlimited report force | **forms / front matter** |
| 152 | 13 | contract report prepared government research approved | **forms / front matter** |
| 71 | 12 | ggc hazeltine hbb ill confidential xco | **plots · metal, inductor, silox** |
| 181 | 12 | plot luj ctr cdc llj category | **plots · mmaf, flir, filter** |
| 198 | 12 | iiiiiiiiii aaaa aaaaaa aaaaaaaaa crown aaaaa | **plots · rotor, accelerometer, axis** |
| 281 | 1 | microcopy bureau chart national standards- public | **photos / figures · ion, image, output** |
| 78 | 1 | fkclojba kdb blank intentionally bytesavailable clo | **blank** |
| 759 | 0 | a-a ili diff a-i rcl lii | **code · listings, accept, imu** |
| 440 | 0 | s-i f-s s-s s--i f--s s--s | **code · mds, plasma, ship** |
| 708 | 36 | integral exp cos sin integrals equation | **integration, cosh, function** |

Known weak points:

- Topic 281 is the microfiche resolution test chart ("microcopy bureau chart"). The
  classifier calls it photos / figures, and its tail comes from its documents.
- Some document terms are OCR fragments ("ion", "ing").
- A region-level subject tail of a page-type region is broad ("code · input, set"). The
  subject comes with the topic names at zoom.

## G1b (user, 2026-12-16): names accepted. PT3: mapbuild code

The user accepted the names of PT2b for the map work.

| File | Change |
|---|---|
| `formats.py` | CMPT v1 (`pagetypes/`, u16 per page) and CMPS v1 (`pagescores/`, 12 × u8 per page). Header: magic, u16 version 1, u16 record size (2 / 12), u32 first, u32 count. The decoders refuse a wrong magic, version, record size or length |
| `pagetype.py` | features, the round-1 rules, `combine()` (field v1), `PAGE_TYPE_TERMS` / `is_page_type_term()` |
| `steps.py` | `labels(..., drop=, out_name=)`: optional term filter for the subject labels |
| new `pagemap.py` | `doc_subject_labels()`, `type_part()` / `make_names()` (the PT2b rules), `addon()` (writes `pagetypes/`, `pagescores/`, `names.json` in page-index order; refuses an existing output), `relations_add()` (copy of the published `relations.json` + the kinds `pagetypes`, `pagescores`, `names` with `type_version`) |
| `cli.py` | `mapbuild pagetype-addon`, `mapbuild pagetype-relations` |
| new `tests/test_pagemap.py` | golden bytes of CMPT and CMPS, refused input, the field layout of `combine()`, the naming rules, the add-on writer on the synthetic M7 generation (shards by page index, `names.json`, `relations.json` entries and hashes) |

Tests: 45 passed (`uv run --python 3.12 --with pytest numpy scipy scikit-learn faiss-cpu`).
Without `faiss` the M7 fixture and the page-type tests skip.

**Deviation from the plan (§5.1): CMPS shards hold 4,096 pages, not 65,536.**
- Reason: a selection card loads one shard. At 4,096 pages that is 48 KB; at 65,536 pages
  it would be 786 KB.
- CMPT keeps 65,536 (the filter loads all 15 shards).
- Each `relations.json` entry carries `pages_per_shard`, so a reader takes the value from
  the manifest.

### Dry run on g1 (Mac only, no host write)

The input files came from the host with a read-only `tar` to stdout: `meta.json`,
`docs.bin`, `lookup.bin`, `pages/`, `relations.json`.

| Output | Size | Files | Note |
|---|---:|---:|---|
| `pagetypes/` | 1.87 MB | 15 | first shard: 131 KB, 14 KB with gzip |
| `pagescores/` | 11.2 MB | 229 | first shard: 49 KB, 4 KB with gzip |
| `names.json` | 240 KB | 1 | 40 regions, 967 topics, 8 types |
| `relations.json` | – | 1 | the 6 published entries unchanged + 3 new |

Build time: 5 s. The type counts equal the field v1 table.

PT4 (the publish to `/tank/map/g1/` and to S3) needs the user's separate go. PT5 (web)
comes next.

## PT5 and G2 (2026-12-16)

PT5 (web) commits:

| Commit | Content |
|---|---|
| 5b6b302 | names at zoom, pt= filter, score card, lazy CMPT/CMPS |
| 0bfd249 | the names layer after the first tiles |
| ad33da2 | names are subject terms only (mapbuild) |
| 9c10ec0 | a type dot, theme colours, scaling with zoom, identical names once |
| 46f2749 | the Topics panel uses names.json |
| 702debf | no local paths in the run scripts |

G2 measurement: vite preview of the built app, Playwright, 1280×800, 5 runs per variant,
on a local copy of g1 without the add-on (mapA) and with it (mapB).

| Item | Mark | Result | Pass |
|---|---|---|---|
| first-view tiles (last `tiles/*.bin` response) | ≤ +10 % | mapA 479 ms, mapB 476 ms | yes |
| CMPT / CMPS requests at the first view | none | none | yes |
| filter, names and score card in e2e | pass | 36/36 mocked e2e | yes |
| the user checks the names at zoom | OK | **OK** (user, 2026-12-16, after the review changes) | yes |

The user's review changes before the check:
- no page-type words in the names (the type is a colour dot);
- readable in dark mode;
- names that scale with zoom;
- the region dropdown with the new names.

Open (not a gate): networkidle is about 1 s later with names in headless software WebGL.
This is the deferred name draw after the tiles; one indicative GPU run showed it almost
disappear.

**G2 passes.** PT4 (publish to `/tank/map/g1/` and S3) needs the user's separate go.

## PT4: publish of the g1 add-on (user's go, 2026-12-16)

The user typed the go for PT4 in this window.

### Host: `/tank/map/g1/` (the admin user; no sudo)

| Step | Result |
|---|---|
| check before | no `pagetypes/`, `pagescores/`, `names.json`; the published `relations.json` was byte-identical to the copy the add-on was built from (sha256 `ff25ee47…`) |
| data | `pagetypes/` (15 shards), `pagescores/` (229 shards) and `names.json`, written in one `tar` stream |
| backup | `relations.json` → `relations.pre-pagetype-2026-12-16.json` |
| manifest | the new `relations.json` (9 kinds), moved in place by an atomic rename |
| check after | all 246 files match the local build by sha256 |

`/tank/map/current` stays `g1` and was not touched.

### S3 `map/g1/`

The upload follows "Map publish" in `infra/README.md`, with the operator SSO profile.

| Order | Objects | Headers |
|---|---|---|
| 1 | 244 `.bin` files (`pagetypes/`, `pagescores/`), `gzip -9 -n` (260 KB + 3.4 MB) | `application/octet-stream`, `Content-Encoding: gzip`, `public, max-age=31536000, immutable` |
| 2 | `names.json`, raw | `application/json`, immutable |
| 3 | `relations.json`, raw, LAST (2,666 bytes) | `application/json`, `no-cache` |
| 4 | CloudFront invalidation of `/map/g1/relations.json` only | completed |

There was no `--delete`, and `map/current.json` was not touched.

### Check through CloudFront

| Item | Result |
|---|---|
| `relations.json` | byte-identical to the new file; 9 kinds |
| `names.json`, `pagetypes/0.bin`, `pagetypes/14.bin`, `pagescores/0.bin`, `pagescores/228.bin` | byte-identical after decompression |
| `.bin` headers | gzip, octet-stream, immutable |
| `lookup.bin` | 403 (still blocked) |

**Old web builds:** a web build without the page-type code reads only the relation kinds it
knows (the `KNOWN` allowlist in `data.ts`). The new `relations.json` therefore has no effect
on it.

**Rollback:** upload `relations.pre-pagetype-2026-12-16.json` as `map/g1/relations.json`
(no-cache) and invalidate that path. The add-on files can stay: nothing reads them without
the manifest entries.
