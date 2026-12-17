"""PT1 on the Mac: classify g1 pages from features + payload + the step-1 cluster types."""
import json, sys
import numpy as np
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
fj = json.load(open("features.json")); N = fj["rows"]
assert fj["features"] == PT.FEATURES
X = np.fromfile("features.f32", np.float32).reshape(N, len(PT.FEATURES))
P = np.fromfile("payload.i32", np.int32).reshape(N, 4)
cl = np.load("cluster.npz"); topic = cl["topic"].astype(int); reg = cl["region_of_topic"].astype(int)[topic]
c = json.load(open("cls.json")); fin = {int(k): v for k, v in json.load(open("final.json")).items()}
TOPIC_CAT = {"code": PT.CODE, "references": PT.REFS, "forms": PT.FORMS, "front_matter": PT.FRONT,
             "figures": PT.PHOTOS, "tables": PT.TABLES, "equations": PT.EQUATIONS, "noise": PT.NOISE}
REGION_CAT = {"forms": PT.FORMS, "plots": PT.PLOTS, "code": PT.CODE, "tables": PT.TABLES,
              "equations": PT.EQUATIONS, "references": PT.REFS, "code listings + OCR noise": PT.CODE,
              "photos / scanned figures": PT.PHOTOS, "front matter": PT.FRONT, "blank pages": PT.BLANK,
              "photos / figures": PT.PHOTOS, "circuit diagrams": PT.CIRCUITS}
tt = np.array([TOPIC_CAT[t["category"]] if t["kind"] == "page-type" else 0 for t in c["topics"]])
rt = np.array([REGION_CAT[fin[r]["category"]] if fin[r]["kind"] == "page-type" else 0 for r in range(40)])
ct = np.where(tt[topic] > 0, tt[topic], rt[reg])
vis = np.load("visual.npy") if len(sys.argv) > 1 and sys.argv[1] == "--visual" else None
prim, flags, S = PT.classify(X, P, cluster_type=ct, visual=vis)
np.save("prim.npy", prim); np.save("flags.npy", flags); np.save("scores.npy", S); np.save("cluster_type.npy", ct)
cnt = np.bincount(prim, minlength=14)
for k in range(14):
    print(f"{k:2} {PT.TYPE_NAMES[k]:20} {cnt[k]:8,} {100*cnt[k]/N:6.2f} %")
is_text = (X[:, PT.F["chars"]] >= 200) & (P[:, 0] != 0)
print("text pages", is_text.sum(), "low-text", (~is_text).sum(), "flags set on", (flags > 0).sum())
