"""Final region verdict from three signals (run doc §3):
  A  label word rule = page-type (>= 5 page-type terms in the 10 label terms)
  B  >= 40 % of the region's pages are in page-type topics (topic word rule)
  C  >= 50 % of the region's pages are low-text (< 200 chars of chunk text start on the page)
page-type if A or B or C; else mixed if the label rule says mixed; else subject.
The category for B-only or C-only regions, and where the images contradict the label rule,
comes from the topic composition and the checked page images (CATEGORY_OVERRIDE)."""
import json
from collections import Counter
c = json.load(open("cls.json")); tc = json.load(open("textcov.json"))
N = 934834
tk = {t["id"]: t for t in c["topics"]}
CATEGORY_OVERRIDE = {
    0: "code listings + OCR noise",      # B; topics 448 (code), 19/145/397/440/467/759 (noise)
    1: "blank pages",                    # C 88 %; images: empty page, 'intentionally left blank'
    12: "plots",                         # C 58 %; image: x-y plot, caption only
    15: "circuit diagrams",              # C 54 %
    16: "photos / scanned figures",      # C 70 %; image: scanned figure; 'confidential' = page stamps
    32: "photos / figures",              # C 55 %; image: photo pair, caption only
}
fin = {}
for r, t in zip(c["regions"], tc["regions"]):
    pt = sum(tk[i]["size"] for i in r["topics"] if tk[i]["kind"] == "page-type") / r["size"]
    low = t["under_200"] / t["pages"]
    A, B, C = r["kind"] == "page-type", pt >= 0.40, low >= 0.50
    kind = "page-type" if (A or B or C) else r["kind"]
    cat = CATEGORY_OVERRIDE.get(r["id"], r["category"].replace("_", " ") if kind != "subject" else "")
    fin[r["id"]] = {"kind": kind, "category": cat, "A": A, "B": B, "C": C,
                    "pt_topics": pt, "low_text": low, "size": r["size"]}
json.dump(fin, open("final.json", "w"), indent=1)
pr = Counter(); cats = Counter()
for f in fin.values():
    pr[f["kind"]] += f["size"]
    if f["kind"] == "page-type": cats[f["category"]] += f["size"]
print("regions", Counter(f["kind"] for f in fin.values()), {k: (v, round(100*v/N, 1)) for k, v in pr.items()})
print("by category", {k: (v, round(100*v/N, 2)) for k, v in cats.most_common()})
x = Counter(); xc = Counter()
for t in c["topics"]:
    rk = fin[t["region"]]["kind"]
    x[(rk, t["kind"])] += t["size"]
    if t["kind"] == "page-type" and rk != "page-type": xc[(rk, t["category"])] += t["size"]
for k, v in sorted(x.items()): print(k, v, round(100*v/N, 2))
print({k: v for k, v in sorted(xc.items())})
print("union", pr["page-type"] + x[("subject", "page-type")] + x[("mixed", "page-type")])
for i, f in fin.items():
    if f["kind"] != "subject": print(i, f["kind"], f["category"], "A" * f["A"] + "B" * f["B"] + "C" * f["C"], f"{100*f['pt_topics']:.0f} {100*f['low_text']:.0f}")
