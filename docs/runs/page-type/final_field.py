"""Final field v1 (model r2, 7 primary types + flags) for all g1 pages."""
import json, sys, numpy as np
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
N = 934834
X = np.fromfile("features.f32", np.float32).reshape(N, len(PT.FEATURES))
P = np.fromfile("payload.i32", np.int32).reshape(N, 4)
prim, flags, S = PT.combine(np.load("r2_prob.npy"), X, P)
field = (prim.astype(np.uint16) | flags)
assert np.all((field & 0xF) == prim)
np.save("final_field.npy", field); np.save("final_scores.npy", S)
c = np.bincount(prim, minlength=8)
for k in range(8): print(f"{k} {PT.PRIMARY_NAMES[k]:22} {c[k]:8,} {100*c[k]/N:6.2f} %")
for b, name in PT.FLAG_NAMES.items(): print(f"flag bit {b:2} {name:22} {int(((flags >> b) & 1).sum()):8,}")
