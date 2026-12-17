"""R1: classifier trained on real labels (1,000 R1 + 200 G1 pages); 5-fold CV; then predict all."""
import glob, json, sys
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.decomposition import PCA
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import StratifiedKFold
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
N = 934834
OUT = "r3" if "--r3" in sys.argv else ("r2" if "--r2" in sys.argv else "r1")
NAME = {n: k for k, n in enumerate(PT.TYPE_NAMES)}
NAME["unreadable"] = -1
X = np.fromfile("features.f32", np.float32).reshape(N, len(PT.FEATURES)).astype(np.float64)
P = np.fromfile("payload.i32", np.int32).reshape(N, 4)
Z = np.fromfile("summaries.f32", "<f4").reshape(N, 320)
g = lambda n: X[:, PT.F[n]]
lines = np.maximum(g("lines"), 1); tok = np.maximum(g("tokens"), 1); ch = np.maximum(g("chars"), 1)
bpp = P[:, 1] / np.maximum(P[:, 2].astype(np.float64) * P[:, 3], 1)
T = np.stack([g("code_lines") / lines, g("code_tokens") / tok, g("ref_hits") / lines, g("ref_lines") / lines,
              np.log1p(g("form_hits")), np.log1p(g("front_hits")), np.log1p(g("dot_leaders")), g("math") / ch,
              g("num_lines") / lines, g("digits") / ch, g("oov_tokens") / np.maximum(g("vocab_checked"), 1),
              g("short_tokens") / tok, g("short_lines") / lines, np.log1p(g("chars")), np.log1p(g("caption_hits")),
              np.log1p(g("eq_words")), (P[:, 0] == 0).astype(float), (P[:, 0] == 1).astype(float),
              np.log(np.maximum(bpp, 1e-4)), (g("chars") < 200).astype(float)], axis=1)
TNAMES = ["code_line_r", "code_tok_r", "ref_per_line", "ref_line_r", "form", "front", "dot", "math_r", "num_line_r",
          "digit_r", "oov_r", "short_tok_r", "short_line_r", "log_chars", "caption", "eq_words", "tq0", "tq1",
          "log_bpp", "low_text"]
# labels
lab = {}
for f in sorted(glob.glob("r1img/labels_rb*.jsonl")):
    for line in open(f):
        if line.strip():
            r = json.loads(line); lab[r["sid"]] = r
RC = {}
for f_ in ([] if OUT == "r1" else sorted(glob.glob("rc/labels_rc*.jsonl"))):
    for line in open(f_):
        if line.strip():
            r = json.loads(line); RC[r["sid"]] = r
for d_ in (lab,):
    for s_, r_ in RC.items():
        if s_ in d_: d_[s_] = r_
R1 = json.load(open("r1_train.json"))
G1 = json.load(open("pt2_sample.json"))
G1L = {}
for b in range(4):
    for line in open(f"labels_b{b}.jsonl"):
        if line.strip():
            r = json.loads(line); G1L[r["sid"]] = RC.get(r["sid"], r)
rows, y, uni, w = [], [], [], []
for o in R1:
    if o["sid"] in lab:
        rows.append(o["row"]); y.append(NAME[lab[o["sid"]]["label"]]); uni.append(o["kind"] == "uniform"); w.append(0.5 if lab[o["sid"]].get("unsure") else 1.0)
for o in G1:
    rows.append(o["row"]); y.append(NAME[G1L[o["sid"]]["label"]]); uni.append(o["kind"] == "uniform"); w.append(0.5 if G1L[o["sid"]].get("unsure") else 1.0)
if OUT == "r3":
    # g1b test pages join training (labels: user > re-check > first label)
    UL = json.load(open("g1b_user_labels.json"))
    GB = {}
    for f_ in sorted(glob.glob("g1bimg/labels_gb*.jsonl")):
        for line in open(f_):
            if line.strip():
                r_ = json.loads(line); GB[r_["sid"]] = RC.get(r_["sid"], r_)
    for o_ in json.load(open("g1b_sample.json")):
        r_ = GB[o_["sid"]]; lab_ = r_["label"] if UL.get(o_["sid"], "agree") == "agree" else UL[o_["sid"]]
        rows.append(o_["row"]); y.append(NAME[lab_]); uni.append(o_["kind"] == "uniform")
        w.append(1.0 if o_["sid"] in UL else (0.5 if r_.get("unsure") else 1.0))
    # focused round
    FS = {x["sid"]: x for x in json.load(open("r3_focus.json"))}
    for f_ in sorted(glob.glob("r3img/labels_fb*.jsonl")):
        for line in open(f_):
            if line.strip():
                r_ = json.loads(line)
                rows.append(FS[r_["sid"]]["row"]); y.append(NAME[r_["label"]]); uni.append(False)
                w.append(0.5 if r_.get("unsure") else 1.0)
rows, y, uni, w = np.array(rows), np.array(y), np.array(uni), np.array(w)
DROP_MIXED = "--keep-mixed" not in sys.argv
keep = (y >= 0) & ~((y == PT.MIXED) & DROP_MIXED)
rows, y, uni, w = rows[keep], y[keep], uni[keep], w[keep]
print("labeled", len(y), "uniform", uni.sum(), "classes", dict(zip(*np.unique(y, return_counts=True))))
pca = PCA(32, random_state=0).fit(Z[np.random.default_rng(0).choice(N, 100000, replace=False)])
def feats(idx, kind):
    if kind == "lr":
        return np.hstack([Z[idx], T[idx]])
    return np.hstack([pca.transform(Z[idx]), T[idx]])
models = {
    "lr": lambda: LogisticRegression(max_iter=2000, C=0.5, class_weight="balanced"),
    "lr_c2": lambda: LogisticRegression(max_iter=2000, C=2.0, class_weight="balanced"),
    "hgb": lambda: HistGradientBoostingClassifier(max_iter=300, learning_rate=0.05, class_weight="balanced", random_state=0),
}
skf = StratifiedKFold(5, shuffle=True, random_state=0)
yy = np.where(np.bincount(y)[y] < 5, 0, y)  # stratify helper for rare classes
best = None
for name, mk in models.items():
    kind = "lr" if name.startswith("lr") else "hgb"
    F_ = feats(rows, kind)
    pred = np.zeros(len(y), int)
    for tr, te in skf.split(F_, yy):
        sc = StandardScaler().fit(F_[tr]) if kind == "lr" else None
        m = mk().fit(sc.transform(F_[tr]) if sc else F_[tr], y[tr], sample_weight=w[tr])
        pred[te] = m.predict(sc.transform(F_[te]) if sc else F_[te])
    acc, accu = (pred == y).mean(), (pred[uni] == y[uni]).mean()
    precs = {PT.TYPE_NAMES[k]: round(float((y[pred == k] == k).mean()), 2) for k in np.unique(pred)}
    print(f"{name:6} CV acc all {acc:.3f}  uniform {accu:.3f}  precision {precs}")
    if best is None or accu + acc > best[0]:
        best = (accu + acc, name, kind)
print("best", best[1])
_, name, kind = best
F_ = feats(rows, kind)
sc = StandardScaler().fit(F_) if kind == "lr" else None
m = models[name]().fit(sc.transform(F_) if sc else F_, y, sample_weight=w)
import pickle; pickle.dump({"model": m, "scaler": sc, "pca": pca, "kind": kind}, open(OUT + "_model.pkl", "wb"))
prob = np.zeros((N, 14), np.float32)
for s in range(0, N, 50000):
    idx = np.arange(s, min(N, s + 50000))
    f = feats(idx, kind)
    prob[idx[:, None], m.classes_[None, :]] = m.predict_proba(sc.transform(f) if sc else f)
np.save(OUT + "_prob.npy", prob)
np.save(OUT + "_cv_pred.npy", np.stack([rows, y, uni]))
json.dump({"model": name, "labeled": int(len(y)), "classes": [int(c) for c in m.classes_], "rechecked": len(RC)}, open(OUT + "_model.json", "w"))
