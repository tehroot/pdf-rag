"""Re-score G1 on the g1b sample with the r2 model and the corrected labels
(user > re-check > original). The sample was stratified by the r1 prediction."""
import glob, json, math, sys
from collections import Counter
import numpy as np
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
N = 934834
NAME = {n: k for k, n in enumerate(PT.TYPE_NAMES)}; NAME["unreadable"] = 0
S = json.load(open("g1b_sample.json"))
L = {}
for b in range(4):
    for line in open(f"g1bimg/labels_gb{b}.jsonl"):
        if line.strip(): r = json.loads(line); L[r["sid"]] = r["label"]
for f in glob.glob("rc/labels_rc*.jsonl"):
    for line in open(f):
        if line.strip():
            r = json.loads(line)
            if r["sid"] in L: L[r["sid"]] = r["label"]
U = json.load(open("g1b_user_labels.json"))
for s, v in U.items():
    if v != "agree": L[s] = v
X = np.fromfile("features.f32", np.float32).reshape(N, len(PT.FEATURES))
P = np.fromfile("payload.i32", np.int32).reshape(N, 4)
prob = np.load("r2_prob.npy")
prim, flags, Sc = PT.combine(prob, X, P)
np.save("r2_prim.npy", prim); np.save("r2_flags.npy", flags); np.save("r2_scores.npy", Sc)
def wilson(x, n, z=1.96):
    if n == 0: return float("nan"), float("nan")
    p = x / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h
y = np.array([NAME[L[o["sid"]]] for o in S]); rows = np.array([o["row"] for o in S])
p_old = np.array([o["pred"] for o in S]); p_new = prim[rows]
uni = np.array([o["kind"] == "uniform" for o in S]); st = ~uni
for name, p in (("r1 model", p_old), ("r2 model", p_new)):
    x = int((p[st] == y[st]).sum()); lo, hi = wilson(x, int(st.sum()))
    xu = int((p[uni] == y[uni]).sum()); lou, hiu = wilson(xu, int(uni.sum()))
    print(f"{name}: strata {x}/{st.sum()} = {x/st.sum():.3f} [{lo:.2f}, {hi:.2f}]; uniform {xu}/{uni.sum()} = {xu/uni.sum():.3f} [{lou:.2f}, {hiu:.2f}]; all {(p==y).mean():.3f}")
print("r2 precision by predicted type over all 200 pages (n, correct):")
for k in range(1, 12):
    m = p_new == k
    if m.sum(): print(f"  {PT.TYPE_NAMES[k]:20} {int((y[m]==k).sum())}/{int(m.sum())} = {(y[m]==k).mean():.2f}   labels: {Counter(PT.TYPE_NAMES[v] for v in y[m] if v != k).most_common(3)}")
c = np.bincount(prim, minlength=14)
print("r2 field:", {PT.TYPE_NAMES[k]: f"{100*c[k]/N:.2f}%" for k in range(12)})

# coarse merges (R2-like) on the same pages, same r2 predictions
MERGES = {
    "forms+front": {2: 3},
    "forms+front, plots+circuits+photos=figure": {2: 3, 9: 8, 10: 8},
    "forms+front, figures, equations->subject": {2: 3, 9: 8, 10: 8, 6: 1},
}
for name, mp in MERGES.items():
    f = np.vectorize(lambda v: mp.get(int(v), int(v)))
    yy, pp = f(y), f(p_new)
    print(f"{name:45} strata {(pp[st]==yy[st]).mean():.3f}  uniform {(pp[uni]==yy[uni]).mean():.3f}")
