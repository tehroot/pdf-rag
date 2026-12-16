"""M7 relationships on the map (plan §4.5, formats §4.5.1): a g1 extension.

  edges        kind 1: k nearest pages per page (cosine of the summaries), CMEG shards
  topic-graph  kind 3: kind-1 edges aggregated per topic pair -> topic_graph.json
  doc-graph    kind D: kind-1 edges aggregated per document pair -> doc_graph.bin (CMDG)
  m7-report    recall sample, degree stats, graph density -> m7.json

Inputs: the export (summaries, keys) and the published generation folder (pages/,
docs.bin, lookup.bin, meta.json), so the outputs agree with the files the browser has.
No new layout and no new topics. Outputs go to --out (a work folder, never the
generation folder: the publish is an operator step).
"""
import glob
import hashlib
import json
import os
import time

import numpy as np

from . import formats as F
from .backends.base import l2n

LO, HI = 0.5, 1.0


def _dump(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def _key_view(keys):
    return np.ascontiguousarray(keys, dtype=np.uint8).view("V16").ravel()


# ---------------------------------------------------------------- generation folder

class Gen:
    """Read-only view of a published generation folder."""

    def __init__(self, d):
        self.dir = d
        self.meta = json.load(open(os.path.join(d, "meta.json")))
        n = self.meta["n_points"]
        keys = np.empty((n, 16), np.uint8)
        docs = np.empty((n, 16), np.uint8)
        pagenos = np.empty(n, np.uint32)
        for s in range(self.meta["pages"]["shards"]):
            first, e = F.decode_page_shard(open(os.path.join(d, "pages", f"{s}.bin"), "rb").read())
            keys[first:first + len(e)] = np.frombuffer(e["key"].tobytes(), np.uint8).reshape(-1, 16)
            docs[first:first + len(e)] = np.frombuffer(e["doc"].tobytes(), np.uint8).reshape(-1, 16)
            pagenos[first:first + len(e)] = e["page_number"]
        self.n, self.keys, self.docs, self.pagenos = n, keys, docs, pagenos   # by page index
        de = F.decode_docs(open(os.path.join(d, "docs.bin"), "rb").read())
        self.doc_keys = np.frombuffer(de["doc"].tobytes(), np.uint8).reshape(-1, 16)
        # doc index per page: docs.bin is sorted by doc_id bytes -> searchsorted on the view
        dv = _key_view(self.doc_keys)
        self.doc_index = np.searchsorted(dv, _key_view(docs)).astype(np.int64)
        assert np.all(dv[self.doc_index] == _key_view(docs)), "a page's doc_id is not in docs.bin"
        _, le = F.decode_lookup(open(os.path.join(d, "lookup.bin"), "rb").read())
        lk = np.frombuffer(le["key"].tobytes(), np.uint8).reshape(-1, 16)
        pos = np.searchsorted(_key_view(lk), _key_view(keys))
        assert np.all(_key_view(lk)[pos] == _key_view(keys)), "a page is not in lookup.bin"
        self.topic = le["topic"][pos].astype(np.int64)                         # by page index
        self.x16, self.y16 = le["x"][pos].copy(), le["y"][pos].copy()          # lookup u16
        self.xy = np.stack([le["x"][pos], le["y"][pos]], 1).astype(np.float64) / 65535.0

    def page_index_of_keys(self, keys):
        """Page index for each key (N, 16) uint8; all keys must be on the map."""
        kv = _key_view(self.keys)
        order = np.argsort(kv)
        pos = np.searchsorted(kv[order], _key_view(keys))
        pidx = order[pos]
        assert np.all(kv[pidx] == _key_view(keys)), "an exported page is not in the page table"
        return pidx.astype(np.int64)


def load_edges(out):
    """All CMEG shards + dup_groups.bin of an M7 out folder.
    Returns dict: nbr (n, k) int64, q (n, k) uint8, group (n,) int64 (-1 = unique), lo, hi,
    and the CSR of the groups."""
    shards = sorted(glob.glob(os.path.join(out, "edges", "*.bin")),
                    key=lambda p: int(os.path.basename(p)[:-4]))
    parts = [F.decode_edge_shard(open(p, "rb").read()) for p in shards]
    for i, p in enumerate(parts):
        assert p["first"] == i * F.PAGES_PER_SHARD
    g = np.concatenate([p["dup_group"] for p in parts]).astype(np.int64)
    g[g == F.NO_EDGE] = -1
    du = F.decode_dup_groups(open(os.path.join(out, "dup_groups.bin"), "rb").read())
    return {"nbr": np.concatenate([p["nbr"] for p in parts]).astype(np.int64),
            "q": np.concatenate([p["q"] for p in parts]), "group": g,
            "lo": parts[0]["lo"], "hi": parts[0]["hi"],
            "gids": du["group_ids"].astype(np.int64), "offsets": du["offsets"].astype(np.int64),
            "members": du["members"].astype(np.int64)}


# ---------------------------------------------------------------- kind 1: page edges

DUP_THR = 0.99999      # cosine at or above: the same page content (an exact-duplicate group)
PASS1_K = 64           # pass 1 depth for the duplicate pairs


def knn(x, index_rows, k, device="gpu", batch=65536):
    """Exact k nearest of every row of x among x[index_rows] by inner product (= cosine on
    unit vectors). FAISS flat index. Returns (D, I) with I = rows of x."""
    import faiss
    xi = np.ascontiguousarray(x[index_rows])
    if device == "gpu":
        res = faiss.StandardGpuResources()
        index = faiss.GpuIndexFlatIP(res, x.shape[1])
    else:
        index = faiss.IndexFlatIP(x.shape[1])
    index.add(xi)
    D = np.empty((len(x), k), np.float32)
    I = np.empty((len(x), k), np.int64)
    for s in range(0, len(x), batch):
        D[s:s + batch], I[s:s + batch] = index.search(x[s:s + batch], k)
    if np.any(I < 0):
        raise ValueError("FAISS returned -1")
    return D, np.asarray(index_rows)[I]


def components(n, i, j):
    """Connected components of the graph (i, j) on n nodes: label = the smallest node."""
    lab = np.arange(n)
    while True:
        m = np.minimum(lab[i], lab[j])
        new = lab.copy()
        np.minimum.at(new, i, m)
        np.minimum.at(new, j, m)
        while True:                       # pointer jumping
            nn = new[new]
            if np.array_equal(nn, new):
                break
            new = nn
        if np.array_equal(new, lab):
            return lab
        lab = new


def dup_groups(D1, I1, n):
    """Exact-duplicate groups from pass 1 (page index space): connected components of the
    pairs with cosine >= DUP_THR. Returns group id per page (the smallest page index of its
    group; -1 if the page is unique)."""
    rows = np.repeat(np.arange(n), D1.shape[1])
    m = (D1.ravel() >= DUP_THR) & (I1.ravel() != rows)
    lab = components(n, rows[m], I1.ravel()[m])
    size = np.bincount(lab, minlength=n)
    return np.where(size[lab] >= 2, lab, -1)


def recall_sample(x, index_rows, own, nbr, sims, k, n_eval=2000, seed=1234, block=200):
    """Tie-aware recall of the pass-2 edges against an exact check on a sample of pages,
    over the same dedup index (own page / own group excluded): an edge counts as correct
    if its exact similarity is >= the exact k-th similarity minus 1e-6."""
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(x), min(n_eval, len(x)), replace=False)
    xi = x[index_rows]
    pos_of = np.full(len(x), -1)
    pos_of[index_rows] = np.arange(len(index_rows))
    good, err = 0, 0.0
    for s in range(0, len(idx), block):
        q = idx[s:s + block]
        sim = (x[q] @ xi.T).astype(np.float64)
        sim[np.arange(len(q)), pos_of[own[q]]] = -np.inf
        kth = -np.partition(-sim, k - 1, axis=1)[:, k - 1]
        got = np.take_along_axis(sim, pos_of[nbr[q]], 1)
        good += int((got >= kth[:, None] - 1e-6).sum())
        err = max(err, float(np.abs(got - sims[q]).max()))
    return {"recall_at_k": good / (len(idx) * k), "sample": int(len(idx)), "seed": seed,
            "max_abs_sim_error": err,
            "rule": "edge correct if exact sim >= exact k-th sim - 1e-6 (ties count), "
                    "over the dedup index, own page / own group excluded"}


def edges(export_dir, gen_dir, out, k=10, device="gpu", n_eval=2000):
    """Pass 1: exact PASS1_K nearest of every page -> exact-duplicate groups.
    Pass 2: exact k + 2 nearest against a dedup index (unique pages + one representative per
    group = its smallest page index); drop the page itself / its own group -> k distinct
    neighbors per page. Works in page index order (rows are re-ordered first)."""
    from .steps import Export
    od = os.path.join(out, "edges")
    if os.path.exists(od):
        raise FileExistsError(f"{od} exists")
    os.makedirs(out, exist_ok=True)
    exp, gen = Export(export_dir), Gen(gen_dir)
    assert exp.n == gen.n, "export and generation differ in size"
    n = gen.n
    row_to_pidx = gen.page_index_of_keys(exp.keys)
    x = np.empty((n, exp.summaries.shape[1]), np.float32)
    x[row_to_pidx] = exp.x()                                      # x by page index
    t0 = time.perf_counter()
    D1, I1 = knn(x, np.arange(n), PASS1_K, device)
    t1 = time.perf_counter() - t0
    group = dup_groups(D1, I1, n)
    del D1, I1
    own = np.where(group >= 0, group, np.arange(n))
    index_rows = np.flatnonzero(own == np.arange(n))              # unique pages + representatives
    t0 = time.perf_counter()
    D2, I2 = knn(x, index_rows, k + 2, device)
    t2 = time.perf_counter() - t0
    drop = I2 == own[:, None]
    keep = np.argsort(drop, axis=1, kind="stable")[:, :k]
    nbr = np.take_along_axis(I2, keep, 1)
    sims = np.take_along_axis(D2, keep, 1)
    order = np.lexsort((nbr, -sims.astype(np.float64)), axis=1)
    nbr, sims = np.take_along_axis(nbr, order, 1), np.take_along_axis(sims, order, 1)
    missed = int((sims[:, 0] >= DUP_THR).sum())                   # a duplicate not grouped
    rec = recall_sample(x, index_rows, own, nbr, sims, k, n_eval)
    q = F.quantize_u8(sims, LO, HI)
    dup_u32 = np.where(group >= 0, group, F.NO_EDGE).astype(np.uint32)
    tmp = od + ".tmp"
    os.makedirs(tmp, exist_ok=True)
    per = F.PAGES_PER_SHARD
    for s in range(0, n, per):
        with open(os.path.join(tmp, f"{s // per}.bin"), "wb") as f:
            f.write(F.encode_edge_shard(s, nbr[s:s + per], dup_u32[s:s + per], q[s:s + per], LO, HI))
    os.rename(tmp, od)
    # CSR of the groups
    gp = np.flatnonzero(group >= 0)
    o = np.lexsort((gp, group[gp]))
    members = gp[o]
    gids, starts = np.unique(group[members], return_index=True)
    offsets = np.r_[starts, len(members)]
    with open(os.path.join(out, "dup_groups.bin"), "wb") as f:
        f.write(F.encode_dup_groups(gids, offsets, members))
    sizes = np.diff(offsets)
    info = {"k": k, "device": device, "exact": True, "dup_threshold": DUP_THR,
            "pass1_k": PASS1_K, "pass1_seconds": t1, "pass2_seconds": t2,
            "index": "FAISS FlatIP" + (" (GPU)" if device == "gpu" else ""),
            "pages": n, "edges": int(n * k), "dedup_index_size": int(len(index_rows)),
            "dup_groups": int(len(gids)), "pages_in_groups": int(len(members)),
            "largest_group": int(sizes.max()) if len(sizes) else 0,
            "groups_at_pass1_depth": int((sizes >= PASS1_K).sum()),
            "missed_duplicate_links": missed,
            "sim_quantization": {"lo": LO, "hi": HI, "rule": "q = round(255 clamp((s-lo)/(hi-lo),0,1))"},
            "recall": rec, "faiss": __import__("faiss").__version__}
    _dump(os.path.join(out, "edges.json"), info)
    print(json.dumps(info))


# ---------------------------------------------------------------- shared aggregation

def _pairs(src_grp, dst_grp, G, k, size):
    """Ordered group pairs (a, b), a != b, from edge endpoints already mapped to groups.
    Returns (a, b, e_ab, e_ba, w) for every ordered pair with e_ab + e_ba > 0, and the
    self counts per group. w = (e_ab / (k size_a) + e_ba / (k size_b)) / 2."""
    selfc = np.bincount(src_grp[src_grp == dst_grp], minlength=G)
    m = src_grp != dst_grp
    code = src_grp[m] * G + dst_grp[m]
    uc, cnt = np.unique(code, return_counts=True)
    if len(uc) == 0:
        z = np.zeros(0, np.int64)
        return z, z, z, z, np.zeros(0), selfc
    allc = np.unique(np.concatenate([uc, (uc % G) * G + uc // G]))

    def count(c):
        p = np.minimum(np.searchsorted(uc, c), len(uc) - 1)
        return np.where(uc[p] == c, cnt[p], 0)

    e_ab = count(allc)
    e_ba = count((allc % G) * G + allc // G)
    a, b = allc // G, allc % G
    w = 0.5 * (e_ab / (k * size[a]) + e_ba / (k * size[b]))
    return a, b, e_ab, e_ba, w, selfc


def _top_per_end(a, b, w, top):
    """Mask of undirected links (a < b) that are among the `top` strongest of a or of b."""
    ends = np.concatenate([a, b])
    li = np.tile(np.arange(len(a)), 2)
    order = np.lexsort((-np.concatenate([w, w]), ends))
    se = ends[order]
    starts = np.r_[0, np.flatnonzero(np.diff(se)) + 1]
    rank = np.arange(len(order)) - np.repeat(starts, np.diff(np.r_[starts, len(order)]))
    mask = np.zeros(len(a), bool)
    mask[li[order][rank < top]] = True
    return mask


# ---------------------------------------------------------------- kind 3: topic graph

def topic_graph(gen_dir, out, top_per_topic=5, min_w=0.02):
    gen, E = Gen(gen_dir), load_edges(out)
    nbr = E["nbr"]
    n, k = nbr.shape
    T = len(gen.meta["topics"])
    size = np.bincount(gen.topic, minlength=T).astype(np.float64)
    a, b, e_ab, e_ba, w, selfc = _pairs(np.repeat(gen.topic, k), gen.topic[nbr.ravel()], T, k, size)
    u = a < b
    a, b, nn, w = a[u], b[u], (e_ab + e_ba)[u], w[u]
    keep = (w >= min_w) | _top_per_end(a, b, w, top_per_topic)
    o = np.lexsort((b[keep], a[keep], -w[keep]))
    A, B, W, N = a[keep][o], b[keep][o], w[keep][o], nn[keep][o]
    nodes = [{"id": t["id"], "region": t["region"], "size": t["size"], "center": t["center"],
              "self": round(float(selfc[t["id"]] / (k * size[t["id"]])), 4) if size[t["id"]] else 0.0}
             for t in gen.meta["topics"]]
    links = [{"a": int(x), "b": int(y), "w": round(float(z), 5), "n": int(c)}
             for x, y, z, c in zip(A, B, W, N)]
    _dump(os.path.join(out, "topic_graph.json"),
          {"format": "cmtopicgraph", "version": 1, "generation": gen.meta["generation"], "k": k,
           "weight": "w = (n_ab / (k s_a) + n_ba / (k s_b)) / 2",
           "threshold": {"top_per_topic": top_per_topic, "min_w": min_w},
           "nodes": nodes, "links": links})
    deg = np.bincount(np.concatenate([A, B]), minlength=T)
    sh = [x["self"] for x in nodes]
    stats = {"links": len(links), "density": len(links) / (T * (T - 1) / 2),
             "pairs_with_any_edge": int(len(a)), "isolated_topics": int((deg == 0).sum()),
             "degree": {"min": int(deg.min()), "median": float(np.median(deg)), "max": int(deg.max())},
             "w": {"min": float(W.min()), "median": float(np.median(W)), "max": float(W.max())},
             "self_share": {"min": float(min(sh)), "median": float(np.median(sh)), "max": float(max(sh))},
             "cross_topic_edge_share": float(1 - selfc.sum() / (n * k))}
    _dump(os.path.join(out, "topic_graph.stats.json"), stats)
    print(json.dumps(stats))


# ---------------------------------------------------------------- kind D: document graph

COMMON_GROUP_DOCS = 20    # a duplicate group in more documents is common content


def _group_docs(gen, E):
    """Per group: its distinct doc indices (CSR) and the count."""
    gdoc = gen.doc_index[E["members"]]
    gidx = np.repeat(np.arange(len(E["gids"])), np.diff(E["offsets"]))
    pair = np.unique(gidx * (1 << 32) + gdoc)
    g_of, d_of = pair >> 32, pair & 0xFFFFFFFF
    ndocs = np.bincount(g_of, minlength=len(E["gids"]))
    return g_of, d_of, ndocs


def doc_graph(gen_dir, out, m=20, min_edges=2, common=COMMON_GROUP_DOCS):
    """Edges between documents. An edge to a group representative counts once for each
    document of that group. Groups in more than `common` documents (blank pages, standard
    forms) are left out: edges from or to their pages do not count, and they are not shared
    duplicates. dup = the number of (non-common) groups two documents share."""
    gen, E = Gen(gen_dir), load_edges(out)
    nbr, grp = E["nbr"], E["group"]
    n, k = nbr.shape
    C = len(gen.doc_keys)
    g_of, d_of, ndocs = _group_docs(gen, E)
    gpos = np.full(n, -1)
    gpos[E["gids"]] = np.arange(len(E["gids"]))                # representative -> group number
    common_page = np.zeros(n, bool)
    cg = np.flatnonzero(ndocs > common)
    for g in cg:
        common_page[E["members"][E["offsets"][g]:E["offsets"][g + 1]]] = True
    src = np.repeat(np.arange(n), k)
    dst = nbr.ravel()
    ok = ~common_page[src] & ~common_page[dst]
    src, dst = src[ok], dst[ok]
    # expand edges into groups: one row per document of the target group
    into = gpos[dst] >= 0
    gstart = np.searchsorted(g_of, np.arange(len(E["gids"])))
    s_plain, d_plain = gen.doc_index[src[~into]], gen.doc_index[dst[~into]]
    gi = gpos[dst[into]]
    reps = ndocs[gi]
    s_exp = np.repeat(gen.doc_index[src[into]], reps)
    first = np.repeat(gstart[gi], reps)
    within = np.arange(reps.sum()) - np.repeat(np.cumsum(reps) - reps, reps)
    d_exp = d_of[first + within]
    pages = np.bincount(gen.doc_index, minlength=C).astype(np.float64)
    a, b, e_ab, e_ba, w, _ = _pairs(np.r_[s_plain, s_exp], np.r_[d_plain, d_exp], C, k, pages)
    # shared duplicate groups per document pair (non-common groups only)
    gs = np.flatnonzero((ndocs >= 2) & (ndocs <= common))
    da, db = [], []
    for g in gs:
        ds = d_of[gstart[g]:gstart[g] + ndocs[g]]
        x, y = np.meshgrid(ds, ds)
        mk = x != y
        da.append(x[mk]); db.append(y[mk])
    dcode = np.unique(np.concatenate(da) * C + np.concatenate(db), return_counts=True) if da else (np.zeros(0, np.int64), np.zeros(0, np.int64))
    # candidates: enough edges, or any shared group
    code = a * C + b
    allc = np.union1d(code[(e_ab + e_ba) >= min_edges], dcode[0])
    pc = np.minimum(np.searchsorted(code, allc), max(len(code) - 1, 0))
    ww = np.where((len(code) > 0) & (code[pc] == allc), w[pc] if len(w) else 0, 0.0)
    pd = np.minimum(np.searchsorted(dcode[0], allc), max(len(dcode[0]) - 1, 0))
    dd = np.where((len(dcode[0]) > 0) & (dcode[0][pd] == allc), dcode[1][pd] if len(dcode[1]) else 0, 0)
    A, B = allc // C, allc % C
    o = np.lexsort((B, -ww, A))                                 # per doc: w desc, doc index asc
    A, B, ww, dd = A[o], B[o], ww[o], dd[o]
    starts = np.searchsorted(A, np.arange(C))
    rank = np.arange(len(A)) - starts[A]
    sel = rank < m
    rel = np.full((C, m), F.NO_EDGE, np.uint32)
    st = np.zeros((C, m))
    du = np.zeros((C, m), np.int64)
    rel[A[sel], rank[sel]] = B[sel]
    st[A[sel], rank[sel]] = ww[sel]
    du[A[sel], rank[sel]] = dd[sel]
    with open(os.path.join(out, "doc_graph.bin"), "wb") as f:
        f.write(F.encode_doc_graph(rel, st, du))
    filled = (rel != F.NO_EDGE).sum(1)
    stats = {"docs": C, "slots": m, "min_edges": min_edges, "common_group_docs": common,
             "common_groups": int(len(cg)), "pages_in_common_groups": int(common_page.sum()),
             "edges_left_out_common": int((~ok).sum()),
             "related_pairs": int(len(A)), "docs_without_relation": int((filled == 0).sum()),
             "slots_filled": {"min": int(filled.min()), "median": float(np.median(filled)),
                              "max": int(filled.max())},
             "top1_strength": {"p50": float(np.median(st[:, 0])), "p95": float(np.percentile(st[:, 0], 95)),
                               "max": float(st[:, 0].max())},
             "doc_pairs_sharing_dup_groups": int(len(dcode[0]) // 2),
             "docs_with_a_duplicate_relation": int((du > 0).any(1).sum())}
    _dump(os.path.join(out, "doc_graph.stats.json"), stats)
    print(json.dumps(stats))


# ---------------------------------------------------------------- kind 2: document paths

def docpaths(gen_dir, out):
    """docpaths/{00..ff}.bin (CMDP v1), sharded by the first byte of doc_id: per document,
    its pages in page-number order with page index, u16 x, y (lookup space) and topic."""
    gen = Gen(gen_dir)
    od = os.path.join(out, "docpaths")
    if os.path.exists(od):
        raise FileExistsError(f"{od} exists")
    tmp = od + ".tmp"
    os.makedirs(tmp, exist_ok=True)
    x16 = F.to_u16(gen.xy[:, 0])
    y16 = F.to_u16(gen.xy[:, 1])
    order = np.lexsort((gen.pagenos, gen.doc_index))            # by doc index, page number
    di = gen.doc_index[order]
    counts = np.bincount(gen.doc_index, minlength=len(gen.doc_keys))
    dstart = np.r_[0, np.cumsum(counts)[:-1]]
    first_byte = gen.doc_keys[:, 0]
    sizes = []
    for sb in range(256):
        docs = np.flatnonzero(first_byte == sb)                 # docs.bin order = byte order
        sel = np.concatenate([order[dstart[d]:dstart[d] + counts[d]] for d in docs]) \
            if len(docs) else np.zeros(0, np.int64)
        buf = F.encode_docpath_shard(gen.doc_keys[docs], counts[docs], gen.pagenos[sel], sel,
                                     x16[sel], y16[sel], gen.topic[sel])
        with open(os.path.join(tmp, f"{sb:02x}.bin"), "wb") as f:
            f.write(buf)
        sizes.append(len(buf))
    os.rename(tmp, od)
    dup_pn = int(np.sum((np.diff(gen.pagenos[order]) == 0) & (np.diff(di) == 0)))
    stats = {"shards": 256, "bytes": int(sum(sizes)), "shard_bytes": {"min": min(sizes), "max": max(sizes)},
             "docs": int(len(counts)), "pages": int(counts.sum()),
             "pages_per_doc": {"min": int(counts.min()), "median": float(np.median(counts)),
                               "max": int(counts.max())},
             "repeated_page_numbers": dup_pn}
    _dump(os.path.join(out, "docpaths.stats.json"), stats)
    print(json.dumps(stats))


# ---------------------------------------------------------------- positions

def positions(gen_dir, out):
    """positions/{s}.bin (CMPO v1), the same shards as pages/ and edges/: the lookup.bin
    position (u16 x, y) and the topic of every page index, so the browser can place the
    neighbors of an edge without loading tiles."""
    gen = Gen(gen_dir)
    od = os.path.join(out, "positions")
    if os.path.exists(od):
        raise FileExistsError(f"{od} exists")
    tmp = od + ".tmp"
    os.makedirs(tmp, exist_ok=True)
    per, total = F.PAGES_PER_SHARD, 0
    for s in range(0, gen.n, per):
        buf = F.encode_positions_shard(s, gen.x16[s:s + per], gen.y16[s:s + per], gen.topic[s:s + per])
        with open(os.path.join(tmp, f"{s // per}.bin"), "wb") as f:
            f.write(buf)
        total += len(buf)
    os.rename(tmp, od)
    stats = {"shards": -(-gen.n // per), "bytes": total, "pages": gen.n,
             "source": "lookup.bin u16 x, y and topic, by page index"}
    _dump(os.path.join(out, "positions.stats.json"), stats)
    print(json.dumps(stats))


# ---------------------------------------------------------------- report

def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _dir_hash(d, hexnames=False):
    """Hash of a shard folder: sha256 of the concatenated hex sha256 of its files in shard
    order (decimal names: numeric order; hex names: the same as byte order)."""
    if not os.path.isdir(d):
        return None
    fs = sorted(glob.glob(os.path.join(d, "*.bin")),
                key=lambda p: int(os.path.basename(p)[:-4], 16 if hexnames else 10))
    return {"files": len(fs), "bytes": sum(os.path.getsize(p) for p in fs),
            "sha256_of_file_hashes": hashlib.sha256("".join(_sha(p) for p in fs).encode()).hexdigest()}


def report(gen_dir, out):
    gen, E = Gen(gen_dir), load_edges(out)
    nbr, q = E["nbr"], E["q"]
    n, k = nbr.shape
    src = np.repeat(np.arange(n), k)
    indeg = np.bincount(nbr.ravel(), minlength=n)
    sims = E["lo"] + q.astype(np.float64) * (E["hi"] - E["lo"]) / 255.0
    length = np.sqrt(((gen.xy[src] - gen.xy[nbr.ravel()]) ** 2).sum(1))
    same_doc = gen.doc_index[src] == gen.doc_index[nbr.ravel()]
    recip = (nbr[nbr.ravel()] == src[:, None]).any(1)
    sizes = np.diff(E["offsets"])
    _, _, ndocs = _group_docs(gen, E)
    de = F.decode_docs(open(os.path.join(gen_dir, "docs.bin"), "rb").read())
    top = []
    for g in np.argsort(-sizes, kind="stable")[:10]:
        p = int(E["gids"][g])
        acc = de["accession"][gen.doc_index[p]].decode() or "(no accession)"
        top.append({"group": p, "pages": int(sizes[g]), "documents": int(ndocs[g]),
                    "topic": int(gen.topic[p]), "example": f"{acc} p. {int(gen.pagenos[p])}",
                    "topic_terms": gen.meta["topics"][int(gen.topic[p])]["terms"][:5]})
    files = sorted(glob.glob(os.path.join(out, "edges", "*.bin")), key=lambda p: int(os.path.basename(p)[:-4]))

    def f(name):
        p = os.path.join(out, name)
        return {"bytes": os.path.getsize(p), "sha256": _sha(p)}

    rep = {
        "generation": gen.meta["generation"], "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "edges": json.load(open(os.path.join(out, "edges.json"))),
        "edge_stats": {
            "in_degree": {"min": int(indeg.min()), "p50": float(np.median(indeg)),
                          "p99": float(np.percentile(indeg, 99)), "max": int(indeg.max()),
                          "zero": int((indeg == 0).sum())},
            "out_degree": {"k": k, "empty_slots": int((nbr == F.NO_EDGE).sum())},
            "similarity": {"p1": float(np.percentile(sims, 1)), "p50": float(np.median(sims)),
                           "q255_share": float((q == 255).mean())},
            "same_document_share": float(same_doc.mean()),
            "reciprocal_share": float(recip.mean()),
            "map_length": {"p50": float(np.median(length)), "p90": float(np.percentile(length, 90)),
                           "share_over_0.1": float((length > 0.1).mean())}},
        "dup_groups": {"groups": int(len(sizes)), "pages_in_groups": int(sizes.sum()),
                       "largest": int(sizes.max()) if len(sizes) else 0,
                       "size_2": int((sizes == 2).sum()),
                       "docs_per_group_max": int(ndocs.max()) if len(ndocs) else 0,
                       "top10": top},
        "topic_graph": json.load(open(os.path.join(out, "topic_graph.stats.json"))),
        "doc_graph": json.load(open(os.path.join(out, "doc_graph.stats.json"))),
        "docpaths": json.load(open(os.path.join(out, "docpaths.stats.json")))
        if os.path.exists(os.path.join(out, "docpaths.stats.json")) else None,
        "positions": json.load(open(os.path.join(out, "positions.stats.json")))
        if os.path.exists(os.path.join(out, "positions.stats.json")) else None,
        "files": {"edges/": {"shards": len(files), "bytes": sum(os.path.getsize(p) for p in files),
                             "sha256_of_shard_hashes": hashlib.sha256("".join(_sha(p) for p in files).encode()).hexdigest()},
                  "dup_groups.bin": f("dup_groups.bin"), "topic_graph.json": f("topic_graph.json"),
                  "doc_graph.bin": f("doc_graph.bin"),
                  "docpaths/": _dir_hash(os.path.join(out, "docpaths"), hexnames=True),
                  "positions/": _dir_hash(os.path.join(out, "positions"))},
        "publish": ["relations.json", "edges/", "dup_groups.bin", "topic_graph.json", "doc_graph.bin",
                    "docpaths/", "positions/"],
    }
    _dump(os.path.join(out, "m7.json"), rep)
    print(json.dumps({k2: rep[k2] for k2 in ("edge_stats", "dup_groups")}, indent=1))
    return rep


# ---------------------------------------------------------------- public manifest

def relations(gen_dir, out):
    """relations.json: the public manifest of the relation files of a generation. meta.json
    of a generation is immutable (and cached as such), so it cannot announce them; the
    browser reads relations.json, and a 404 means "no relations for this generation".
    relations.json itself is MUTABLE (kinds can be added to a generation later): serve it
    with Cache-Control no-cache (ETag revalidation) and invalidate it on each update. The
    data files stay immutable. Built from m7.json (run m7-report first)."""
    meta = json.load(open(os.path.join(gen_dir, "meta.json")))
    r = json.load(open(os.path.join(out, "m7.json")))
    e, fl, dg = r["edges"], r["files"], r["doc_graph"]
    tg = json.load(open(os.path.join(out, "topic_graph.json")))
    if r["generation"] != meta["generation"]:
        raise ValueError("m7.json is for another generation")
    man = {
        "format": "cmrelations", "version": 1, "generation": meta["generation"],
        "hash_rule": "sha256 = of the file; for a folder: sha256 of the concatenated lower-case "
                     "hex sha256 of its files in shard order",
        "cache_rule": "this manifest is mutable (no-cache, ETag); the files it lists are immutable",
        "files": {
            "edges": {"format": "CMEG", "version": 1, "path": "edges/{shard}.bin",
                      "shards": fl["edges/"]["shards"], "pages_per_shard": F.PAGES_PER_SHARD,
                      "k": e["k"], "lo": e["sim_quantization"]["lo"], "hi": e["sim_quantization"]["hi"],
                      "bytes": fl["edges/"]["bytes"], "sha256": fl["edges/"]["sha256_of_shard_hashes"]},
            "dup_groups": {"format": "CMDU", "version": 1, "path": "dup_groups.bin",
                           "groups": r["dup_groups"]["groups"], "pages": r["dup_groups"]["pages_in_groups"],
                           "bytes": fl["dup_groups.bin"]["bytes"], "sha256": fl["dup_groups.bin"]["sha256"]},
            "topic_graph": {"format": "cmtopicgraph", "version": 1, "path": "topic_graph.json",
                            "nodes": len(tg["nodes"]), "links": len(tg["links"]),
                            "bytes": fl["topic_graph.json"]["bytes"], "sha256": fl["topic_graph.json"]["sha256"]},
            "doc_graph": {"format": "CMDG", "version": 1, "path": "doc_graph.bin", "m": dg["slots"],
                          "docs": dg["docs"], "bytes": fl["doc_graph.bin"]["bytes"],
                          "sha256": fl["doc_graph.bin"]["sha256"]},
            "docpaths": {"format": "CMDP", "version": 1, "path": "docpaths/{xx}.bin",
                         "shards": fl["docpaths/"]["files"], "shard_key": "first byte of doc_id, 2 lower-case hex digits",
                         "bytes": fl["docpaths/"]["bytes"], "sha256": fl["docpaths/"]["sha256_of_file_hashes"]}},
        "params": {"duplicate_cos": e["dup_threshold"], "common_group_docs": dg["common_group_docs"],
                   "doc_min_edges": dg["min_edges"],
                   "topic_top_per_topic": tg["threshold"]["top_per_topic"],
                   "topic_min_w": tg["threshold"]["min_w"]},
    }
    if fl.get("positions/"):
        man["files"]["positions"] = {"format": "CMPO", "version": 1, "path": "positions/{shard}.bin",
                                     "shards": fl["positions/"]["files"],
                                     "pages_per_shard": F.PAGES_PER_SHARD,
                                     "bytes": fl["positions/"]["bytes"],
                                     "sha256": fl["positions/"]["sha256_of_file_hashes"]}
    _dump(os.path.join(out, "relations.json"), man)
    print(json.dumps({k: v["sha256"][:16] for k, v in man["files"].items()}))
    return man
