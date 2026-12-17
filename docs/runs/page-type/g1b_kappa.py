import json, math, sys
from collections import Counter
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
U = json.load(open("g1b_user_labels.json"))
S = {o["sid"]: o for o in json.load(open("g1b_sample.json"))}
L = {}
for b in range(4):
    for line in open(f"g1bimg/labels_gb{b}.jsonl"):
        if line.strip():
            r = json.loads(line); L[r["sid"]] = r
pairs = [(L[s]["label"], L[s]["label"] if v == "agree" else v) for s, v in U.items()]
n = len(pairs); po = sum(a == b for a, b in pairs) / n
ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / n / n
kappa = (po - pe) / (1 - pe)
print(f"checked {n}; agree {sum(a==b for a,b in pairs)}; p_o {po:.3f}; kappa {kappa:.3f}")
unsure = [s for s in U if L[s].get("unsure")]
print("agreement on unsure", sum(U[s] == 'agree' or U[s] == L[s]['label'] for s in unsure), "/", len(unsure),
      "; on the others", sum(U[s] == 'agree' or U[s] == L[s]['label'] for s in U if s not in unsure), "/", n - len(unsure))
print("changes (labeler -> user):", Counter((a, b) for a, b in pairs if a != b).most_common())
# corrected labels: the user's label where given
NAME = {n_: k for k, n_ in enumerate(PT.TYPE_NAMES)}; NAME["unreadable"] = 0
fixed = {s: (L[s]["label"] if U.get(s, "agree") == "agree" else U[s]) for s in L}
json.dump(fixed, open("g1b_labels_fixed.json", "w"), indent=1)
def wilson(x, n, z=1.96):
    p = x / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h
st = [(o, fixed[s]) for s, o in S.items() if o["kind"] == "stratum"]
x = sum(NAME[l] == o["pred"] for o, l in st); lo, hi = wilson(x, len(st))
print(f"with the user's labels: strata {x}/{len(st)} = {x/len(st):.3f} [{lo:.2f}, {hi:.2f}]")
un = [(o, fixed[s]) for s, o in S.items() if o["kind"] == "uniform"]
x = sum(NAME[l] == o["pred"] for o, l in un); lo, hi = wilson(x, len(un))
print(f"uniform {x}/{len(un)} = {x/len(un):.3f} [{lo:.2f}, {hi:.2f}]")
for k in range(1, 12):
    xs = [(o, l) for o, l in st if o["pred"] == k]
    print(f"  {PT.TYPE_NAMES[k]:20} {sum(NAME[l]==k for o,l in xs)}/{len(xs)}")
