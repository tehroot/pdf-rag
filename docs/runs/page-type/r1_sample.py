"""R1 training sample: 560 stratified by the current predicted type (40 each, types 0-13)
+ 440 uniform; the 200 G1 pages are excluded. Seed 4321."""
import json, uuid, numpy as np
N = 934834
prim = np.load("prim.npy")
docs = np.fromfile("doc.u128", np.uint8).reshape(N, 16); pg = np.fromfile("pageno.u32", "<u4")
fn = {}
for line in open("docs.jsonl"):
    r = json.loads(line); fn.setdefault(r["doc_id"], r["filename"])
used = {o["row"] for o in json.load(open("pt2_sample.json"))}
rng = np.random.default_rng(4321)
pick = []
for k in range(14):
    for i in rng.permutation(np.flatnonzero(prim == k)):
        if int(i) not in used:
            pick.append((int(i), "stratum")); used.add(int(i))
        if sum(1 for p in pick if p[1] == "stratum") == 40 * (k + 1):
            break
nu = 0
for i in rng.permutation(N):
    if int(i) not in used:
        pick.append((int(i), "uniform")); used.add(int(i)); nu += 1
    if nu == 440:
        break
order = rng.permutation(len(pick))
out = []
for n, j in enumerate(order):
    i, kind = pick[j]
    d = str(uuid.UUID(bytes=docs[i].tobytes()))
    out.append({"sid": f"t{n:04d}", "row": i, "kind": kind, "doc": d, "file": fn.get(d), "page": int(pg[i]), "pred": int(prim[i])})
json.dump(out, open("r1_train.json", "w"), indent=1)
open("r1_paths.txt", "w").write(" ".join(f"dtic_archive/{o['doc']}/{o['page']:06d}.png" for o in out))
print(len(out), sum(o["kind"] == "uniform" for o in out))
