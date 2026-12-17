"""Fresh G1 sample for field v1 (merged types): 12 per primary type 1..8 + 104 uniform;
no page labeled before (round 1, R1 training, g1b). Seed 999."""
import json, uuid, numpy as np
N = 934834
prim = np.load("v1_prim.npy")
docs = np.fromfile("doc.u128", np.uint8).reshape(N, 16); pg = np.fromfile("pageno.u32", "<u4")
fn = {}
for line in open("docs.jsonl"):
    r = json.loads(line); fn.setdefault(r["doc_id"], r["filename"])
used = set()
for f in ("pt2_sample.json", "r1_train.json", "g1b_sample.json"):
    used |= {o["row"] for o in json.load(open(f))}
rng = np.random.default_rng(999)
pick = []
for k in range(1, 9):
    c = 0
    for i in rng.permutation(np.flatnonzero(prim == k)):
        if int(i) not in used:
            pick.append((int(i), "stratum")); used.add(int(i)); c += 1
        if c == 12: break
c = 0
for i in rng.permutation(N):
    if int(i) not in used:
        pick.append((int(i), "uniform")); used.add(int(i)); c += 1
    if c == 104: break
order = rng.permutation(len(pick))
out = []
for n, j in enumerate(order):
    i, kind = pick[j]
    d = str(uuid.UUID(bytes=docs[i].tobytes()))
    out.append({"sid": f"h{n:03d}", "row": i, "kind": kind, "doc": d, "file": fn.get(d), "page": int(pg[i]), "pred": int(prim[i])})
json.dump(out, open("g1c_sample.json", "w"), indent=1)
open("g1c_paths.txt", "w").write(" ".join(f"dtic_archive/{o['doc']}/{o['page']:06d}.png" for o in out))
print(len(out), sum(o["kind"] == "uniform" for o in out))
