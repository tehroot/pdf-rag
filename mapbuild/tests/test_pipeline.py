"""End to end on a synthetic export, with a numpy-only fake backend (no FAISS, UMAP, GPU,
or Qdrant). Checks the step contract: the files, the report gate, the generation folder."""
import json
import os
import uuid

import numpy as np
import pytest

from mapbuild import formats as F
from mapbuild import steps as S
from mapbuild.backends.base import Backend, dissolve_small, l2n

N, D = 3000, 320
WORDS = [["radar", "antenna", "signal"], ["corrosion", "steel", "coating"],
         ["helicopter", "rotor", "blade"], ["vaccine", "malaria", "clinical"]]


class FakeBackend(Backend):
    name = "fake"

    def kmeans(self, x, k, seed, iters, weights=None):
        rng = np.random.default_rng(seed)
        c = x[rng.choice(len(x), k, replace=False)].copy()
        for _ in range(iters):
            lab = np.argmax(x @ c.T, axis=1)
            for j in range(k):
                m = lab == j
                if m.any():
                    w = None if weights is None else weights[m]
                    c[j] = np.average(x[m], axis=0, weights=w)
            c = l2n(c)
        return np.argmax(x @ c.T, axis=1).astype(np.int64), c, {"impl": "fake", "seconds": 0.0}

    def layout(self, x, seed, n_neighbors, min_dist, init=None):
        p = np.random.default_rng(seed).standard_normal((x.shape[1], 2)).astype(np.float32)
        return x @ p * 50 + 7, {"impl": "fake projection", "seeded": True, "seconds": 0.0}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("mb")
    exp_d, ch_d, run = root / "export", root / "chunks", str(root / "run")
    exp_d.mkdir(); ch_d.mkdir()
    rng = np.random.default_rng(0)
    centers = l2n(rng.standard_normal((4, D)))
    grp = rng.integers(0, 4, N)
    x = l2n(centers[grp] + 0.3 * rng.standard_normal((N, D)) / np.sqrt(D) * 4)
    docs = [uuid.uuid4() for _ in range(60)]
    doc_of = rng.integers(0, 60, N)
    pageno = np.zeros(N, dtype=np.uint32)
    seen = {}
    for i, d in enumerate(doc_of):
        seen[d] = seen.get(d, 0) + 1
        pageno[i] = seen[d]
    keys = [uuid.uuid5(docs[d], f"page:{p}") for d, p in zip(doc_of, pageno)]
    x.astype("<f4").tofile(exp_d / "summaries.f32")
    (exp_d / "keys.u128").write_bytes(b"".join(k.bytes for k in keys))
    (exp_d / "doc.u128").write_bytes(b"".join(docs[d].bytes for d in doc_of))
    pageno.astype("<u4").tofile(exp_d / "pageno.u32")
    with open(exp_d / "docs.jsonl", "w") as f:
        for i, d in enumerate(docs):
            name = f"DTIC_ADA{100000 + i:06d}.pdf" if i % 10 else f"notes-{i}.pdf"
            f.write(json.dumps({"doc_id": str(d), "filename": name}) + "\n")
    (exp_d / "manifest.json").write_text(json.dumps(
        {"collection": "test_pages", "rows": N, "count_before": N, "count_after": N, "bad_doc_id": 0,
         "started": "t0", "finished": "t1"}))
    with open(ch_d / "chunks.jsonl", "w") as f:
        for i in range(N):
            w = WORDS[grp[i]]
            f.write(json.dumps({"d": str(docs[doc_of[i]]), "p": int(pageno[i]), "q": int(pageno[i]),
                                "t": " ".join(rng.choice(w, 30)) + " report the of"}) + "\n")
        f.write(json.dumps({"d": str(uuid.uuid4()), "p": 1, "q": 1, "t": "orphan chunk"}) + "\n")

    exp = S.Export(str(exp_d))
    be = FakeBackend()
    S.cluster(exp, run, be, k1=8, k2=3, iters=10)
    S.layout(exp, run, be)
    S.labels(exp, run, str(ch_d), min_df=1)
    rep = S.report(exp, run, n_eval=500)
    gen = str(root / "g9")
    S.assemble(exp, run, gen, "g9", cap=256)
    return {"exp": exp, "run": run, "gen": gen, "rep": rep, "grp": grp}


def test_report_gate(built):
    r = built["rep"]
    assert all(r["gate"].values()), r["gate"]
    assert r["counts"]["documents"] == 60
    assert r["counts"]["documents_without_accession"] == 6
    assert r["labels"]["no_page"] == 1
    assert 0.0 <= r["layout"]["knn15_preservation"] <= 1.0


def test_labels_follow_the_groups(built):
    lab = json.load(open(os.path.join(built["run"], "labels.json")))
    topic = np.load(os.path.join(built["run"], "cluster.npz"))["topic"]
    for t, terms in enumerate(lab["topics"]):
        mem = topic == t
        if not mem.any():
            continue
        g = np.bincount(built["grp"][mem]).argmax()
        assert set(terms[:3]) <= set(WORDS[g]), (t, terms)


def test_generation_folder(built):
    g, exp = built["gen"], built["exp"]
    meta = json.load(open(os.path.join(g, "meta.json")))
    assert meta["publish_set"] == ["meta.json", "tiles/", "pages/", "docs.bin"]
    assert meta["server_side"] == ["lookup.bin"]
    assert len(meta["topics"]) == 8 and len(meta["regions"]) == 3
    assert sum(t["size"] for t in meta["topics"]) == N
    gen, e = F.decode_lookup(open(os.path.join(g, "lookup.bin"), "rb").read())
    assert gen == "g9" and len(e) == N
    assert meta["lookup"]["entries"] == N
    # lookup and tiles agree on topic and position, joined by page index -> key
    first = {}
    for s in range(meta["pages"]["shards"]):
        f0, pe = F.decode_page_shard(open(os.path.join(g, "pages", f"{s}.bin"), "rb").read())
        for j, k in enumerate(pe["key"].tolist()):
            first[f0 + j] = bytes(k)
    lk = {bytes(k): (x, y, t) for k, x, y, t in zip(e["key"].tolist(), e["x"].tolist(),
                                                     e["y"].tolist(), e["topic"].tolist())}
    zmax = meta["tiles"]["zmax"]
    idx = json.load(open(os.path.join(g, "tiles", "index.json")))
    seen = 0
    for tx, ty, count, total in idx["levels"][str(zmax)]:
        t = F.decode_tile(open(os.path.join(g, "tiles", str(zmax), str(tx), f"{ty}.bin"), "rb").read())
        assert t["count"] == t["total"] == count == total
        for r in t["records"]:
            lx, ly, lt = lk[first[int(r["page"])]]
            gx = (tx + r["x"] / 65536.0) / (1 << zmax)
            assert abs(gx - lx / 65535.0) < 2e-5 + 1.0 / (1 << zmax) / 65536.0
            assert lt == r["topic"]
            seen += 1
    assert seen == N
    docs = F.decode_docs(open(os.path.join(g, "docs.bin"), "rb").read())
    assert len(docs) == 60 and (docs["accession"] == b"").sum() == 6
    with pytest.raises(FileExistsError):
        S.assemble(exp, built["run"], g, "g9")


def test_dissolve_small():
    x = l2n(np.random.default_rng(2).standard_normal((100, 8)))
    lab = np.r_[np.zeros(60, int), np.ones(37, int), np.full(3, 2)]
    cent = l2n(np.stack([x[lab == j].mean(0) for j in range(3)]))
    lab2, cent2, nd = dissolve_small(x, lab, cent, floor=5)
    assert nd == 1 and len(cent2) == 2 and set(lab2) == {0, 1}


def test_normalize():
    m = S.normalize(np.array([[0.0, 0.0], [10.0, 5.0]]))
    assert np.allclose(m[:, 0], [0.01, 0.99])
    assert np.allclose(m[:, 1], [0.745, 0.255])   # y down, centered
