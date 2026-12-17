"""Page-type add-on (plan page-type-v1 §5.1): CMPT / CMPS formats, the field layout, the
naming rules, and the add-on writer on the synthetic M7 generation."""
import hashlib
import json
import os

import numpy as np
import pytest

from mapbuild import formats as F
from mapbuild import pagemap
from mapbuild import pagetype as PT
from mapbuild.m7 import Gen

from test_m7 import m7run  # noqa: F401  (module fixture: a synthetic generation)

CMPT_HEX = "434d5054010002000000010003000000010026800408"
CMPS_HEX = "434d50530100" + "0c00" + "00100000" + "01000000" + "".join(f"{i:02x}" for i in range(12))


def test_cmpt_golden():
    buf = F.encode_pagetypes_shard(65536, [1, 0x8026, 0x0804])
    assert buf.hex() == CMPT_HEX and len(buf) == 16 + 6
    d = F.decode_pagetypes_shard(buf)
    assert d["first"] == 65536 and d["field"].tolist() == [1, 0x8026, 0x0804]


def test_cmps_golden():
    buf = F.encode_pagescores_shard(4096, np.arange(12, dtype=np.uint8)[None, :])
    assert buf.hex() == CMPS_HEX
    d = F.decode_pagescores_shard(buf)
    assert d["first"] == 4096 and d["scores"].tolist() == [list(range(12))]


def test_addon_formats_refuse_bad_input():
    good = F.encode_pagetypes_shard(0, [1, 2])
    with pytest.raises(ValueError):
        F.decode_pagetypes_shard(b"CMPX" + good[4:])
    with pytest.raises(ValueError):
        F.decode_pagetypes_shard(good[:-1])
    bad_ver = good[:4] + (2).to_bytes(2, "little") + good[6:]
    with pytest.raises(ValueError):
        F.decode_pagetypes_shard(bad_ver)
    with pytest.raises(ValueError):
        F.encode_pagescores_shard(0, np.zeros((2, 11), np.uint8))
    with pytest.raises(ValueError):
        F.decode_pagescores_shard(F.encode_pagescores_shard(0, np.zeros((2, 12), np.uint8))[:-3])


def test_field_layout_and_combine():
    n = 6
    prob = np.zeros((n, 14))
    prob[0, PT.SUBJECT] = 0.9                       # subject text
    prob[1, PT.EQUATIONS] = 0.7; prob[1, PT.SUBJECT] = 0.3   # equations -> subject + flag
    prob[2, PT.FORMS] = 0.3; prob[2, PT.FRONT] = 0.3; prob[2, PT.CODE] = 0.4   # forms+front win
    prob[3, PT.PLOTS] = 0.2; prob[3, PT.PHOTOS] = 0.2; prob[3, PT.TABLES] = 0.35  # figure wins
    prob[4, :] = 0.05                               # all low -> unknown
    prob[5, PT.BLANK] = 1.0
    X = np.zeros((n, len(PT.FEATURES)), np.float32)
    payload = np.zeros((n, 4), np.int32)
    prim, flags, S = PT.combine(prob, X, payload)
    assert prim.tolist() == [PT.P_SUBJECT, PT.P_SUBJECT, PT.P_FRONT_FORMS, PT.P_FIGURE, PT.P_UNKNOWN, PT.P_BLANK]
    assert flags[1] >> PT.EQUATIONS_BIT & 1                   # equations flag
    assert flags[2] >> (PT.P_CODE + 3) & 1                    # code flag (0.4 >= 0.25)
    assert flags[3] >> (PT.P_TABLES + 3) & 1
    assert not flags[0] and S.shape == (n, 12) and S.dtype == np.uint8
    field = prim.astype(np.uint16) | flags
    assert (field & 0xF).tolist() == prim.tolist() and not (field & (1 << 4)).any()


def test_type_part_rules():
    sc = np.zeros((10, 12), np.uint8)
    col = {k: j for j, k in enumerate(PT.SCORE_ORDER)}
    prim = np.array([PT.P_CODE] * 6 + [PT.P_SUBJECT] * 4)
    assert pagemap.type_part(prim, sc)[0] == "code"
    prim = np.array([PT.P_CODE] * 3 + [PT.P_TABLES] * 3 + [PT.P_SUBJECT] * 4)
    assert pagemap.type_part(prim, sc)[0] == "code / tables"
    prim = np.array([PT.P_CODE] * 2 + [PT.P_SUBJECT] * 8)
    assert pagemap.type_part(prim, sc)[0] is None
    prim = np.array([PT.P_FIGURE] * 10)
    sc[:, col[PT.CIRCUITS]] = 200
    assert pagemap.type_part(prim, sc)[0] == "circuits / diagrams"


def test_page_type_terms():
    for t in ("print", "vol", "unclassified", "appendix", "figure", "ooo", "s-i", "ad-", "data"):
        assert PT.is_page_type_term(t), t
    for t in ("radar", "kalman", "add", "laser"):
        assert not PT.is_page_type_term(t), t


@pytest.fixture(scope="module")
def addon_run(m7run, tmp_path_factory):  # noqa: F811
    gen = Gen(m7run["gen"])
    exp_keys = np.fromfile(os.path.join(os.path.dirname(m7run["gen"]), "export", "keys.u128"),
                           np.uint8).reshape(-1, 16)
    rng = np.random.default_rng(7)
    n = gen.n
    prim = rng.integers(0, 8, n).astype(np.uint16)
    field_rows = prim | (rng.integers(0, 2, n).astype(np.uint16) << PT.EQUATIONS_BIT)
    scores_rows = rng.integers(0, 256, (n, 12)).astype(np.uint8)
    pidx = gen.page_index_of_keys(exp_keys)
    f_p = np.zeros(n, np.uint16); f_p[pidx] = field_rows
    s_p = np.zeros((n, 12), np.uint8); s_p[pidx] = scores_rows
    k1, k2 = len(gen.meta["topics"]), len(gen.meta["regions"])
    subject = {"regions": [[f"rterm{r}a", f"rterm{r}b", "x"] for r in range(k2)],
               "topics": [[f"tterm{t}a", f"tterm{t}b", "y"] for t in range(k1)]}
    docsub = {"topics": [[f"doc{t}a", f"doc{t}b", "z"] for t in range(k1)]}
    names = pagemap.make_names(gen, f_p, s_p, subject, docsub)
    out = str(tmp_path_factory.mktemp("pt"))
    field, scores, stats = pagemap.addon(m7run["gen"], exp_keys, out, field_rows, scores_rows, names)
    man = pagemap.relations_add(os.path.join(m7run["out"], "relations.json"), out)
    return {"gen": gen, "out": out, "field": field, "scores": scores, "f_p": f_p, "s_p": s_p,
            "names": names, "man": man, "stats": stats, "m7": m7run}


def test_addon_shards_by_page_index(addon_run):
    r = addon_run
    n, seen = r["gen"].n, 0
    for s in range(-(-n // F.PAGETYPES_PER_SHARD)):
        d = F.decode_pagetypes_shard(open(os.path.join(r["out"], "pagetypes", f"{s}.bin"), "rb").read())
        assert np.array_equal(d["field"], r["f_p"][d["first"]:d["first"] + len(d["field"])])
        seen += len(d["field"])
    assert seen == n
    seen = 0
    for s in range(-(-n // F.PAGESCORES_PER_SHARD)):
        d = F.decode_pagescores_shard(open(os.path.join(r["out"], "pagescores", f"{s}.bin"), "rb").read())
        assert np.array_equal(d["scores"], r["s_p"][d["first"]:d["first"] + len(d["scores"])])
        seen += len(d["scores"])
    assert seen == n
    with pytest.raises(FileExistsError):
        pagemap.addon(r["m7"]["gen"], np.zeros((n, 16), np.uint8), r["out"], r["field"], r["scores"], r["names"])


def test_names_json(addon_run):
    nm = json.load(open(os.path.join(addon_run["out"], "names.json")))
    assert nm["format"] == "cmnames" and nm["page_type_version"] == PT.PAGE_TYPE_VERSION
    assert [t["name"] for t in nm["types"]] == PT.PRIMARY_NAMES and len(nm["score_order"]) == 12
    assert len(nm["regions"]) == len(addon_run["gen"].meta["regions"])
    assert len(nm["topics"]) == len(addon_run["gen"].meta["topics"])
    for t in nm["topics"]:
        if t["type"] is None:
            assert t["name"].startswith(f"tterm{t['id']}a") and t["subject_source"] == "topic"
        elif t["type"] in pagemap.BOILERPLATE:
            assert t["name"] == t["type"]
        else:
            assert t["name"] == f"{t['type']} · doc{t['id']}a, doc{t['id']}b, z"
    assert sum(t["pages"] for t in nm["types"]) == addon_run["gen"].n


def test_relations_add(addon_run):
    r = addon_run
    man = json.load(open(os.path.join(r["out"], "relations.json")))
    old = json.load(open(os.path.join(r["m7"]["out"], "relations.json")))
    for k, v in old["files"].items():
        assert man["files"][k] == v                       # existing entries unchanged
    f = man["files"]
    assert f["pagetypes"]["format"] == "CMPT" and f["pagetypes"]["pages_per_shard"] == F.PAGETYPES_PER_SHARD
    assert f["pagescores"]["pages_per_shard"] == F.PAGESCORES_PER_SHARD
    assert f["pagetypes"]["type_version"] == f["names"]["type_version"] == PT.PAGE_TYPE_VERSION
    hs = "".join(hashlib.sha256(open(os.path.join(r["out"], "pagetypes", f"{i}.bin"), "rb").read()).hexdigest()
                 for i in range(f["pagetypes"]["shards"]))
    assert f["pagetypes"]["sha256"] == hashlib.sha256(hs.encode()).hexdigest()
    assert f["names"]["sha256"] == hashlib.sha256(open(os.path.join(r["out"], "names.json"), "rb").read()).hexdigest()
