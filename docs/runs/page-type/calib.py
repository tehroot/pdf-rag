import json, numpy as np
fj = json.load(open("features.json")); FN = fj["features"]; F = {n: i for i, n in enumerate(FN)}
X = np.fromfile("features.f32", np.float32).reshape(fj["rows"], len(FN))
cl = np.load("cluster.npz"); topic = cl["topic"].astype(int)
c = json.load(open("cls.json")); tk = {t["id"]: t for t in c["topics"]}
cat = np.array([tk[t]["category"] if tk[t]["kind"] == "page-type" else ("subject" if tk[t]["kind"] == "subject" else "mixed") for t in range(967)])[topic]
def g(n): return X[:, F[n]]
eps = 1e-9
lines = np.maximum(g("lines"), 1); tok = np.maximum(g("tokens"), 1); ch = np.maximum(g("chars"), 1)
rates = {
 "code_line_r": g("code_lines") / lines, "code_tok_r": g("code_tokens") / tok,
 "ref_per_line": g("ref_hits") / lines, "ref_line_r": g("ref_lines") / lines,
 "form_hits": g("form_hits"), "front_hits": g("front_hits"), "dot": g("dot_leaders"), "short_tok_r": g("short_tokens") / tok,
 "math_r": g("math") / ch, "eqw": g("eq_words"), "num_line_r": g("num_lines") / lines,
 "digit_r": g("digits") / ch, "oov_r": g("oov_tokens") / np.maximum(g("vocab_checked"), 1),
 "short_r": g("short_lines") / lines, "chars": g("chars"), "caption": g("caption_hits"),
}
has = g("chars") >= 200
print("pages with >=200 chars:", has.sum())
cats = ["subject", "code", "references", "forms", "front_matter", "equations", "tables", "noise", "figures"]
print("rate".ljust(13) + "".join(k[:9].rjust(10) for k in cats))
for n, v in rates.items():
    row = []
    for k in cats:
        m = has & (cat == k)
        row.append(np.median(v[m]) if m.any() else float("nan"))
    print(n.ljust(13) + "".join(f"{x:10.3f}" for x in row))
print("p90 subject:", {n: round(float(np.percentile(v[has & (cat == 'subject')], 90)), 3) for n, v in rates.items()})
print("p95 subject:", {n: round(float(np.percentile(v[has & (cat == 'subject')], 95)), 3) for n, v in rates.items()})
