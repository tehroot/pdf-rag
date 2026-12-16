import json, uuid, numpy as np, sys
c = json.load(open("cls.json")); cl = np.load("cluster.npz")
topic = cl["topic"].astype(np.int64); rot = cl["region_of_topic"].astype(np.int64)
region = rot[topic]
docs = np.fromfile("doc.u128", np.uint8).reshape(-1, 16); pg = np.fromfile("pageno.u32", "<u4")
fn = {}
for line in open("docs.jsonl"):
    r = json.loads(line); fn.setdefault(r["doc_id"], r["filename"])
# check meta sizes against cluster.npz
assert all(np.bincount(region, minlength=40)[r["id"]] == r["size"] for r in c["regions"])
assert all(np.bincount(topic, minlength=967)[t["id"]] == t["size"] for t in c["topics"])
rng = np.random.default_rng(1234)
out = {}
want = c["regions"]
for r in want:
    rows = np.flatnonzero(region == r["id"]); rng.shuffle(rows)
    seen, pick = set(), []
    for i in rows:
        d = str(uuid.UUID(bytes=docs[i].tobytes()))
        if d in seen: continue
        seen.add(d); pick.append({"doc": d, "file": fn.get(d), "page": int(pg[i]), "topic": int(topic[i])})
        if len(pick) == 5: break
    out[r["id"]] = pick
json.dump(out, open("samples.json", "w"), indent=1)
print(sum(len(v) for v in out.values()), "samples in", len(out), "regions")
