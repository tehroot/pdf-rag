import json, sys, numpy as np
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
N = 934834
X = np.fromfile("features.f32", np.float32).reshape(N, len(PT.FEATURES))
P = np.fromfile("payload.i32", np.int32).reshape(N, 4)
prob = np.load("r1_prob.npy")
prim, flags, S = PT.combine(prob, X, P)
np.save("r1_prim.npy", prim); np.save("r1_flags.npy", flags); np.save("r1_scores.npy", S)
c = np.bincount(prim, minlength=14)
for k in range(14):
    if c[k]: print(f"{k:2} {PT.TYPE_NAMES[k]:20} {c[k]:8,} {100*c[k]/N:6.2f} %")
print("flag bad text layer:", int(((flags >> (PT.NOISE + 3)) & 1).sum()), " pages with any flag:", int((flags > 0).sum()))
print("max-prob quantiles", np.percentile(prob.max(1), [5, 10, 25, 50]).round(2))
