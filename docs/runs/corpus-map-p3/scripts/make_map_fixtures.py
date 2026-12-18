"""Make small map-format fixtures for web/ with WORKER A's encoders (read-only use of
../pdf-rag-ingest-p1/mapbuild/src/mapbuild/formats.py). Run with -B (no bytecode written
into worker A's tree). Output: web/tests/fixtures/map/ in the p2 worktree.

expected.json is written from the INPUTS, so the TypeScript readers are tested against the
format tables, not against worker A's decoder."""
import json, os, sys, uuid

# REPO: the repo checkout; default = the checkout that holds this script.
REPO = os.environ.get("REPO") or os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../.."))
sys.path.insert(0, os.path.join(REPO, "mapbuild/src"))
import numpy as np
from mapbuild import formats as F

OUT = os.path.join(REPO, "web/tests/fixtures/map")
os.makedirs(OUT, exist_ok=True)
NS = uuid.UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8")          # UuidV5 namespace (core)

docs = ["6f1c0c3e-1111-5222-8333-444455556666", "0a0b0c0d-1111-5222-8333-444455556666",
        "f0e1d2c3-b4a5-5968-8776-655443322110"]
pages = [(0, 1), (0, 4), (1, 1), (1, 2), (2, 7), (2, 9)]           # (doc index, page number)
xy = [(0.62, 0.71), (0.55, 0.93), (0.9999, 0.5001), (0.75, 0.75), (0.51, 0.52), (0.875, 0.625)]
topics = [7, 7, 3, 3, 65535, 0]

keys_uuid = [uuid.uuid5(NS, f"{docs[d]}:page:{p}") for d, p in pages]
keys = np.frombuffer(b"".join(k.bytes for k in keys_uuid), dtype=np.uint8).reshape(-1, 16)
doc_keys = np.frombuffer(b"".join(uuid.UUID(docs[d]).bytes for d, _ in pages), dtype=np.uint8).reshape(-1, 16)
x = np.array([a for a, _ in xy]); y = np.array([b for _, b in xy])
pidx = np.asarray(F.page_index(x, y, keys))
prio = F.priority(keys)

# One tile: z = 1, (tx, ty) = (1, 1) holds all six points (x, y >= 0.5). Draw order = priority desc.
order = np.argsort(-prio.astype(np.float64), kind="stable")
order = sorted(range(len(prio)), key=lambda i: int(prio[i]), reverse=True)
z, tx, ty, total = 1, 1, 1, 9
tile = F.encode_tile(z, tx, ty, x[order], y[order], np.array(topics)[order], pidx[order], total)
open(f"{OUT}/tile-1-1-1.bin", "wb").write(tile)

shards = {}
for per, name in [(F.PAGES_PER_SHARD, "pages-4096"), (4, "pages-4")]:
    for s, buf in F.encode_page_shards(keys, doc_keys, np.array([p for _, p in pages]), pidx, per_shard=per):
        open(f"{OUT}/{name}-{s}.bin", "wb").write(buf)
        shards.setdefault(name, []).append(s)

accs = ["ADA459530", "", "ADB123456"]
open(f"{OUT}/docs.bin", "wb").write(
    F.encode_docs(np.frombuffer(b"".join(uuid.UUID(d).bytes for d in docs), dtype=np.uint8).reshape(-1, 16), accs))

json.dump({
    "source": "worker A mapbuild/formats.py encoders; values from the inputs",
    "tile": {"file": "tile-1-1-1.bin", "z": z, "tx": tx, "ty": ty, "count": len(order), "total": total,
             "points": [{"x": float(x[i]), "y": float(y[i]), "topic": topics[i], "page_index": int(pidx[i]),
                         "priority": str(int(prio[i]))} for i in order]},
    "pages": [{"page_index": int(pidx[i]), "point_id": str(keys_uuid[i]), "doc_id": docs[pages[i][0]],
               "page": pages[i][1]} for i in range(len(pages))],
    "page_shards": shards,
    "docs": [{"doc_id": d, "accession": a or None} for d, a in zip(docs, accs)],
}, open(f"{OUT}/expected.json", "w"), indent=1)
print("written:", sorted(os.listdir(OUT)))
