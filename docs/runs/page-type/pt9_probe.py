"""PT9 (plan §3.4): logistic regression on the 320-dim page summaries (M1 export).
Labels (weak): confident rule labels of text pages, blank pages from the image rule,
and the cluster types plots / circuits / photos for low-text pages. Writes visual.npy (N, 14)."""
import json, sys, time
import numpy as np
from sklearn.linear_model import LogisticRegression
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
N = 934834
Z = np.fromfile("summaries.f32", "<f4").reshape(N, 320)
prim = np.load("prim.npy"); S = np.load("scores.npy").astype(np.float32) / 255; ct = np.load("cluster_type.npy")
X = np.fromfile("features.f32", np.float32).reshape(N, len(PT.FEATURES))
P = np.fromfile("payload.i32", np.int32).reshape(N, 4)
is_text = (X[:, PT.F["chars"]] >= 200) & (P[:, 0] != 0)
col = {k: j for j, k in enumerate(PT.SCORE_ORDER)}
lab = np.full(N, -1)
for k in [PT.FORMS, PT.FRONT, PT.REFS, PT.CODE, PT.EQUATIONS, PT.TABLES, PT.NOISE, PT.SUBJECT]:
    lab[is_text & (prim == k) & (S[:, col[k]] >= 0.8)] = k
lab[prim == PT.BLANK] = PT.BLANK
for k in PT.VISUAL_TYPES:
    lab[~is_text & (ct == k)] = k
rng = np.random.default_rng(1234)
tr, te = [], []
for k in np.unique(lab[lab >= 0]):
    idx = rng.permutation(np.flatnonzero(lab == k))[:20000]
    cut = int(0.8 * len(idx)); tr += list(idx[:cut]); te += list(idx[cut:])
tr, te = np.array(tr), np.array(te)
t0 = time.time()
clf = LogisticRegression(max_iter=300, C=1.0, class_weight="balanced")
clf.fit(Z[tr], lab[tr])
acc = (clf.predict(Z[te]) == lab[te]).mean()
print(f"classes {list(clf.classes_)}; train {len(tr)}, held-out {len(te)}, held-out acc {acc:.3f}, {time.time()-t0:.0f} s")
for k in clf.classes_:
    m = lab[te] == k
    print(f"  {PT.TYPE_NAMES[k]:20} held-out recall {(clf.predict(Z[te][m]) == k).mean():.3f}  (n {m.sum()})")
prob = np.zeros((N, 14), np.float32)
for s in range(0, N, 100000):
    prob[s:s+100000][:, clf.classes_] = clf.predict_proba(Z[s:s+100000])
np.save("visual.npy", prob)
json.dump({"classes": [int(k) for k in clf.classes_], "train": len(tr), "heldout": len(te),
           "heldout_acc": float(acc)}, open("pt9.json", "w"))
