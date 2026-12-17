"""New G1 test sample for R1: 12 per predicted type 1..11 + 68 uniform; no page labeled before. Seed 777."""
import json, uuid, numpy as np
N = 934834
prim = np.load("r1_prim.npy"); flags = np.load("r1_flags.npy"); S = np.load("r1_scores.npy")
docs = np.fromfile("doc.u128", np.uint8).reshape(N, 16); pg = np.fromfile("pageno.u32", "<u4")
fn = {}
for line in open("docs.jsonl"):
    r = json.loads(line); fn.setdefault(r["doc_id"], r["filename"])
used = {o["row"] for o in json.load(open("pt2_sample.json"))} | {o["row"] for o in json.load(open("r1_train.json"))}
rng = np.random.default_rng(777)
pick = []
for k in range(1, 12):
    c = 0
    for i in rng.permutation(np.flatnonzero(prim == k)):
        if int(i) not in used:
            pick.append((int(i), "stratum")); used.add(int(i)); c += 1
        if c == 12: break
c = 0
for i in rng.permutation(N):
    if int(i) not in used:
        pick.append((int(i), "uniform")); used.add(int(i)); c += 1
    if c == 68: break
order = rng.permutation(len(pick))
out = []
for n, j in enumerate(order):
    i, kind = pick[j]
    d = str(uuid.UUID(bytes=docs[i].tobytes()))
    out.append({"sid": f"g{n:03d}", "row": i, "kind": kind, "doc": d, "file": fn.get(d), "page": int(pg[i]),
                "pred": int(prim[i]), "flags": int(flags[i]), "scores": S[i].tolist()})
json.dump(out, open("g1b_sample.json", "w"), indent=1)
open("g1b_paths.txt", "w").write(" ".join(f"dtic_archive/{o['doc']}/{o['page']:06d}.png" for o in out))
print(len(out), sum(o["kind"] == "uniform" for o in out))
