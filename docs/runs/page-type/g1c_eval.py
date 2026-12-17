"""G1 for field v1 (merged types) on the fresh sample g1c."""
import glob, json, math, sys
from collections import Counter
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
FINE = {n: k for k, n in enumerate(PT.TYPE_NAMES)}
def merged(label):
    k = FINE.get(label, -1)
    return PT.PRIMARY_OF_CLASS.get(k, -1)          # mixed / unreadable -> -1 (never correct)
S = json.load(open("g1c_sample.json"))
L = {}
for f in glob.glob("g1cimg/labels_hc*.jsonl"):
    for line in open(f):
        if line.strip(): r = json.loads(line); L[r["sid"]] = r
assert len(L) == len(S), len(L)
def wilson(x, n, z=1.96):
    p = x / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h
print("| Predicted type | n | Correct | Precision | Wilson 95 % | Labels given |\n|---|---:|---:|---:|---|---|")
tx = tn = 0
for k in range(1, 9):
    xs = [(o, L[o["sid"]]) for o in S if o["kind"] == "stratum" and o["pred"] == k]
    x = sum(merged(l["label"]) == k for o, l in xs); n = len(xs); tx += x; tn += n
    lo, hi = wilson(x, n)
    got = Counter(l["label"] for o, l in xs).most_common(4)
    print(f"| {PT.PRIMARY_NAMES[k]} | {n} | {x} | {x/n:.2f} | [{lo:.2f}, {hi:.2f}] | " + ", ".join(f"{a} {b}" for a, b in got) + " |")
lo, hi = wilson(tx, tn); print(f"\nstrata {tx}/{tn} = {tx/tn:.3f} [{lo:.2f}, {hi:.2f}]")
U = [(o, L[o["sid"]]) for o in S if o["kind"] == "uniform"]
x = sum(merged(l["label"]) == o["pred"] for o, l in U); lo, hi = wilson(x, len(U))
print(f"uniform {x}/{len(U)} = {x/len(U):.3f} [{lo:.2f}, {hi:.2f}]")
Um = [(o, l) for o, l in U if merged(l["label"]) >= 0]
x2 = sum(merged(l["label"]) == o["pred"] for o, l in Um)
print(f"uniform without mixed/unreadable labels: {x2}/{len(Um)} = {x2/len(Um):.3f}")
print("uniform errors:", [(PT.PRIMARY_NAMES[o["pred"]], l["label"]) for o, l in U if merged(l["label"]) != o["pred"]])
print("unsure:", sum(1 for l in L.values() if l.get("unsure")))
