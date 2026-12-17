import json, uuid, numpy as np
N = 934834
prim = np.load("prim.npy"); flags = np.load("flags.npy"); S = np.load("scores.npy")
docs = np.fromfile("doc.u128", np.uint8).reshape(N, 16); pg = np.fromfile("pageno.u32", "<u4")
fn = {}
for line in open("docs.jsonl"):
    r = json.loads(line); fn.setdefault(r["doc_id"], r["filename"])
rng = np.random.default_rng(1234)
pick, used = [], set()
for k in range(1, 14):
    idx = rng.permutation(np.flatnonzero(prim == k))[:12]
    for i in idx:
        pick.append((int(i), "stratum", k)); used.add(int(i))
for i in rng.permutation(N):
    if int(i) not in used:
        pick.append((int(i), "uniform", -1)); used.add(int(i))
    if sum(1 for p in pick if p[1] == "uniform") == 44:
        break
order = rng.permutation(len(pick))            # blind order: strata mixed
out = []
for n, j in enumerate(order):
    i, kind, k = pick[j]
    d = str(uuid.UUID(bytes=docs[i].tobytes()))
    out.append({"sid": f"s{n:03d}", "row": i, "kind": kind, "doc": d, "file": fn.get(d), "page": int(pg[i]),
                "pred": int(prim[i]), "flags": int(flags[i]), "scores": S[i].tolist()})
json.dump(out, open("pt2_sample.json", "w"), indent=1)
open("pt2_paths.txt", "w").write(" ".join(f"dtic_archive/{o['doc']}/{o['page']:06d}.png" for o in out))
print(len(out), sum(o["kind"] == "uniform" for o in out))
