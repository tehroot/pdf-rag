"""Page-type add-on (plan page-type-v1 §5.1): CMPT / CMPS formats, the field layout, the
naming rules, and the add-on writer on a small synthetic generation. No test here needs
faiss (CI installs mapbuild with the dev extra only)."""
import hashlib
import json
import os

import numpy as np
import pytest

from mapbuild import formats as F
from mapbuild import pagemap
from mapbuild import pagetype as PT
from mapbuild import steps as S
from mapbuild.m7 import Gen

W4 = ["radar", "steel", "rotor", "vaccine"]
W7 = ["antenna", "coating", "blade", "malaria", "sonar", "fuel", "laser"]
W5 = ["signal", "corrosion", "engine", "clinical", "optics"]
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
def gen_run(tmp_path_factory):
    """A small synthetic generation (cluster, layout, labels, assemble with the fake backend;
    no M7 steps, so no faiss), plus a minimal published relations.json."""
    import uuid
    from test_pipeline import FakeBackend
    root = tmp_path_factory.mktemp("ptgen")
    rng = np.random.default_rng(11)
    D, docs = 320, [uuid.uuid4() for _ in range(12)]
    rows = [(d, p) for d in range(12) for p in range(1, 21)]
    base = S.B.l2n(rng.standard_normal((3, D)))
    x = S.B.l2n(np.stack([base[d % 3] + 0.5 * rng.standard_normal(D) / np.sqrt(D) * 8 for d, _ in rows]))
    keys = [uuid.uuid5(docs[d], f"page:{p}") for d, p in rows]
    e = root / "export"
    e.mkdir()
    x.astype("<f4").tofile(e / "summaries.f32")
    (e / "keys.u128").write_bytes(b"".join(k.bytes for k in keys))
    (e / "doc.u128").write_bytes(b"".join(docs[d].bytes for d, _ in rows))
    np.array([p for _, p in rows], "<u4").tofile(e / "pageno.u32")
    with open(e / "docs.jsonl", "w") as f:
        for i, d in enumerate(docs):
            f.write(json.dumps({"doc_id": str(d), "filename": f"DTIC_ADA{200000 + i}.pdf"}) + "\n")
    n = len(rows)
    (e / "manifest.json").write_text(json.dumps({"collection": "t", "rows": n, "count_before": n,
                                                 "count_after": n, "bad_doc_id": 0}))
    ch = root / "chunks"
    ch.mkdir()
    with open(ch / "chunks.jsonl", "w") as f:
        for d, p in rows:
            f.write(json.dumps({"d": str(docs[d]), "p": p, "q": p,
                                "t": " ".join([W4[d % 4], W7[d % 7], W5[p % 5]])}) + "\n")
    exp, run, gen = S.Export(str(e)), str(root / "run"), str(root / "g")
    be = FakeBackend()
    S.cluster(exp, run, be, k1=5, k2=2, iters=6)
    S.layout(exp, run, be)
    S.labels(exp, run, str(ch), min_df=1)
    S.report(exp, run, n_eval=100)
    S.assemble(exp, run, gen, "g8", cap=64)
    rel = root / "published_relations.json"
    rel.write_text(json.dumps({"format": "cmrelations", "version": 1, "generation": "g8",
                               "files": {"positions": {"format": "CMPO", "version": 1, "sha256": "ab"}}}))
    return {"gen": gen, "export": str(e), "relations": str(rel)}


@pytest.fixture(scope="module")
def addon_run(gen_run, tmp_path_factory):
    gen = Gen(gen_run["gen"])
    exp_keys = np.fromfile(os.path.join(gen_run["export"], "keys.u128"), np.uint8).reshape(-1, 16)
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
    field, scores, stats = pagemap.addon(gen_run["gen"], exp_keys, out, field_rows, scores_rows, names)
    man = pagemap.relations_add(gen_run["relations"], out)
    return {"gen": gen, "out": out, "field": field, "scores": scores, "f_p": f_p, "s_p": s_p,
            "names": names, "man": man, "stats": stats, "run": gen_run}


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
        pagemap.addon(r["run"]["gen"], np.zeros((n, 16), np.uint8), r["out"], r["field"], r["scores"], r["names"])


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
            assert t["name"] == f"doc{t['id']}a, doc{t['id']}b, z"       # subject only, type in "type"
    assert sum(t["pages"] for t in nm["types"]) == addon_run["gen"].n


def test_relations_add(addon_run):
    r = addon_run
    man = json.load(open(os.path.join(r["out"], "relations.json")))
    old = json.load(open(r["run"]["relations"]))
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
