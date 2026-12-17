import json, sys, numpy as np
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
S = json.load(open("pt2_sample.json")); L = {}
for b in range(4):
    for line in open(f"labels_b{b}.jsonl"):
        if line.strip(): r = json.loads(line); L[r["sid"]] = r
NAME = {n: k for k, n in enumerate(PT.TYPE_NAMES)}
rows = np.array([o["row"] for o in S]); y = np.array([NAME[L[o["sid"]]["label"]] for o in S])
uni = np.array([o["kind"] == "uniform" for o in S])
V = np.load("visual.npy")[rows]; prim = np.load("prim.npy")[rows]
Sc = np.load("scores.npy")[rows].astype(float) / 255
col = {k: j for j, k in enumerate(PT.SCORE_ORDER)}
def rep(name, pred):
    print(f"{name:55} all {np.mean(pred==y):.3f}  uniform {np.mean(pred[uni]==y[uni]):.3f}")
rep("current rules", prim)
rep("visual classifier argmax only", V.argmax(1))
for t in (0.5, 0.6, 0.7):
    p = np.where(V.max(1) >= t, V.argmax(1), prim); rep(f"visual if p>={t} else rules", p)
# noise -> visual; mixed -> visual
p = prim.copy(); m = np.isin(p, [PT.NOISE, PT.MIXED]); p[m] = V[m].argmax(1); rep("noise/mixed -> visual argmax", p)
# strong text types only when score >= 0.8, else visual
strong = np.zeros(len(S), bool)
for k in (PT.FORMS, PT.FRONT, PT.REFS, PT.CODE):
    strong |= (prim == k) & (Sc[:, col[k]] >= 0.8)
for t in (0.5, 0.6):
    p = np.where(strong, prim, np.where(V.max(1) >= t, V.argmax(1), np.where(np.isin(prim, [PT.NOISE, PT.MIXED]), V.argmax(1), prim)))
    rep(f"strong text (>=0.8) else visual>={t} else rules", p)
