"""PT2b names (plan §6.1-6.2, rule in the run doc): regions and topics from the v1 field
and the subject labels."""
import json, sys
import numpy as np
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
N = 934834
field = np.load("final_field.npy"); prim = (field & 0xF).astype(int)
cl = np.load("cluster.npz"); topic = cl["topic"].astype(int); rot = cl["region_of_topic"].astype(int)
region = rot[topic]
old = json.load(open("meta.json")) if False else json.load(open("../maplabels/meta.json"))
sub = json.load(open("rung1/labels_subject.json"))
VOCAB = set(open("vocab.txt").read().split()[:30000])
clean = lambda terms: [w for w in terms if w in VOCAB or "-" in w and all(p in VOCAB for p in w.split("-") if p)]
sub = {"regions": [clean(x) for x in sub["regions"]], "topics": [clean(x) for x in sub["topics"]]}
def mix(mask):
    c = np.bincount(prim[mask], minlength=8) / max(mask.sum(), 1)
    order = np.argsort(-c)
    return c, order
S = np.load("final_scores.npy")
COL = {k: j for j, k in enumerate(PT.SCORE_ORDER)}
FIG = [(PT.PLOTS, "plots"), (PT.CIRCUITS, "circuits / diagrams"), (PT.PHOTOS, "photos / figures")]
def type_part(mask):
    """Type words of a name: one non-subject type >= 50 %, or two types >= 25 % each with a
    sum >= 50 %. "figure" is replaced by its dominant fine kind (scores of the figure pages)."""
    c, order = mix(mask)
    def word(k):
        if k != PT.P_FIGURE:
            return PT.PRIMARY_NAMES[k]
        fm = mask & (prim == PT.P_FIGURE)
        sums = [S[fm, COL[f]].astype(float).sum() for f, _ in FIG]
        return FIG[int(np.argmax(sums))][1]
    cand = [k for k in order if k not in (PT.P_SUBJECT, PT.P_UNKNOWN)]
    if cand and c[cand[0]] >= 0.5:
        return word(cand[0]), c
    if len(cand) >= 2 and c[cand[0]] >= 0.25 and c[cand[1]] >= 0.25 and c[cand[0]] + c[cand[1]] >= 0.5:
        return word(cand[0]) + " / " + word(cand[1]), c
    return None, c
def name(mask, terms, k=3):
    tn, c = type_part(mask)
    t = ", ".join(terms[:k]) if len(terms) >= 2 else ""
    return tn, t, c
regions, topics = [], []
for r in old["regions"]:
    m = region == r["id"]
    tn, t, c = name(m, sub["regions"][r["id"]])
    regions.append({"id": r["id"], "pages": int(m.sum()), "old": r["terms"][:6], "type": tn, "subject": t,
                    "name": ((tn if tn in ("forms / front matter", "blank") else f"{tn} · {', '.join(sub['regions'][r['id']][:2])}") if tn else t), "mix": {PT.PRIMARY_NAMES[k]: round(float(c[k]), 2) for k in np.argsort(-c)[:3]}})
DOCSUB = json.load(open("rung1/labels_docsubject.json"))["topics"]
for tp in old["topics"]:
    m = topic == tp["id"]
    tn, _, c = type_part(m) + (None,) if False else (lambda r: (r[0], None, r[1]))(type_part(m))
    terms = DOCSUB[tp["id"]] if tn else sub["topics"][tp["id"]]
    t = ", ".join(terms[:3]) if len(terms) >= 2 else ""
    if tn and tn.split(" / ")[0] in ("forms / front matter", "forms", "blank") or tn in ("forms / front matter", "blank"):
        t = ""   # boilerplate pages: the subject of their documents is not theirs
    topics.append({"id": tp["id"], "region": tp["region"], "pages": int(m.sum()), "old": tp["terms"][:6],
                   "type": tn, "name": (f"{tn} · {t}" if tn and t else (tn or t or "(no subject terms)"))})
json.dump({"regions": regions, "topics": topics}, open("pt2b_names.json", "w"), indent=1)
for r in regions:
    print(f"{r['id']:>2} {r['pages']:6} | {' '.join(r['old']):45.45} | {r['name']:35.35} | {r['mix']}")
