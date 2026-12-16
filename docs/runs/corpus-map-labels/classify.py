"""Classify corpus-map labels (g1) as page-type or subject with word rules.

Input: meta.json of a generation (topics[].terms/size/region, regions[].terms/size/topics).
Rule per label (the 10 c-TF-IDF terms):
  - each term gets at most one class: a page-type category (MARKERS, first match in
    CATEGORY_ORDER), "noise" (NOISE rule), "filler" (FILLER), else "subject".
  - T = number of page-type terms (all categories + noise).
  - T >= 5 -> page-type (category = the most frequent; tie -> CATEGORY_ORDER)
  - T 3..4 -> mixed
  - T <= 2 -> subject
"""
import json
import re
import sys
from collections import Counter

MARKERS = {
    "code": """begin end int return print printf write read call subroutine subroutines routine
        routines fortran goto continue format dimension integer real double float char void
        include def endif else elseif then while procedure var const struct static unsigned
        bool true false null nil exit stop common implicit div mod loop setq setf defrule define
        assert pragma compiler linker directive entity downto inout generic port component
        declaration declarations identifier expr clause syntax file files sqrt zeros rcs
        calling calls mapset synopsis""",
    "references": """vol pp proc proceedings journal journals conference symp symposium trans
        transactions ieee acm phys appl lett rev society press wiley mcgraw-hill springer
        elsevier academic publishers publishing york editor eds isbn bibliography bibuography
        references reference cited http www accessed retrieved html pdf com org online january
        february march april may june july august september october november december
        monterey""",
    "forms": """unclassified classified confidential secret distribution unlimited approved
        release public attn security classification abstract report documentation ntis dtic omb
        form sponsoring monitoring contract grant statement supplementary notes
        controlling downgrading declassify declassified office agency authority authorized
        requests limitation gov government reviewing gathering collection compilation burden
        mailing notify addressee destroy obligations contractual notices patented invention
        rights permission conveying manufacture sell thereto prepared investigator corp
        corporation company box avenue street road suite copies number numb date subgroup
        identify entered keywords availability codes dist special accession agencies dtd ltr
        materiel""",
    "front_matter": """thesis theses advisor degree fulfillment faculty submitted graduate school
        dissertation chapter chapters introduction overview summary conclusions conclusion
        recommendations appendix appendices contents list illustrations acronyms abbreviations
        nomenclature symbols glossary acknowledgments thank thanks gratitude appreciation
        encouragement patience wife vita preface foreword intentionally blank page copy
        microcopy vii viii xii xiii xiv vi- index captain usaf afit postgraduate presents
        discusses professor department listing""",
    "figures": """figure figures fig figs gure plot plots shown shows showing versus histogram
        histograms photograph photo illus left right curve curves""",
    "tables": """table tables total values value sec deg yes item items cumulative mean sigma std
        min max units""",
    "equations": """equation equations eq eqs sin cos exp integral integrals integrand substituting
        substitute rewrite yields gives given expression term terms form solution let proof
        theorem lemma""",
}
CATEGORY_ORDER = ["code", "references", "forms", "front_matter", "figures", "tables", "equations"]
MARK = {}
for c in CATEGORY_ORDER:
    for w in MARKERS[c].split():
        MARK.setdefault(w, c)

FILLER = set("""data used using use results result time number new based high low test tests
    research technical information system systems program development study work""".split())

NOISE_OK = {"add", "odd", "egg"}


def is_noise(t):
    """OCR noise: letters with <= 2 distinct characters and length >= 3 (ooo, nnnn, ooe, lll);
    1-2 letter parts split by hyphens (s-i, f--s, t-t); or a token that ends in '-' (ad-, oe-)."""
    if t in NOISE_OK:
        return False
    letters = t.replace("-", "")
    if len(letters) >= 3 and len(set(letters)) <= 2:
        return True
    if re.fullmatch(r"[a-z]{1,2}(-+[a-z]{1,2})+-?", t):
        return True
    return t.endswith("-")


def term_class(t):
    if t in MARK:
        return MARK[t]
    if is_noise(t):
        return "noise"
    if t in FILLER:
        return "filler"
    return "subject"


def classify(terms):
    cls = [term_class(t) for t in terms]
    pt = Counter(c for c in cls if c not in ("filler", "subject"))
    n = sum(pt.values())
    if n >= 5:
        order = CATEGORY_ORDER + ["noise"]
        cat = max(pt, key=lambda c: (pt[c], -order.index(c)))
        kind = "page-type"
    elif n >= 3:
        cat, kind = max(pt, key=lambda c: pt[c]), "mixed"
    else:
        cat, kind = "", "subject"
    return {"kind": kind, "category": cat, "n_type_terms": n, "classes": cls,
            "counts": dict(pt)}


if __name__ == "__main__":
    m = json.load(open(sys.argv[1]))
    out = {"regions": [], "topics": []}
    for r in m["regions"]:
        out["regions"].append({"id": r["id"], "size": r["size"], "terms": r["terms"],
                               "topics": r["topics"], **classify(r["terms"])})
    for t in m["topics"]:
        out["topics"].append({"id": t["id"], "region": t["region"], "size": t["size"],
                              "terms": t["terms"], **classify(t["terms"])})
    json.dump(out, open(sys.argv[2], "w"), indent=1)
