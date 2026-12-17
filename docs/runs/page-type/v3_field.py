import json, sys, numpy as np
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
N = 934834
X = np.fromfile("features.f32", np.float32).reshape(N, len(PT.FEATURES))
P = np.fromfile("payload.i32", np.int32).reshape(N, 4)
prim, flags, S = PT.combine(np.load("r3_prob.npy"), X, P)
np.save("v3_prim.npy", prim); np.save("v3_flags.npy", flags); np.save("v3_scores.npy", S)
c = np.bincount(prim, minlength=9)
for k in range(9): print(f"{k} {PT.PRIMARY_NAMES[k]:22} {c[k]:8,} {100*c[k]/N:6.2f} %")
print("bad text layer flag:", int(((flags >> PT.BAD_TEXT_BIT) & 1).sum()), "; any type flag:", int(((flags >> 5) & 0x7f).astype(bool).sum()))
