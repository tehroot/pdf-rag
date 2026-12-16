"""A SYNTHETIC public map generation "t0" for web/ dev and the mocked e2e (not a real map).

Uses WORKER A's encoders read only (../pdf-rag-ingest-p1/mapbuild/src/mapbuild/formats.py;
run with python -B from worker A's venv). Writes the publish set of plan §4.1 under
web/e2e/fixtures/map/: current.json, t0/meta.json, t0/tiles/index.json,
t0/tiles/{z}/{x}/{y}.bin, t0/pages/{s}.bin, t0/docs.bin. No lookup.bin (server side).

600 pages of 40 documents in 8 topics (gaussian blobs); tile cap 64, so the build has
several zoom levels. The search fixture search-map.json uses pages of this generation.
"""
import json, os, shutil, sys, uuid

sys.path.insert(0, "/Users/rewt/data_intelligence_projects/pdf-rag-ingest-p1/mapbuild/src")
import numpy as np
from mapbuild import formats as F

ROOT = "/Users/rewt/data_intelligence_projects/pdf-rag-ingest-p2/web/e2e/fixtures/map"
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
json.dump({"generation": GEN}, open(os.path.join(ROOT, "current.json"), "w"))
print(f"{GEN}: {len(rows)} pages, zmax {zmax}, tiles {sum(len(v) for v in levels.values())}, shards {n_shards}")
print("fixed hit pages (doc, page, page_index, x, y):",
      [(docs[d][:8], p, int(pidx[i]), round(float(x[i]), 3), round(float(y[i]), 3))
       for i, (d, p, _) in enumerate(rows) if (d, p) in fixed])
