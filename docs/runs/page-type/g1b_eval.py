import json, math, sys
from collections import Counter, defaultdict
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
S = {o["sid"]: o for o in json.load(open("g1b_sample.json"))}
L = {}
for b in range(4):
    for line in open(f"g1bimg/labels_gb{b}.jsonl"):
        if line.strip():
            r = json.loads(line); L[r["sid"]] = r
assert set(L) == set(S), (len(L), set(S) - set(L))
NAME = {n: k for k, n in enumerate(PT.TYPE_NAMES)}
NAME["unreadable"] = 0
def wilson(x, n, z=1.96):
    if n == 0: return (float("nan"),) * 2
    p = x / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h
def ok(o, lab):  # correct if the label equals the prediction; "mixed" pred counts if the label is in flags or mixed
    return NAME[lab["label"]] == o["pred"]
rows = []
tot_x = tot_n = 0
print("| Predicted type | n | correct | precision | Wilson 95 % | labels given |")
print("|---|---:|---:|---:|---|---|")
for k in range(1, 12):
    xs = [(o, L[s]) for s, o in S.items() if o["kind"] == "stratum" and o["pred"] == k]
    x = sum(ok(o, l) for o, l in xs); n = len(xs); tot_x += x; tot_n += n
    lo, hi = wilson(x, n)
    got = Counter(l["label"] for o, l in xs).most_common(4)
    print(f"| {PT.TYPE_NAMES[k]} | {n} | {x} | {x/n:.2f} | [{lo:.2f}, {hi:.2f}] | " + ", ".join(f"{a} {b}" for a, b in got) + " |")
lo, hi = wilson(tot_x, tot_n)
print(f"\nstrata overall: {tot_x}/{tot_n} = {tot_x/tot_n:.3f} [{lo:.2f}, {hi:.2f}]")
U = [(o, L[s]) for s, o in S.items() if o["kind"] == "uniform"]
x = sum(ok(o, l) for o, l in U); lo, hi = wilson(x, len(U))
print(f"uniform {len(U)}: accuracy {x}/{len(U)} = {x/len(U):.3f} [{lo:.2f}, {hi:.2f}]; predicted unknown {sum(o['pred']==0 for o,l in U)}")
print("uniform errors:", [(PT.TYPE_NAMES[o["pred"]], l["label"]) for o, l in U if not ok(o, l)])
allp = [(o, L[s]) for s, o in S.items()]
x = sum(ok(o, l) for o, l in allp); print(f"all 200: {x}/200 = {x/200:.3f}")
print("unsure:", sum(1 for l in L.values() if l.get("unsure")))
conf = defaultdict(Counter)
for o, l in allp: conf[PT.TYPE_NAMES[o["pred"]]][l["label"]] += 1
json.dump({k: dict(v) for k, v in conf.items()}, open("g1b_confusion.json", "w"), indent=1)
