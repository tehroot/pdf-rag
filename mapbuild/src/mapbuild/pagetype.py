"""Page type (plan docs/plans/page-type-v1.md): features of the chunk text of a page.

PT1 part: the per-page feature counts. They are additive: a chunk adds its counts to each
page in [p, q], divided by the number of pages it spans. The rules (scores s_k, primary
type, flags) work on the summed counts; they live in score() below and are tuned on the
labeled sample (PT2).

Only the standard library here; numpy is used by the callers.
"""
import re

PAGE_TYPE_VERSION = 1

# Type codes (plan §2).
UNKNOWN, SUBJECT, FORMS, FRONT, REFS, CODE, EQUATIONS, TABLES, PLOTS, CIRCUITS, PHOTOS, \
    BLANK, NOISE, MIXED = range(14)
TYPE_NAMES = ["unknown", "subject text", "forms", "front matter", "references", "code",
              "equations", "tables", "plots", "circuits / diagrams", "photos / figures",
              "blank", "OCR noise", "mixed"]
# Order of the 12 score bytes (CMPS, plan §5.1): k = 2..12, then subject text.
SCORE_ORDER = [FORMS, FRONT, REFS, CODE, EQUATIONS, TABLES, PLOTS, CIRCUITS, PHOTOS, BLANK,
               NOISE, SUBJECT]

FEATURES = [
    "chunks",        # chunk share on the page
    "chars", "alpha", "digits", "upper", "math",
    "lines", "short_lines", "num_lines", "code_lines", "dot_leaders",
    "tokens", "code_tokens", "ref_hits", "form_hits", "front_hits", "eq_words",
    "caption_hits", "vocab_checked", "oov_tokens", "ref_lines",
    "short_tokens",  # tokens of 1-2 letters (OCR noise: "s-i", "ill", "oo")
]
F = {n: i for i, n in enumerate(FEATURES)}

TOKEN = re.compile(r"[A-Za-z]+")
CODE_WORDS = frozenset("""begin end int return print printf fprintf write read call subroutine
    goto continue format dimension integer real double float char void include define def
    endif elseif then while procedure var const struct static unsigned bool true false null nil
    stop common implicit setq setf defun defrule lambda pragma entity downto inout generic port
    architecture signal elsif println sizeof malloc free typedef extern enddo endwhile""".split())
CODE_LINE = re.compile(
    r"(;\s*$|\{\s*$|^\s*\}|^\s*(if|for|while|do|end|begin|return|call|goto|subroutine|function|"
    r"procedure|int|void|char|real|integer|dimension|common|continue|print|write|read|format|"
    r"#include|#define|else|elsif|endif)\b|^\s*\d+\s+(continue|format)\b|:=)", re.I)
REF_PATTERNS = [re.compile(p, re.I) for p in (
    r"\bvol\.?\s*\d", r"\bpp\.?\s*\d", r"\bet\s+al\b", r"\(\s*(?:19|20)\d\d[a-z]?\s*\)",
    r"\bproc(?:eedings)?\b", r"\bjournal\b", r"\bconference\b", r"\btrans(?:actions)?\.?\s",
    r"\bpress\b", r"\bpublish(?:er|ers|ing)\b", r"https?://", r"\bieee\b", r"\bin:\s",
    r"\bsymposium\b", r"\bibid\b")]
REF_LINE = re.compile(r"^\s*(\[\d+\]|\d{1,3}\.\s+[A-Z][a-z]+,\s*[A-Z]\.|[A-Z][a-z]+,\s*[A-Z]\.\s*[A-Z]?\.?,?)")
FORM_STRONG = [re.compile(p, re.I) for p in (
    r"report\s+documentation\s+page", r"dd\s*form\s*1473", r"standard\s+form\s+298",
    r"approved\s+for\s+public\s+release", r"distribution\s+statement", r"distribution\s+unlimited",
    r"security\s+classification\s+of\s+this\s+page", r"omb\s+no\.?\s*0704", r"public\s+reporting\s+burden",
    r"defense\s+technical\s+information\s+center", r"cameron\s+station", r"distribution\s+list",
    r"no\.\s+of\s+copies", r"\battn\b", r"this\s+report\s+has\s+been\s+reviewed",
    r"destroy\s+this\s+report", r"do\s+not\s+return\s+it\s+to\s+the\s+originator",
    r"sponsoring\s*/\s*monitoring", r"performing\s+organization", r"supplementary\s+notes",
    r"accession\s+for", r"unannounced", r"availability\s+codes", r"downgrad")]
FORM_WEAK = [re.compile(p, re.I) for p in (r"\bunclassified\b", r"\bclassified\b", r"\bcontract\b")]
FRONT_PATTERNS = [re.compile(p, re.I) for p in (
    r"table\s+of\s+contents", r"\bcontents\b", r"list\s+of\s+(?:figures|tables|illustrations|symbols|abbreviations|acronyms)",
    r"acknowledg", r"intentionally\s+(?:left\s+)?blank", r"partial\s+fulfillment",
    r"thesis\s+advisor", r"master\s+of\s+science", r"doctor\s+of\s+philosophy", r"\bpreface\b",
    r"\bforeword\b", r"\bnomenclature\b", r"\bglossary\b", r"approved\s+by", r"\bvita\b",
    r"executive\s+summary")]
DOT_LEADER = re.compile(r"(?:\.\s?){5,}\s*(?:\d+|[ivxlc]+)\b|_{8,}", re.I)
EQ_WORDS = re.compile(r"\beqs?\.\s*\(?\d|\bequations?\b|\btheorem\b|\blemma\b|\bproof\b", re.I)
CAPTION = re.compile(r"\b(?:fig(?:ure)?\.?|plate|photo(?:graph)?)\s*[A-Z]?[-.]?\d+", re.I)
MATH_CHARS = frozenset("=+−×÷±∫∑∏√∂∇≤≥≈∞∝αβγδεζηθικλμνξπρστυφχψωΓΔΘΛΞΠΣΦΨΩ^∈⊂∀∃")
NUMTOK = re.compile(r"^[-+]?[\d.,]+%?$")


def text_features(text, vocab=None):
    """Counts for one chunk text. vocab: set of known lower-case words (or None: no OOV)."""
    v = [0.0] * len(FEATURES)
    v[F["chunks"]] = 1.0
    v[F["chars"]] = len(text)
    a = d = u = m = 0
    for ch in text:
        if ch.isalpha():
            a += 1
            if ch.isupper():
                u += 1
        elif ch.isdigit():
            d += 1
        if ch in MATH_CHARS:
            m += 1
    v[F["alpha"]], v[F["digits"]], v[F["upper"]], v[F["math"]] = a, d, u, m
    lines = [ln for ln in text.split("\n") if ln.strip()]
    v[F["lines"]] = len(lines)
    for ln in lines:
        s = ln.strip()
        if len(s) < 25:
            v[F["short_lines"]] += 1
        parts = s.split()
        if len(parts) >= 3 and sum(1 for x in parts if NUMTOK.match(x)) >= 0.5 * len(parts):
            v[F["num_lines"]] += 1
        if CODE_LINE.search(ln):
            v[F["code_lines"]] += 1
        if REF_LINE.match(s):
            v[F["ref_lines"]] += 1
    toks = TOKEN.findall(text)
    v[F["tokens"]] = len(toks)
    v[F["short_tokens"]] = sum(1 for x in toks if len(x) <= 2)
    v[F["dot_leaders"]] = len(DOT_LEADER.findall(text))
    low = [t.lower() for t in toks]
    v[F["code_tokens"]] = sum(1 for t in low if t in CODE_WORDS)
    v[F["ref_hits"]] = sum(len(p.findall(text)) for p in REF_PATTERNS)
    v[F["form_hits"]] = (sum(len(p.findall(text)) for p in FORM_STRONG)
                         + 0.3 * sum(len(p.findall(text)) for p in FORM_WEAK))
    v[F["front_hits"]] = sum(len(p.findall(text)) for p in FRONT_PATTERNS)
    v[F["eq_words"]] = len(EQ_WORDS.findall(text))
    v[F["caption_hits"]] = len(CAPTION.findall(text))
    if vocab is not None:
        chk = [t for t in low if len(t) >= 3]
        v[F["vocab_checked"]] = len(chk)
        v[F["oov_tokens"]] = sum(1 for t in chk if t not in vocab)
    return v


def vocab_tokens(text):
    """Lower-case tokens of 3+ letters, for the vocabulary pass."""
    return [t.lower() for t in TOKEN.findall(text) if len(t) >= 3]


# ---------------------------------------------------------------- scores and type (PT1, §3.3)

# Thresholds: first values from the step-1 categories (PT1); tuned on the labeled sample (PT2).
PARAMS = {
    "text_min_chars": 200,     # A: text rules need this much text and text_quality >= 1
    "tau": 0.5,                # primary-type threshold
    "phi": 0.3,                # flag threshold
    "delta": 0.1,              # top-two margin for "mixed"
    "blank_bpp": 0.013,        # image bytes per pixel below this ...
    "blank_bpp_soft": 0.02,    # ... score 1 at blank_bpp, 0 at blank_bpp_soft
    "blank_max_chars": 40,     # ... and at most this much text
}
TEXT_TYPES = [FORMS, FRONT, REFS, CODE, EQUATIONS, TABLES, NOISE]
VISUAL_TYPES = [PLOTS, CIRCUITS, PHOTOS]


def _clip(x):
    import numpy as np
    return np.clip(x, 0.0, 1.0)


def text_scores(X):
    """X: (n, len(FEATURES)) summed counts. Returns {type: s_k} for the text types and
    subject text, each an (n,) float array in [0, 1]."""
    import numpy as np
    g = lambda n: X[:, F[n]].astype(np.float64)
    lines = np.maximum(g("lines"), 1)
    tok = np.maximum(g("tokens"), 1)
    ch = np.maximum(g("chars"), 1)
    s = {
        FORMS: _clip(g("form_hits") / 2.0),
        FRONT: _clip((g("front_hits") + g("dot_leaders") / 2.0) / 2.0),
        REFS: _clip(0.7 * (g("ref_hits") / lines) / 0.2 + 0.3 * (g("ref_lines") / lines) / 0.1),
        CODE: _clip(0.7 * (g("code_lines") / lines) / 0.15 + 0.3 * (g("code_tokens") / tok) / 0.05),
        EQUATIONS: _clip((g("math") / ch) / 0.02),
        TABLES: _clip((g("num_lines") / lines) / 0.3),
        NOISE: _clip(0.7 * np.maximum(g("short_tokens") / tok - 0.4, 0) / 0.35
                     + 0.3 * np.maximum(g("oov_tokens") / np.maximum(g("vocab_checked"), 1) - 0.1, 0) / 0.25),
    }
    top = np.max(np.stack([s[k] for k in TEXT_TYPES]), axis=0)
    s[SUBJECT] = _clip(g("chars") / 800.0) * (1.0 - top)
    return s


def classify(X, payload, cluster_type=None, visual=None, params=None):
    """Primary type (u8), flags (u16 bits 5..15) and the 12 scores (n, 12) u8.

    X: features (n, len(FEATURES)); payload: (n, 4) int (text_quality, image bytes,
    width, height; -1 = missing); cluster_type: optional (n,) type code from the visual
    clusters (the category of a page-type topic, else of a page-type region; 0 = none);
    visual: optional (n, 14) class probabilities of the visual classifier (§3.4), one
    column per type code.
    """
    import numpy as np
    p = dict(PARAMS, **(params or {}))
    n = len(X)
    s = text_scores(X)
    chars = X[:, F["chars"]]
    tq = payload[:, 0]
    bpp = payload[:, 1] / np.maximum(payload[:, 2].astype(np.float64) * payload[:, 3], 1)
    s[BLANK] = np.where(chars <= p["blank_max_chars"],
                        _clip((p["blank_bpp_soft"] - bpp) / (p["blank_bpp_soft"] - p["blank_bpp"])), 0.0)
    prob = np.zeros((n, 14)) if visual is None else np.asarray(visual, np.float64)
    ct = np.zeros(n, np.int64) if cluster_type is None else np.asarray(cluster_type, np.int64)
    for k in VISUAL_TYPES:
        s[k] = np.maximum(np.where(ct == k, 1.0, 0.0), prob[:, k])
    S = np.stack([s[k] for k in SCORE_ORDER], axis=1)                  # (n, 12)

    is_text = (chars >= p["text_min_chars"]) & (tq != 0)
    tx = np.stack([s[k] for k in TEXT_TYPES], axis=1)
    order = np.argsort(-tx, axis=1)
    best = tx[np.arange(n), order[:, 0]]
    second = tx[np.arange(n), order[:, 1]]
    tbest = np.asarray(TEXT_TYPES)[order[:, 0]]
    prim = np.full(n, UNKNOWN, np.uint8)
    # A: text pages
    a_type = np.where(best >= p["tau"], tbest, SUBJECT)
    a_type = np.where((best >= p["tau"]) & (second >= p["tau"]) & (best - second < p["delta"]), MIXED, a_type)
    prim[is_text] = a_type[is_text]
    # B: low-text pages: blank, else a strong text rule on the little text, else the
    # cluster type, else the visual classifier, else unknown
    low = ~is_text
    vbest = np.argmax(prob, axis=1)
    vmax = prob.max(axis=1)
    b_type = np.where(s[BLANK] >= 0.5, BLANK,
             np.where((best >= p["tau"]) & (chars > p["blank_max_chars"]), tbest,
             np.where(ct > 0, ct,
             np.where(vmax >= p["tau"], vbest, UNKNOWN))))
    prim[low] = b_type[low]
    flags = np.zeros(n, np.uint16)
    for k in range(FORMS, NOISE + 1):
        flags |= np.where((s[k] >= p["phi"]) & (prim != k), 1 << (k + 3), 0).astype(np.uint16)
    scores_u8 = np.rint(S * 255).astype(np.uint8)
    return prim, flags, scores_u8


# ---------------------------------------------------------------- field v1 (user decisions 2026-12-16)

# The classifier (model r2) has 11 fine classes (codes 1..11 above). The published field
# has 7 primary types (run doc rounds 3-5): forms + front matter merge; plots + circuits +
# photos = figure; equations is a flag on subject text, not a primary type. The fine
# probabilities stay in the 12 score bytes.
P_UNKNOWN, P_SUBJECT, P_FRONT_FORMS, P_REFS, P_CODE, P_TABLES, P_FIGURE, P_BLANK = range(8)
PRIMARY_NAMES = ["unknown", "subject text", "forms / front matter", "references", "code", "tables",
                 "figure", "blank"]
PRIMARY_OF_CLASS = {SUBJECT: P_SUBJECT, EQUATIONS: P_SUBJECT, FORMS: P_FRONT_FORMS, FRONT: P_FRONT_FORMS,
                    REFS: P_REFS, CODE: P_CODE, TABLES: P_TABLES, PLOTS: P_FIGURE, CIRCUITS: P_FIGURE,
                    PHOTOS: P_FIGURE, BLANK: P_BLANK}
EQUATIONS_BIT = 11  # flag "equations on the page"
BAD_TEXT_BIT = 15   # flag "bad text layer" (the former OCR-noise type)
# u16 layout: bits 0-3 primary (0-7), bit 4 reserved, bits 5-10 flags for the primary types
# 2-7 (bit = type + 3), bit 11 equations, bits 12-14 reserved, bit 15 bad text layer.
FLAG_NAMES = {5: "forms / front matter", 6: "references", 7: "code", 8: "tables", 9: "figure",
              10: "blank", 11: "equations", 15: "bad text layer"}


# ---------------------------------------------------------------- R1: classifier output -> field

def combine(prob, X, payload, min_prob=0.3, flag_prob=0.25, noise_flag=0.5):
    """Field v1 from the classifier (run doc docs/runs/page-type/README.md, rounds 2-3).

    prob: (n, 14) class probabilities of the fine classes 1..11.
    Primary: the primary type (PRIMARY_NAMES) with the largest summed class probability;
    UNKNOWN when that sum < min_prob. Flags: each other primary type 2..7 with a summed
    probability >= flag_prob (bit type + 3); EQUATIONS_BIT when the equations class
    probability >= flag_prob; BAD_TEXT_BIT when the text noise score >= noise_flag. Scores (12 bytes, SCORE_ORDER): the fine probabilities; for OCR noise the
    text score.
    """
    import numpy as np
    prob = np.asarray(prob, np.float64)
    n = len(prob)
    G = np.zeros((n, len(PRIMARY_NAMES)))
    for c, pt in PRIMARY_OF_CLASS.items():
        G[:, pt] += prob[:, c]
    best = G.argmax(axis=1)
    prim = np.where(G.max(axis=1) >= min_prob, best, P_UNKNOWN).astype(np.uint8)
    flags = np.zeros(n, np.uint16)
    for k in range(P_FRONT_FORMS, P_BLANK + 1):
        flags |= np.where((G[:, k] >= flag_prob) & (prim != k), 1 << (k + 3), 0).astype(np.uint16)
    flags |= np.where(prob[:, EQUATIONS] >= flag_prob, 1 << EQUATIONS_BIT, 0).astype(np.uint16)
    noise = text_scores(X)[NOISE]
    flags |= np.where(noise >= noise_flag, 1 << BAD_TEXT_BIT, 0).astype(np.uint16)
    S = np.stack([noise if k == NOISE else prob[:, k] for k in SCORE_ORDER], axis=1)
    return prim, flags, np.rint(np.clip(S, 0, 1) * 255).astype(np.uint8)


# ---------------------------------------------------------------- subject labels (PT2b, §6.2)

# Label terms that name a page type, not a subject: the word lists of the step-1 run doc
# (docs/runs/corpus-map-labels/classify.py) plus filler words. Removed from the subject
# labels; the OCR-noise pattern is removed too.
PAGE_TYPE_TERMS = frozenset("""begin end int return print printf write read call subroutine subroutines routine
    routines fortran goto continue format dimension integer real double float char void include def endif
    elseif then while procedure var const struct static unsigned bool true false null nil stop common
    implicit div mod loop setq setf defrule define assert pragma compiler linker directive entity downto
    inout generic port component declaration declarations identifier expr clause syntax file files sqrt
    zeros rcs calling calls mapset synopsis
    vol pp proc proceedings journal journals conference symp symposium trans transactions ieee acm phys appl
    lett rev society press wiley mcgraw-hill springer elsevier academic publishers publishing york editor eds
    isbn bibliography bibuography references reference cited http www accessed retrieved html pdf com org
    online january february march april may june july august september october november december monterey
    unclassified classified confidential secret distribution unlimited approved release public attn security
    classification abstract report documentation ntis dtic omb form sponsoring monitoring contract grant
    statement supplementary notes controlling downgrading declassify declassified office agency authority
    authorized requests limitation gov government reviewing gathering collection compilation burden mailing
    notify addressee destroy obligations contractual notices patented invention rights permission conveying
    manufacture sell thereto prepared investigator corp corporation company box avenue street road suite
    copies number numb date subgroup identify entered keywords availability codes dist special accession
    agencies dtd ltr materiel
    thesis theses advisor degree fulfillment faculty submitted graduate school dissertation chapter chapters
    introduction overview summary conclusions conclusion recommendations appendix appendices contents list
    illustrations acronyms abbreviations nomenclature symbols glossary acknowledgments thank thanks gratitude
    appreciation encouragement patience wife vita preface foreword intentionally blank page copy microcopy
    vii viii xii xiii xiv vi- index captain usaf afit postgraduate presents discusses professor department
    listing
    figure figures fig figs gure plot plots shown shows showing versus histogram histograms photograph photo
    illus left right curve curves
    table tables total values value sec deg yes item items cumulative mean sigma std min max units
    equation equations eq eqs sin cos exp integral integrals integrand substituting substitute rewrite
    yields gives given expression term terms form solution let proof theorem lemma
    data used using use results result time number new based high low test tests research technical
    information system systems program development study work""".split())


def is_noise_term(t):
    """OCR-noise label term (step 1): <= 2 distinct letters and length >= 3, 1-2 letter parts
    split by hyphens, or a trailing hyphen."""
    if t in ("add", "odd", "egg"):
        return False
    letters = t.replace("-", "")
    if len(letters) >= 3 and len(set(letters)) <= 2:
        return True
    if re.fullmatch(r"[a-z]{1,2}(-+[a-z]{1,2})+-?", t):
        return True
    return t.endswith("-")


def is_page_type_term(t):
    return t in PAGE_TYPE_TERMS or is_noise_term(t)
