"""A SYNTHETIC public map generation "t0" for web/ dev and the mocked e2e (not a real map).

Uses WORKER A's encoders read only (../pdf-rag-ingest-p1/mapbuild/src/mapbuild/formats.py;
run with python -B from worker A's venv). Writes the publish set of plan §4.1 under
web/e2e/fixtures/map/: current.json, t0/meta.json, t0/tiles/index.json,
t0/tiles/{z}/{x}/{y}.bin, t0/pages/{s}.bin, t0/docs.bin. No lookup.bin (server side).

600 pages of 40 documents in 8 topics (gaussian blobs); tile cap 64, so the build has
several zoom levels. The search fixture search-map.json uses pages of this generation.
"""
import json, os, shutil, sys, uuid

# REPO: the repo checkout; default = the checkout that holds this script.
REPO = os.environ.get("REPO") or os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../.."))
sys.path.insert(0, os.path.join(REPO, "mapbuild/src"))
import numpy as np
from mapbuild import formats as F

ROOT = os.path.join(REPO, "web/e2e/fixtures/map")
GEN = "t0"
NS = uuid.UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8")
rng = np.random.default_rng(20261215)

# Documents: the fixture documents of e2e/fixtures/search*.json first, then synthetic ones.
docs = ["6f1c0c3e-1111-5222-8333-444455556666", "0a0b0c0d-1111-5222-8333-444455556666",
        "11111111-2222-5333-8444-555555555555"]
docs += [str(uuid.UUID(int=int(rng.integers(0, 2**63)) << 64 | 0x8000_0000_0000_0001, version=4)) for _ in range(37)]
accs = ["ADA459530", "ADB123456", ""] + [f"ADA{400000 + i:06d}" for i in range(37)]

centers = rng.uniform(0.15, 0.85, size=(8, 2))
rows = []                        # (doc index, page number, topic)
for d in range(len(docs)):
    t = d % 8 if d >= 3 else [2, 5, 7][d]
    for p in range(1, 16):
        rows.append((d, p, t if rng.random() > 0.2 else int(rng.integers(0, 8))))
x = np.clip(np.array([centers[t][0] for _, _, t in rows]) + rng.normal(0, 0.05, len(rows)), 0.01, 0.99)
y = np.clip(np.array([centers[t][1] for _, _, t in rows]) + rng.normal(0, 0.05, len(rows)), 0.01, 0.99)
topic = np.array([t for _, _, t in rows])
# The three search-fixture hit pages get fixed places (so the e2e can check the marks).
fixed = {(0, 4): (0.30, 0.40), (1, 1): (0.60, 0.35), (2, 7): (0.25, 0.75)}
for i, (d, p, _) in enumerate(rows):
    if (d, p) in fixed:
        x[i], y[i] = fixed[(d, p)]

keys = np.frombuffer(b"".join(uuid.uuid5(NS, f"{docs[d]}:page:{p}").bytes for d, p, _ in rows),
                     dtype=np.uint8).reshape(-1, 16)
doc_keys = np.frombuffer(b"".join(uuid.UUID(docs[d]).bytes for d, _, _ in rows), dtype=np.uint8).reshape(-1, 16)
pidx = np.asarray(F.page_index(x, y, keys))
prio = F.priority(keys)

g = os.path.join(ROOT, GEN)
shutil.rmtree(g, ignore_errors=True)
os.makedirs(os.path.join(g, "pages"))
levels, cap = {}, 64
for z, tx, ty, buf, count, total in F.build_tiles(x, y, topic, pidx, prio, cap):
    d = os.path.join(g, "tiles", str(z), str(tx))
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, f"{ty}.bin"), "wb").write(buf)
    levels.setdefault(str(z), []).append([int(tx), int(ty), int(count), int(total)])
zmax = max(int(z) for z in levels)
json.dump({"format": "cmtile-index", "version": 1, "generation": GEN, "zmax": zmax, "cap": cap,
           "fields": ["tx", "ty", "count", "total"], "levels": levels},
          open(os.path.join(g, "tiles", "index.json"), "w"))
n_shards = 0
for s, buf in F.encode_page_shards(keys, doc_keys, np.array([p for _, p, _ in rows]), pidx):
    open(os.path.join(g, "pages", f"{s}.bin"), "wb").write(buf)
    n_shards += 1
open(os.path.join(g, "docs.bin"), "wb").write(
    F.encode_docs(np.frombuffer(b"".join(uuid.UUID(d).bytes for d in docs), dtype=np.uint8).reshape(-1, 16), accs))
terms = [["infrared", "imagery"], ["radar", "aperture"], ["histogram", "contrast"], ["kalman", "navigation"],
         ["fpga", "pipeline"], ["focal", "array"], ["signal", "processor"], ["equalization", "detector"]]
meta = {
    "format": "cmtile", "version": 1, "generation": GEN, "synthetic": True,
    "map_space": "[0,1]^2, x to the right, y down; uniform scale, aspect kept, 1 % margin",
    "n_points": len(rows),
    "tiles": {"path": "tiles/{z}/{x}/{y}.bin", "index": "tiles/index.json", "zmax": zmax, "cap": cap,
              "header_bytes": 24, "record_bytes": 12},
    "pages": {"path": "pages/{shard}.bin", "per_shard": F.PAGES_PER_SHARD, "shards": n_shards,
              "header_bytes": 16, "entry_bytes": 36},
    "docs": {"path": "docs.bin", "entries": len(docs), "without_accession": accs.count("")},
    "topics": [{"id": t, "region": t // 3, "size": int((topic == t).sum()), "terms": terms[t],
                "center": [round(float(np.median(x[topic == t])), 6), round(float(np.median(y[topic == t])), 6)]}
               for t in range(8)],
    "regions": [{"id": r, "size": int(sum((topic == t).sum() for t in range(8) if t // 3 == r)),
                 "terms": terms[r * 3], "topics": [t for t in range(8) if t // 3 == r]} for r in range(3)],
    "publish_set": ["meta.json", "tiles/", "pages/", "docs.bin"],
}
json.dump(meta, open(os.path.join(g, "meta.json"), "w"), indent=1)

# ---- M7 relation files (plan §4.5.1), synthetic, with worker A's M7 encoders ----------------
N = len(rows)
order = np.argsort(pidx)                       # row of each page index
px, py, ptopic = x[order], y[order], topic[order]
# duplicate groups: pages 1-3 of document 5 and pages 1-2 of document 6 are "the same content"
dup_rows = {}
for gi, members in enumerate([[(5, 1), (5, 2), (5, 3)], [(6, 1), (6, 2)]]):
    ix = sorted(int(pidx[i]) for i, (d, p, _) in enumerate(rows) if (d, p) in members)
    for j in ix:
        dup_rows[j] = ix[0]
dup_group = np.array([dup_rows.get(i, F.NO_EDGE) for i in range(N)], dtype=np.uint64).astype("<u4")
K = 10
nbr = np.full((N, K), F.NO_EDGE, dtype="<u4")
sim = np.zeros((N, K))
for i in range(N):
    dist = np.hypot(px - px[i], py - py[i])
    dist[i] = np.inf
    own = dup_rows.get(i)
    if own is not None:                        # own group excluded
        for j, gg in dup_rows.items():
            if gg == own:
                dist[j] = np.inf
    for j, gg in dup_rows.items():             # a group counts once, as its group id page
        if j != gg:
            dist[j] = np.inf
    best = np.lexsort((np.arange(N), dist))[:K]
    nbr[i] = best
    sim[i] = np.clip(1.0 - dist[best] * 2.0, 0.5, 1.0)
LO, HI = 0.5, 1.0
q = F.quantize_u8(sim, LO, HI)
os.makedirs(os.path.join(g, "edges"))
for s0 in range(0, N, F.PAGES_PER_SHARD):
    e = slice(s0, min(N, s0 + F.PAGES_PER_SHARD))
    open(os.path.join(g, "edges", f"{s0 // F.PAGES_PER_SHARD}.bin"), "wb").write(
        F.encode_edge_shard(s0, nbr[e], dup_group[e], q[e], LO, HI))
gids = sorted(set(dup_rows.values()))
members = [sorted(j for j, gg in dup_rows.items() if gg == gid) for gid in gids]
offs = np.r_[0, np.cumsum([len(m) for m in members])]
open(os.path.join(g, "dup_groups.bin"), "wb").write(
    F.encode_dup_groups(gids, offs, [j for m in members for j in m]))

# documents in docs.bin order (sorted by doc_id bytes): the doc index of CMDG
doc_sorted = sorted(range(len(docs)), key=lambda d: uuid.UUID(docs[d]).bytes)
doc_index = {d: i for i, d in enumerate(doc_sorted)}
page_doc = np.array([doc_index[rows[order[i]][0]] for i in range(N)])
C = len(docs)
pages_per_doc = np.bincount(page_doc, minlength=C)
e_ab = np.zeros((C, C))
for i in range(N):
    for j in nbr[i]:
        if j != F.NO_EDGE:
            e_ab[page_doc[i], page_doc[j]] += 1
w = 0.5 * (e_ab / (K * pages_per_doc[:, None]) + e_ab.T / (K * pages_per_doc[None, :]))
shared = np.zeros((C, C), dtype=int)
for gid, mem in zip(gids, members):
    ds = sorted({page_doc[j] for j in mem})
    for a in ds:
        for b in ds:
            if a != b:
                shared[a, b] += 1
M = 20
rel = np.full((C, M), F.NO_EDGE, dtype="<u4")
strength = np.zeros((C, M))
dupc = np.zeros((C, M), dtype=int)
for a in range(C):
    cand = [b for b in range(C) if b != a and (e_ab[a, b] + e_ab[b, a] >= 2 or shared[a, b] > 0)]
    cand.sort(key=lambda b: (-w[a, b], b))
    for s_, b in enumerate(cand[:M]):
        rel[a, s_], strength[a, s_], dupc[a, s_] = b, min(1.0, w[a, b]), shared[a, b]
open(os.path.join(g, "doc_graph.bin"), "wb").write(F.encode_doc_graph(rel, strength, dupc))

# topic graph (kind 3): nodes from meta, links from the synthetic edges
T = 8
n_tt = np.zeros((T, T))
for i in range(N):
    for j in nbr[i]:
        if j != F.NO_EDGE:
            n_tt[ptopic[i], ptopic[j]] += 1
size_t = np.bincount(ptopic, minlength=T)
links = []
for a in range(T):
    for b in range(a + 1, T):
        wt = (n_tt[a, b] / (K * size_t[a]) + n_tt[b, a] / (K * size_t[b])) / 2
        if wt > 0:
            links.append({"a": a, "b": b, "w": round(float(wt), 4), "n": int(n_tt[a, b] + n_tt[b, a])})
links.sort(key=lambda l: -l["w"])
json.dump({"format": "cmtopicgraph", "version": 1, "generation": GEN, "k": K,
           "weight": "w = (n_ab / (k s_a) + n_ba / (k s_b)) / 2",
           "threshold": {"top_per_topic": 5, "min_w": 0.02},
           "nodes": [{"id": t["id"], "region": t["region"], "size": t["size"], "center": t["center"],
                      "self": round(float(n_tt[t["id"], t["id"]] / (K * size_t[t["id"]])), 4)} for t in meta["topics"]],
           "links": links}, open(os.path.join(g, "topic_graph.json"), "w"))

# document paths (kind 2): 256 shard names, only the non-empty shards are written
os.makedirs(os.path.join(g, "docpaths"))
by_shard = {}
for d in range(len(docs)):
    by_shard.setdefault(docs[d][:2].lower(), []).append(d)
for name, ds in by_shard.items():
    ds.sort(key=lambda d: uuid.UUID(docs[d]).bytes)
    recs = [sorted((p, int(pidx[i]), int(F.to_u16(x[i])), int(F.to_u16(y[i])), int(topic[i]))
                   for i, (dd, p, _) in enumerate(rows) if dd == d) for d in ds]
    flat = [r for rr in recs for r in rr]
    open(os.path.join(g, "docpaths", f"{name}.bin"), "wb").write(F.encode_docpath_shard(
        np.frombuffer(b"".join(uuid.UUID(docs[d]).bytes for d in ds), dtype=np.uint8).reshape(-1, 16),
        [len(rr) for rr in recs], [r[0] for r in flat], [r[1] for r in flat],
        [r[2] for r in flat], [r[3] for r in flat], [r[4] for r in flat]))

# relations.json: cmrelations v1, the same shape as worker A's g1 file
import hashlib
def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()
def _dir_sha(d):
    names = sorted(os.listdir(d), key=lambda n: (len(n), n))
    return hashlib.sha256("".join(_sha(os.path.join(d, n)) for n in names).encode()).hexdigest()
def _bytes(p):
    return sum(os.path.getsize(os.path.join(p, n)) for n in os.listdir(p)) if os.path.isdir(p) else os.path.getsize(p)
G = lambda *a: os.path.join(g, *a)
json.dump({"format": "cmrelations", "version": 1, "generation": GEN,
           "hash_rule": "sha256 = of the file; for a folder: sha256 of the concatenated lower-case hex sha256 of its files in shard order",
           "files": {
               "edges": {"format": "CMEG", "version": 1, "path": "edges/{shard}.bin", "shards": len(os.listdir(G("edges"))),
                         "pages_per_shard": F.PAGES_PER_SHARD, "k": K, "lo": LO, "hi": HI, "bytes": _bytes(G("edges")), "sha256": _dir_sha(G("edges"))},
               "dup_groups": {"format": "CMDU", "version": 1, "path": "dup_groups.bin", "groups": len(gids),
                              "pages": sum(len(m) for m in members), "bytes": _bytes(G("dup_groups.bin")), "sha256": _sha(G("dup_groups.bin"))},
               "topic_graph": {"format": "cmtopicgraph", "version": 1, "path": "topic_graph.json", "nodes": T, "links": len(links),
                               "bytes": _bytes(G("topic_graph.json")), "sha256": _sha(G("topic_graph.json"))},
               "doc_graph": {"format": "CMDG", "version": 1, "path": "doc_graph.bin", "m": M, "docs": C,
                             "bytes": _bytes(G("doc_graph.bin")), "sha256": _sha(G("doc_graph.bin"))},
               "docpaths": {"format": "CMDP", "version": 1, "path": "docpaths/{xx}.bin", "shards": len(by_shard),
                            "shard_key": "first byte of doc_id, 2 lower-case hex digits", "bytes": _bytes(G("docpaths")), "sha256": _dir_sha(G("docpaths"))}},
           "params": {"duplicate_cos": 0.99999, "common_group_docs": 20, "doc_min_edges": 2,
                      "topic_top_per_topic": 5, "topic_min_w": 0.02}},
          open(G("relations.json"), "w"), indent=1)
print(f"M7: {N} pages x {K} edges, {len(gids)} dup groups, {len(links)} topic links, "
      f"{len(by_shard)} docpath shards, doc graph {C} x {M}")

json.dump({"generation": GEN}, open(os.path.join(ROOT, "current.json"), "w"))
print(f"{GEN}: {len(rows)} pages, zmax {zmax}, tiles {sum(len(v) for v in levels.values())}, shards {n_shards}")
print("fixed hit pages (doc, page, page_index, x, y):",
      [(docs[d][:8], p, int(pidx[i]), round(float(x[i]), 3), round(float(y[i]), 3))
       for i, (d, p, _) in enumerate(rows) if (d, p) in fixed])
