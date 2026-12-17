"""Focused round (user's choice after round 4): 60 uncertain pages for each weak v1 type
(forms/front, references, equations, tables, blank). Uncertain = the type is first or
second of the group probabilities and the top-two margin < 0.4. Seed 31."""
import json, sys, uuid, numpy as np
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import pagetype as PT
N = 934834
prob = np.load("r2_prob.npy").astype(np.float64)
G = np.zeros((N, 9))
for c, pt in PT.PRIMARY_OF_CLASS.items():
    G[:, pt] += prob[:, c]
o = np.argsort(-G, axis=1); top, sec = o[:, 0], o[:, 1]
margin = G[np.arange(N), top] - G[np.arange(N), sec]
used = set()
for f in ("pt2_sample.json", "r1_train.json", "g1b_sample.json", "g1c_sample.json"):
    used |= {x["row"] for x in json.load(open(f))}
docs = np.fromfile("doc.u128", np.uint8).reshape(N, 16); pg = np.fromfile("pageno.u32", "<u4")
fn = {}
for line in open("docs.jsonl"):
    r = json.loads(line); fn.setdefault(r["doc_id"], r["filename"])
rng = np.random.default_rng(31)
pick = []
for k in (PT.P_FRONT_FORMS, PT.P_REFS, PT.P_EQUATIONS, PT.P_TABLES, PT.P_BLANK):
    cand = np.flatnonzero(((top == k) | (sec == k)) & (margin < 0.4))
    c = 0
    for i in rng.permutation(cand):
        if int(i) not in used:
            pick.append(int(i)); used.add(int(i)); c += 1
        if c == 60: break
    print(PT.PRIMARY_NAMES[k], "candidates", len(cand), "picked", c)
order = rng.permutation(len(pick))
out = []
for n, j in enumerate(order):
    i = pick[j]; d = str(uuid.UUID(bytes=docs[i].tobytes()))
    out.append({"sid": f"f{n:03d}", "row": i, "kind": "focused", "doc": d, "file": fn.get(d), "page": int(pg[i])})
json.dump(out, open("r3_focus.json", "w"), indent=1)
open("r3_paths.txt", "w").write(" ".join(f"dtic_archive/{x['doc']}/{x['page']:06d}.png" for x in out))
print(len(out))
