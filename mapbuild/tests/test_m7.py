"""M7 formats (golden bytes, plan §4.5.1) and the M7 steps on a synthetic generation."""
import json
import os

import numpy as np
import pytest

from mapbuild import formats as F
from mapbuild import m7
from mapbuild import steps as S

N = F.NO_EDGE
W4 = ["radar", "steel", "rotor", "vaccine"]
W7 = ["antenna", "coating", "blade", "malaria", "sonar", "fuel", "laser"]
W5 = ["signal", "corrosion", "engine", "clinical", "optics"]
CMEG_HEX = ("434d45470100030000100000020000000000003f0000803f0700000001100000"
            "ffffffff01000000020000000300000000100000ffffffffff8000cc0033")
CMDU_HEX = ("434d445501000000020000000500000003000000001000000000000002000000"
            "050000000300000009000000001000000410000088130000")
CMDG_HEX = ("434d444701000200030000000000000001000000ffffffff0000000002000000"
            "01000000000000000080000000800040ffff0020030000000300000000000100")


def test_cmeg_golden():
    q = F.quantize_u8(np.array([[1.0, 0.75, 0.0], [0.9, 0.5, 0.6]]), 0.5, 1.0)
    assert q.tolist() == [[255, 128, 0], [204, 0, 51]]
    buf = F.encode_edge_shard(4096, np.array([[7, 4097, N], [1, 2, 3]]), np.array([4096, N]), q, 0.5, 1.0)
    assert buf.hex() == CMEG_HEX and len(buf) == 62
    d = F.decode_edge_shard(buf)
    assert d["first"] == 4096 and d["k"] == 3 and d["lo"] == 0.5 and d["hi"] == 1.0
    assert d["nbr"].tolist() == [[7, 4097, N], [1, 2, 3]]
    assert d["dup_group"].tolist() == [4096, N] and d["q"].tolist() == q.tolist()


def test_cmdu_golden():
    buf = F.encode_dup_groups([3, 4096], [0, 2, 5], [3, 9, 4096, 4100, 5000])
    assert buf.hex() == CMDU_HEX
    d = F.decode_dup_groups(buf)
    assert d["members"][d["offsets"][1]:d["offsets"][2]].tolist() == [4096, 4100, 5000]


def test_cmdg_golden():
    buf = F.encode_doc_graph(np.array([[1, N], [0, 2], [1, 0]]),
                             np.array([[0.5, 0.0], [0.5, 0.25], [1.0, 0.125]]),
                             np.array([[3, 0], [3, 0], [0, 1]]))
    assert buf.hex() == CMDG_HEX and len(buf) == 64
    d = F.decode_doc_graph(buf)
    assert d["q"].tolist() == [[0x8000, 0], [0x8000, 0x4000], [0xFFFF, 0x2000]]
    assert d["dup"].tolist() == [[3, 0], [3, 0], [0, 1]]


CMDP_HEX = ("434d44500100100002000000030000000123abcd00005000800000000000000a"
            "0000000002000000f0e1d2c3b4a559688776655443322110020000000100000001000000"
            "05000000004000400700000002000000090000000000ffff070000000400000000100000"
            "ffff00002a000000")


def test_cmdp_golden():
    import uuid
    keys = np.frombuffer(b"".join(uuid.UUID(s).bytes for s in (
        "0123abcd-0000-5000-8000-00000000000a", "f0e1d2c3-b4a5-5968-8776-655443322110")),
        np.uint8).reshape(2, 16)
    buf = F.encode_docpath_shard(keys, [2, 1], [1, 2, 4], [5, 9, 4096], [16384, 0, 65535],
                                 [16384, 65535, 0], [7, 7, 42])
    assert buf.hex() == CMDP_HEX and len(buf) == 16 + 48 + 48
    d = F.decode_docpath_shard(buf)
    assert d["docs"]["first"].tolist() == [0, 2] and d["docs"]["count"].tolist() == [2, 1]
    assert d["records"]["page"].tolist() == [5, 9, 4096]


CMPO_HEX = "434d504f0100080000100000020000000040ffbf07000000ffff0000c6030000"


def test_cmpo_golden():
    buf = F.encode_positions_shard(4096, [16384, 65535], [49151, 0], [7, 966])
    assert buf.hex() == CMPO_HEX and len(buf) == 32
    d = F.decode_positions_shard(buf)
    assert d["first"] == 4096 and d["records"]["topic"].tolist() == [7, 966]


def test_components():
    lab = m7.components(7, np.array([5, 1, 3]), np.array([3, 2, 0]))
    assert lab.tolist() == [0, 1, 1, 0, 4, 0, 6]


# ---------------------------------------------------------------- end to end (CPU FAISS)

faiss = pytest.importorskip("faiss")


@pytest.fixture(scope="module")
def m7run(tmp_path_factory):
    """A synthetic generation where doc 1 is a copy of doc 0, and 30 blank pages are spread
    over 30 documents (one common group)."""
    import uuid
    from test_pipeline import FakeBackend
    root = tmp_path_factory.mktemp("m7")
    rng = np.random.default_rng(4)
    D = 320
    docs = [uuid.uuid4() for _ in range(40)]
    rows = []                                    # (doc, page, vector)
    base = S.B.l2n(rng.standard_normal((4, D)))
    for d in range(2, 40):
        for p in range(1, 31):
            rows.append((d, p, base[d % 4] + 0.6 * rng.standard_normal(D) / np.sqrt(D) * 8))
    own_dir = S.B.l2n(rng.standard_normal((1, D)))[0]     # a report: its pages are similar
    orig = [own_dir + 0.4 * S.B.l2n(rng.standard_normal((1, D)))[0] for _ in range(12)]
    for p in range(12):
        rows.append((0, p + 1, orig[p]))
        rows.append((1, p + 1, orig[p]))         # exact copy: doc 1 = doc 0
    blank = rng.standard_normal(D)
    for d in range(2, 32):
        rows.append((d, 99, blank))              # one blank page in 30 documents
    n = len(rows)
    x = S.B.l2n(np.stack([r[2] for r in rows]))
    keys = [uuid.uuid5(docs[r[0]], f"page:{r[1]}") for r in rows]
    e = root / "export"
    e.mkdir()
    x.astype("<f4").tofile(e / "summaries.f32")
    (e / "keys.u128").write_bytes(b"".join(k.bytes for k in keys))
    (e / "doc.u128").write_bytes(b"".join(docs[r[0]].bytes for r in rows))
    np.array([r[1] for r in rows], "<u4").tofile(e / "pageno.u32")
    with open(e / "docs.jsonl", "w") as f:
        for i, d in enumerate(docs):
            f.write(json.dumps({"doc_id": str(d), "filename": f"DTIC_ADA{100000 + i}.pdf"}) + "\n")
    (e / "manifest.json").write_text(json.dumps({"collection": "t", "rows": n, "count_before": n,
                                                 "count_after": n, "bad_doc_id": 0}))
    ch = root / "chunks"
    ch.mkdir()
    with open(ch / "chunks.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps({"d": str(docs[r[0]]), "p": r[1], "q": r[1], "t": " ".join([W4[r[0] % 4], W7[r[0] % 7], W5[r[1] % 5]])}) + "\n")
    exp, run, gen = S.Export(str(e)), str(root / "run"), str(root / "g")
    be = FakeBackend()
    S.cluster(exp, run, be, k1=6, k2=2, iters=8)
    S.layout(exp, run, be)
    S.labels(exp, run, str(ch), min_df=1)
    S.report(exp, run, n_eval=200)
    S.assemble(exp, run, gen, "g9", cap=128)
    out = str(root / "m7")
    m7.edges(str(e), gen, out, k=5, device="cpu", n_eval=300)
    m7.topic_graph(gen, out)
    m7.doc_graph(gen, out, m=6, common=20)
    m7.docpaths(gen, out)
    m7.positions(gen, out)
    rep = m7.report(gen, out)
    m7.relations(gen, out)
    return {"gen": gen, "out": out, "rep": rep, "n": n, "docs": docs}


def test_m7_groups_and_edges(m7run):
    r, out = m7run["rep"], m7run["out"]
    assert r["edges"]["recall"]["recall_at_k"] == 1.0
    assert r["edges"]["missed_duplicate_links"] == 0
    assert r["dup_groups"]["groups"] == 13                 # 12 copied pages + 1 blank group
    assert r["dup_groups"]["largest"] == 30
    assert r["dup_groups"]["pages_in_groups"] == 24 + 30
    E = m7.load_edges(out)
    nbr, grp = E["nbr"], E["group"]
    assert (nbr != F.NO_EDGE).all()
    own = np.where(grp >= 0, grp, np.arange(len(grp)))
    for i in range(len(nbr)):
        assert own[i] not in nbr[i]                        # never the page itself / its group
        assert len(set(own[nbr[i]])) == len(nbr[i])        # distinct contents
    gids = set(E["gids"].tolist())
    for v in nbr.ravel():
        assert grp[v] < 0 or v in gids                     # a group appears as its representative


def test_m7_doc_graph(m7run):
    gen = m7.Gen(m7run["gen"])
    d = F.decode_doc_graph(open(os.path.join(m7run["out"], "doc_graph.bin"), "rb").read())
    dk = [bytes(k) for k in gen.doc_keys]
    a, b = dk.index(m7run["docs"][0].bytes), dk.index(m7run["docs"][1].bytes)
    assert d["rel"][a, 0] == b and d["dup"][a, 0] == 12   # the copy is the top relation
    assert d["q"][a, 0] > 0
    st = json.load(open(os.path.join(m7run["out"], "doc_graph.stats.json")))
    assert st["common_groups"] == 1 and st["pages_in_common_groups"] == 30
    # the blank group does not make documents 2..31 duplicates of each other
    for i in range(len(dk)):
        if i not in (a, b):
            assert d["dup"][i].max() == 0


def test_m7_topic_graph(m7run):
    g = json.load(open(os.path.join(m7run["out"], "topic_graph.json")))
    assert len(g["nodes"]) == 6
    assert all(l["a"] < l["b"] and 0 <= l["w"] <= 1 for l in g["links"])
    deg = {n["id"]: 0 for n in g["nodes"]}
    for l in g["links"]:
        deg[l["a"]] += 1
        deg[l["b"]] += 1
    assert min(deg.values()) >= 1


def test_m7_docpaths(m7run):
    gen = m7.Gen(m7run["gen"])
    _, le = F.decode_lookup(open(os.path.join(m7run["gen"], "lookup.bin"), "rb").read())
    kv = le["key"].tolist()
    lk = {bytes(k): (int(x), int(y), int(t)) for k, x, y, t in zip(kv, le["x"].tolist(), le["y"].tolist(), le["topic"].tolist())}
    seen = 0
    for sb in range(256):
        d = F.decode_docpath_shard(open(os.path.join(m7run["out"], "docpaths", f"{sb:02x}.bin"), "rb").read())
        for doc in d["docs"]:
            assert bytes(doc["doc"])[0] == sb
            r = d["records"][doc["first"]:doc["first"] + doc["count"]]
            assert np.all(np.diff(r["page_number"].astype(np.int64)) > 0)
            for rec in r:
                p = int(rec["page"])
                assert bytes(gen.docs[p]) == bytes(doc["doc"]) and gen.pagenos[p] == rec["page_number"]
                assert lk[bytes(gen.keys[p])] == (rec["x"], rec["y"], rec["topic"])
                seen += 1
    assert seen == m7run["n"]


def test_m7_relations(m7run):
    import hashlib
    out = m7run["out"]
    man = json.load(open(os.path.join(out, "relations.json")))
    assert man["format"] == "cmrelations" and man["version"] == 1 and man["generation"] == "g9"
    f = man["files"]
    for name, path in (("dup_groups", "dup_groups.bin"), ("doc_graph", "doc_graph.bin"),
                       ("topic_graph", "topic_graph.json")):
        assert f[name]["sha256"] == hashlib.sha256(open(os.path.join(out, path), "rb").read()).hexdigest()
    hs = "".join(hashlib.sha256(open(os.path.join(out, "edges", f"{i}.bin"), "rb").read()).hexdigest()
                 for i in range(f["edges"]["shards"]))
    assert f["edges"]["sha256"] == hashlib.sha256(hs.encode()).hexdigest()
    hs = "".join(hashlib.sha256(open(os.path.join(out, "docpaths", f"{i:02x}.bin"), "rb").read()).hexdigest()
                 for i in range(256))
    assert f["docpaths"]["sha256"] == hashlib.sha256(hs.encode()).hexdigest()
    hs = "".join(hashlib.sha256(open(os.path.join(out, "positions", f"{i}.bin"), "rb").read()).hexdigest()
                 for i in range(f["positions"]["shards"]))
    assert f["positions"]["sha256"] == hashlib.sha256(hs.encode()).hexdigest()
    assert f["positions"]["format"] == "CMPO" and "mutable" in man["cache_rule"]
    assert f["edges"]["k"] == 5 and f["doc_graph"]["m"] == 6 and f["docpaths"]["shards"] == 256
    assert man["params"] == {"duplicate_cos": 0.99999, "common_group_docs": 20, "doc_min_edges": 2,
                             "topic_top_per_topic": 5, "topic_min_w": 0.02}


def test_m7_positions(m7run):
    gen = m7.Gen(m7run["gen"])
    n, seen = gen.n, 0
    for sidx in range(-(-n // F.PAGES_PER_SHARD)):
        d = F.decode_positions_shard(open(os.path.join(m7run["out"], "positions", f"{sidx}.bin"), "rb").read())
        r = d["records"]
        sl = slice(d["first"], d["first"] + len(r))
        assert np.array_equal(r["x"], gen.x16[sl]) and np.array_equal(r["y"], gen.y16[sl])
        assert np.array_equal(r["topic"], gen.topic[sl]) and not r["reserved"].any()
        seen += len(r)
    assert seen == n
