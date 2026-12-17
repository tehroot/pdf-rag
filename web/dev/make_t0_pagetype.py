"""The page-type add-on (plan docs/plans/page-type-v1.md §5.1) of the SYNTHETIC map generation
t0 (e2e/fixtures/map/t0), for the web tests. Not real data.

Writes t0/pagetypes/ (CMPT), t0/pagescores/ (CMPS), t0/names.json, and the three entries in
t0/relations.json, with the mapbuild encoders and writers (formats.py, pagemap.py). The other
t0 files do not change. Run once from web/:

    uv run --python 3.12 --with numpy python -B dev/make_t0_pagetype.py

The shard sizes are smaller than in production (CMPT 256, CMPS 128 pages per shard), so
t0 has several shards of each kind and the web must read `pages_per_shard` from
relations.json. t0 has no lookup.bin, so pagemap.addon() (which reads it) is not used: the
script calls the encoders and make_names() directly.
"""
import glob
import json
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "mapbuild", "src"))
import numpy as np  # noqa: E402
from mapbuild import formats as F  # noqa: E402
from mapbuild import pagemap as PM  # noqa: E402
from mapbuild import pagetype as PT  # noqa: E402

G = os.path.join(HERE, "..", "e2e", "fixtures", "map", "t0")
TYPES_PER_SHARD = 256
SCORES_PER_SHARD = 128
rng = np.random.default_rng(20261216)

meta = json.load(open(os.path.join(G, "meta.json")))
n = meta["n_points"]
zmax = meta["tiles"]["zmax"]

# topic by page index: the zmax tiles hold every page
topic = np.full(n, -1, np.int64)
for p in glob.glob(os.path.join(G, "tiles", str(zmax), "*", "*.bin")):
    r = F.decode_tile(open(p, "rb").read())["records"]
    topic[r["page"].astype(np.int64)] = r["topic"]
assert (topic >= 0).all(), "a page is missing from the zmax tiles"

# primary type per topic (t0 topic terms: 0 infrared imagery, 1 radar, 2 histogram, 3 kalman,
# 4 fpga, 5 focal array, 6 signal processor, 7 equalization)
TOPIC_TYPE = [PT.P_FIGURE, PT.P_SUBJECT, PT.P_TABLES, PT.P_SUBJECT, PT.P_CODE, PT.P_FIGURE,
              PT.P_REFS, PT.P_FRONT_FORMS]
prim = np.array([TOPIC_TYPE[t] for t in topic], np.int64)
u = rng.random(n)
prim[u < 0.06] = PT.P_BLANK
prim[(u >= 0.06) & (u < 0.08)] = PT.P_UNKNOWN
field = prim.astype(np.uint16)
eq = (prim == PT.P_SUBJECT) & (rng.random(n) < 0.4)
bad = rng.random(n) < 0.1
second = rng.integers(2, 8, n)
two = (rng.random(n) < 0.1) & (second != prim) & (prim >= 1)
field |= (eq.astype(np.uint16) << PT.EQUATIONS_BIT)
field |= (bad.astype(np.uint16) << PT.BAD_TEXT_BIT)
field |= np.where(two, 1 << (second + 3), 0).astype(np.uint16)

# Page 489 (document 0a0b0c0d..., page 1; the e2e selects it): code, with the flags
# tables and bad text layer.
field[489] = PT.P_CODE | (1 << (PT.P_TABLES + 3)) | (1 << PT.BAD_TEXT_BIT)
prim[489] = PT.P_CODE

# 12 score bytes in PT.SCORE_ORDER: low noise, the fine class of the primary type high
col = {k: j for j, k in enumerate(PT.SCORE_ORDER)}
FINE = {PT.P_SUBJECT: [PT.SUBJECT], PT.P_FRONT_FORMS: [PT.FORMS, PT.FRONT], PT.P_REFS: [PT.REFS],
        PT.P_CODE: [PT.CODE], PT.P_TABLES: [PT.TABLES], PT.P_FIGURE: [PT.PLOTS, PT.CIRCUITS, PT.PHOTOS],
        PT.P_BLANK: [PT.BLANK]}
scores = rng.integers(0, 50, (n, F.N_SCORES)).astype(np.uint8)
for i in range(n):
    ks = FINE.get(int(prim[i]))
    if ks:
        scores[i, col[ks[int(rng.integers(0, len(ks)))]]] = rng.integers(170, 256)
    if field[i] >> PT.EQUATIONS_BIT & 1:
        scores[i, col[PT.EQUATIONS]] = rng.integers(90, 160)
    if field[i] >> PT.BAD_TEXT_BIT & 1:
        scores[i, col[PT.NOISE]] = rng.integers(130, 220)
scores[489] = [10, 5, 3, 232, 20, 102, 8, 4, 2, 1, 150, 40]

# names.json: the PT2b rules of make_names() on the t0 topics and regions
gen = types.SimpleNamespace(meta=meta, topic=topic)
subject = {"regions": [r["terms"] for r in meta["regions"]], "topics": [t["terms"] for t in meta["topics"]]}
docsubject = {"topics": [["sensor", "target", "tracking"], ["doppler", "clutter", "waveform"],
                         ["image", "enhancement", "display"], ["inertial", "gps", "filter"],
                         ["hardware", "logic", "timing"], ["detector", "pixel", "cooling"],
                         ["filter", "spectrum", "noise"], ["receiver", "channel", "fading"]],
              "regions": [["imaging", "sensor", "target"], ["navigation", "hardware", "detector"],
                          ["signal", "receiver", "channel"]]}
names = PM.make_names(gen, field, scores, subject, docsubject)

for d in ("pagetypes", "pagescores", "names.json"):
    if os.path.exists(os.path.join(G, d)):
        raise SystemExit(f"{d} exists in t0: remove it first")
PM._write_shards(os.path.join(G, "pagetypes"), n, TYPES_PER_SHARD,
                 lambda a, b: F.encode_pagetypes_shard(a, field[a:b]))
PM._write_shards(os.path.join(G, "pagescores"), n, SCORES_PER_SHARD,
                 lambda a, b: F.encode_pagescores_shard(a, scores[a:b]))
PM._dump(os.path.join(G, "names.json"), names)
man = PM.relations_add(os.path.join(G, "relations.json"), G)
man["files"]["pagetypes"]["pages_per_shard"] = TYPES_PER_SHARD
man["files"]["pagescores"]["pages_per_shard"] = SCORES_PER_SHARD
PM._dump(os.path.join(G, "relations.json"), man)

print("types:", {PT.PRIMARY_NAMES[k]: int(v) for k, v in enumerate(np.bincount(prim, minlength=8))})
print("flags: equations", int(eq.sum()), "bad text layer", int(bad.sum()))
print("regions:", [r["name"] for r in names["regions"]])
print("topics:", [t["name"] for t in names["topics"]])
