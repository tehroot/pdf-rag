"""Build steps after the export (plan §4.1). Each step reads and writes files in a run dir.

  export dir (export_pages.py)      summaries.f32, keys.u128, doc.u128, pageno.u32, docs.jsonl
  chunks dir (export_chunks.py)     chunks.jsonl
  run dir (one per backend)         cluster.npz, cluster.json, layout.npz, layout.json,
                                    labels.json, build_report.json/.md
  generation dir (immutable)        lookup.bin, meta.json, tiles/, pages/, docs.bin,
                                    build_report.json/.md

A step skips its work if its output exists (resume), unless force=True.
"""
import hashlib
import json
import math
import os
import platform
import resource
import shutil
import socket
import time

import numpy as np

from . import formats as F
from .backends import base as B

DIM = 320


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _peak_rss_gb():
    # Linux: KiB; macOS: bytes.
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / 1e6 if platform.system() == "Linux" else r / 1e9


def _dump(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=2)
    os.replace(tmp, path)


def _load_json(path):
    with open(path) as f:
        return json.load(f)


# ---------------------------------------------------------------- export

class Export:
    """Read-only view of an export dir (rows in Qdrant scroll order)."""

    def __init__(self, d):
        self.dir = d
        self.manifest = _load_json(os.path.join(d, "manifest.json"))
        n = self.manifest["rows"]
        self.n = n
        self.dim = int(self.manifest.get("dim", DIM))
        self.summaries = np.memmap(os.path.join(d, "summaries.f32"), "<f4", "r", shape=(n, self.dim))
        self.keys = np.fromfile(os.path.join(d, "keys.u128"), np.uint8).reshape(n, 16)
        self.docs = np.fromfile(os.path.join(d, "doc.u128"), np.uint8).reshape(n, 16)
        self.pagenos = np.fromfile(os.path.join(d, "pageno.u32"), "<u4")
        assert len(self.pagenos) == n

    def x(self):
        return B.l2n(np.asarray(self.summaries, dtype=np.float32))

    def doc_filenames(self):
        out = {}
        p = os.path.join(self.dir, "docs.jsonl")
        if os.path.exists(p):
            with open(p) as f:
                for line in f:
                    r = json.loads(line)
                    out.setdefault(r["doc_id"], r.get("filename"))
        return out


# ---------------------------------------------------------------- cluster (M2)

def cluster(exp, run, backend, k1=0, k2=40, seed=1234, iters=20, force=False):
    out = os.path.join(run, "cluster.npz")
    if os.path.exists(out) and not force:
        print(f"cluster: exists, skip ({out})")
        return
    os.makedirs(run, exist_ok=True)
    x = exp.x()
    k1 = k1 or int(round(math.sqrt(len(x))))
    t0 = time.perf_counter()
    topic, cent, info1 = backend.kmeans(x, k1, seed, iters)
    sizes = np.bincount(topic, minlength=len(cent)).astype(np.float32)
    # Regions: k-means of the topic centroids, weighted by topic size.
    region_of_topic, region_cent, info2 = backend.kmeans(B.l2n(cent), k2, seed, iters, weights=sizes)
    if len(cent) > 65535:
        raise ValueError("topic ids must fit u16")
    np.savez(out, topic=topic.astype(np.uint16), centroids=B.l2n(cent),
             region_of_topic=region_of_topic.astype(np.uint16), region_centroids=B.l2n(region_cent))
    _dump(os.path.join(run, "cluster.json"), {
        "backend": backend.name, "versions": backend.versions(), "seed": seed, "iters": iters,
        "k1_requested": k1, "k1": int(len(cent)), "k2": int(len(region_cent)),
        "topics": info1, "regions": info2,
        "seconds": info1["seconds"] + info2["seconds"],          # k-means only
        "step_seconds": time.perf_counter() - t0,                # incl. imports, versions()
        "peak_rss_gb": _peak_rss_gb(), "host": socket.gethostname(), "finished": _now()})
    print(f"cluster: {len(cent)} topics, {len(region_cent)} regions, "
          f"k-means {info1['seconds'] + info2['seconds']:.1f} s")


# ---------------------------------------------------------------- layout (M3)

def normalize(xy, margin=0.01):
    """Raw 2-D layout -> map space [0, 1]^2: uniform scale (aspect kept), centered,
    `margin` on each side of the long axis, y flipped so that y is down. float64."""
    xy = np.asarray(xy, dtype=np.float64)
    lo, hi = xy.min(axis=0), xy.max(axis=0)
    span = float((hi - lo).max()) or 1.0
    s = (1.0 - 2 * margin) / span
    mid = (lo + hi) / 2
    m = (xy - mid) * s + 0.5
    m[:, 1] = 1.0 - m[:, 1]
    return np.clip(m, 0.0, 1.0)


def warm_init(prev_lookup_path, keys, rng):
    """M3 hook: init coordinates from a previous generation's lookup.bin, joined by key.
    Pages not in the previous generation start at a random known point plus small noise.
    Not used for g1."""
    with open(prev_lookup_path, "rb") as f:
        _, e = F.decode_lookup(f.read())
    prev = {bytes(k): (x / 65535.0, y / 65535.0)
            for k, x, y in zip(e["key"].tolist(), e["x"].tolist(), e["y"].tolist())}
    init = np.full((len(keys), 2), np.nan)
    for i, k in enumerate(keys):
        p = prev.get(k.tobytes())
        if p is not None:
            init[i] = p
    known = np.flatnonzero(~np.isnan(init[:, 0]))
    miss = np.flatnonzero(np.isnan(init[:, 0]))
    if len(known) == 0:
        raise ValueError("no key of the previous generation is in this export")
    init[miss] = init[rng.choice(known, len(miss))] + rng.normal(0, 1e-3, (len(miss), 2))
    init[:, 1] = 1.0 - init[:, 1]   # map space y down -> layout y up
    return init.astype(np.float32), {"known": int(len(known)), "new": int(len(miss))}


def layout(exp, run, backend, seed=1234, n_neighbors=15, min_dist=0.1, init_from=None,
           force=False):
    out = os.path.join(run, "layout.npz")
    if os.path.exists(out) and not force:
        print(f"layout: exists, skip ({out})")
        return
    os.makedirs(run, exist_ok=True)
    x = exp.x()
    init, winfo = None, None
    if init_from:
        init, winfo = warm_init(init_from, exp.keys, np.random.default_rng(seed))
    xy, info = backend.layout(x, seed, n_neighbors, min_dist, init=init)
    if not np.all(np.isfinite(xy)):
        raise ValueError("layout has non-finite coordinates")
    np.savez(out, xy_raw=xy, xy_map=normalize(xy))
    _dump(os.path.join(run, "layout.json"), {
        "backend": backend.name, "versions": backend.versions(), "seed": seed,
        "n_neighbors": n_neighbors, "min_dist": min_dist, "metric": "cosine",
        "warm_start": winfo, "info": info, "peak_rss_gb": _peak_rss_gb(),
        "host": socket.gethostname(), "finished": _now()})
    print(f"layout: {info['seconds']:.1f} s")


# ---------------------------------------------------------------- labels (c-TF-IDF)

TOKEN = r"(?u)\b[a-zA-Z][a-zA-Z-]{2,}\b"


def ctfidf_top(counts, n_terms, vocab):
    """c-TF-IDF (class-based TF-IDF): counts (classes x V, scipy sparse).
    tf = count / words in the class; idf = log(1 + A / f_t), A = mean words per class,
    f_t = count of term t over all classes. Returns per class [(term, score), ...]."""
    import scipy.sparse as sp
    counts = sp.csr_matrix(counts, dtype=np.float64)
    words = np.asarray(counts.sum(axis=1)).ravel()
    ft = np.asarray(counts.sum(axis=0)).ravel()
    a = words.mean() if len(words) else 0.0
    idf = np.log1p(a / np.maximum(ft, 1.0))
    tf = sp.diags(1.0 / np.maximum(words, 1.0)) @ counts
    score = (tf @ sp.diags(idf)).tocsr()
    out = []
    for i in range(score.shape[0]):
        row = score.getrow(i)
        if row.nnz == 0:
            out.append([])
            continue
        top = np.argsort(-row.data)[:n_terms]
        out.append([(vocab[row.indices[j]], float(row.data[j])) for j in top])
    return out


def labels(exp, run, chunks_dir, n_terms=10, min_df=5, max_features=300_000, force=False,
           drop=None, out_name="labels.json"):
    """drop: optional term filter (term -> True to remove), for example
    pagetype.is_page_type_term for the subject labels (plan page-type-v1 §6.2)."""
    out = os.path.join(run, out_name)
    if os.path.exists(out) and not force:
        print(f"labels: exists, skip ({out})")
        return
    import scipy.sparse as sp
    from sklearn.feature_extraction.text import CountVectorizer

    cl = np.load(os.path.join(run, "cluster.npz"))
    topic, region_of_topic = cl["topic"].astype(np.int64), cl["region_of_topic"].astype(np.int64)
    k1, k2 = len(cl["centroids"]), len(cl["region_centroids"])

    # (doc, page) -> topic, vectorized: code = doc index * 2^24 + page number.
    import uuid
    doc_idx = {}
    dcol = np.empty(exp.n, dtype=np.int64)
    for i, d in enumerate(exp.docs):
        dcol[i] = doc_idx.setdefault(d.tobytes(), len(doc_idx))
    code = dcol * (1 << 24) + exp.pagenos.astype(np.int64)
    order = np.argsort(code)
    code_s, topic_s = code[order], topic[order]

    chunk_topic, stats = [], {"chunks": 0, "matched": 0, "no_page": 0, "empty_text": 0}

    def texts():
        with open(os.path.join(chunks_dir, "chunks.jsonl"), encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                stats["chunks"] += 1
                t = r.get("t") or ""
                if not t.strip():
                    stats["empty_text"] += 1
                    continue
                try:
                    di = doc_idx.get(uuid.UUID(str(r.get("d"))).bytes)
                except ValueError:
                    di = None
                p = r.get("p")
                if di is None or p is None:
                    stats["no_page"] += 1
                    continue
                c = di * (1 << 24) + int(p)
                j = np.searchsorted(code_s, c)
                if j >= len(code_s) or code_s[j] != c:
                    stats["no_page"] += 1
                    continue
                stats["matched"] += 1
                chunk_topic.append(int(topic_s[j]))
                yield t

    t0 = time.perf_counter()
    cv = CountVectorizer(token_pattern=TOKEN, lowercase=True, stop_words="english",
                         min_df=min_df, max_df=0.5, max_features=max_features, dtype=np.int32)
    xmat = cv.fit_transform(texts())
    vocab = cv.get_feature_names_out()
    dropped = 0
    if drop is not None:
        keep = np.array([not drop(w) for w in vocab])
        dropped = int((~keep).sum())
        xmat, vocab = xmat[:, np.flatnonzero(keep)], vocab[keep]
    ct = np.asarray(chunk_topic)
    ind = sp.csr_matrix((np.ones(len(ct)), (ct, np.arange(len(ct)))), shape=(k1, len(ct)))
    tcounts = (ind @ xmat).tocsr()
    rind = sp.csr_matrix((np.ones(k1), (region_of_topic, np.arange(k1))), shape=(k2, k1))
    rcounts = (rind @ tcounts).tocsr()
    top_t = ctfidf_top(tcounts, n_terms, vocab)
    top_r = ctfidf_top(rcounts, n_terms, vocab)
    stats.update(vocab=len(vocab), dropped_terms=dropped, seconds=time.perf_counter() - t0,
                 topics_without_terms=sum(1 for t in top_t if not t),
                 chunks_per_topic_min=int(np.bincount(ct, minlength=k1).min()) if len(ct) else 0,
                 rule="chunk -> topic of (doc_id, page_start); CountVectorizer english stop words, "
                      f"min_df={min_df}, max_df=0.5; c-TF-IDF top {n_terms}",
                 peak_rss_gb=_peak_rss_gb())
    _dump(out, {"topics": [[t for t, _ in r] for r in top_t],
                "topic_scores": [[round(s, 6) for _, s in r] for r in top_t],
                "regions": [[t for t, _ in r] for r in top_r], "stats": stats,
                "finished": _now()})
    print(f"labels: {stats}")


# ---------------------------------------------------------------- report (gate)

def knn_preservation(x_hi, y_lo, n_eval=5000, k=15, seed=1234, block=128):
    """Share of the k exact nearest neighbours (cosine, high-dim) of a point that are also
    among its k nearest in the 2-D layout. Sample of n_eval points against all points."""
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(x_hi), size=min(n_eval, len(x_hi)), replace=False)
    hits = 0
    for s in range(0, len(idx), block):
        q = idx[s:s + block]
        r = np.arange(len(q))
        sh = x_hi[q] @ x_hi.T
        sh[r, q] = -np.inf
        nn_hi = np.argpartition(-sh, k, axis=1)[:, :k]
        dl = ((y_lo[q, None, :] - y_lo[None, :, :]) ** 2).sum(-1)
        dl[r, q] = np.inf
        nn_lo = np.argpartition(dl, k, axis=1)[:, :k]
        hits += sum(len(set(a) & set(b)) for a, b in zip(nn_hi.tolist(), nn_lo.tolist()))
    return hits / (len(idx) * k)


def _spread(v):
    v = np.asarray(v)
    return {"min": int(v.min()), "p5": float(np.percentile(v, 5)), "median": float(np.median(v)),
            "p95": float(np.percentile(v, 95)), "max": int(v.max())}


def report(exp, run, n_eval=5000, seed=1234, force=False):
    out = os.path.join(run, "build_report.json")
    if os.path.exists(out) and not force:
        print(f"report: exists, skip ({out})")
        return _load_json(out)
    cl = np.load(os.path.join(run, "cluster.npz"))
    lay = np.load(os.path.join(run, "layout.npz"))
    cj, lj = _load_json(os.path.join(run, "cluster.json")), _load_json(os.path.join(run, "layout.json"))
    lab_path = os.path.join(run, "labels.json")
    lab = _load_json(lab_path) if os.path.exists(lab_path) else None
    x = exp.x()
    topic = cl["topic"].astype(np.int64)
    k1 = len(cl["centroids"])
    sizes = np.bincount(topic, minlength=k1)
    rsizes = np.bincount(cl["region_of_topic"].astype(np.int64), weights=sizes,
                         minlength=len(cl["region_centroids"]))
    inertia = float(np.mean(1.0 - np.einsum("ij,ij->i", x, cl["centroids"][topic])))
    uniq = len(np.unique(exp.keys.view("V16").ravel()))
    m = exp.manifest
    t0 = time.perf_counter()
    knn = knn_preservation(x, lay["xy_map"], n_eval, 15, seed)
    fn = exp.doc_filenames()
    import uuid
    doc_ids = {d.tobytes() for d in exp.docs}
    acc = {d: F.accession(fn.get(str(uuid.UUID(bytes=d)))) for d in doc_ids}
    rep = {
        "run": os.path.abspath(run), "backend": cj["backend"], "finished": _now(),
        "counts": {
            "exported_rows": exp.n, "collection_count_before": m.get("count_before"),
            "collection_count_after": m.get("count_after"), "duplicate_keys": exp.n - uniq,
            "pages_on_map": uniq,
            "pages_not_on_map": (m.get("count_after") or exp.n) - uniq,
            "bad_doc_id": m.get("bad_doc_id"), "documents": len(doc_ids),
            "documents_without_accession": sum(1 for a in acc.values() if not a)},
        "topics": {"k1": k1, "size": _spread(sizes), "empty": int((sizes == 0).sum()),
                   "under_k": {str(k): int((sizes < k).sum()) for k in (5, 10, 20)},
                   "under_k_note": "plan §3.5 k = 5 (distinct sessions, public heat); "
                                   "here: topics with fewer than k pages",
                   "mean_cos_dist_to_centroid": inertia,
                   "dissolved_under_floor": cj["topics"].get("dissolved", 0),
                   "size_floor": cj["topics"].get("size_floor")},
        "regions": {"k2": int(len(rsizes)), "size_pages": _spread(rsizes.astype(np.int64)),
                    "topics_per_region": _spread(np.bincount(cl["region_of_topic"].astype(np.int64),
                                                             minlength=len(rsizes)))},
        "layout": {"knn15_preservation": knn, "eval_points": min(n_eval, exp.n), "eval_seed": seed,
                   "n_neighbors": lj["n_neighbors"], "min_dist": lj["min_dist"],
                   "impl": lj["info"]["impl"], "seeded": lj["info"].get("seeded"),
                   "repeatable_note": None if lj["info"].get("seeded") else
                   "umap-learn with a fixed random_state runs on 1 thread (too slow at this N); "
                   "this layout is unseeded and not bit-repeatable; the saved layout keeps the "
                   "generation immutable"},
        "times_s": {"cluster": cj["seconds"], "layout": lj["info"]["seconds"],
                    "labels": lab["stats"]["seconds"] if lab else None,
                    "knn_eval": time.perf_counter() - t0},
        "peak": {"cluster_rss_gb": cj["peak_rss_gb"], "layout_rss_gb": lj["peak_rss_gb"],
                 "labels_rss_gb": lab["stats"]["peak_rss_gb"] if lab else None,
                 "cluster_gpu_bytes": cj["topics"].get("gpu_peak_used_bytes"),
                 "layout_gpu_bytes": lj["info"].get("gpu_peak_used_bytes")},
        "labels": None if lab is None else {k: v for k, v in lab["stats"].items()
                                            if k not in ("seconds", "peak_rss_gb")},
        "versions": {"cluster": cj["versions"], "layout": lj["versions"]},
        "gate": {}}
    c = rep["counts"]
    rep["gate"] = {"pages_not_on_map_is_0": c["pages_not_on_map"] == 0,
                   "duplicate_keys_is_0": c["duplicate_keys"] == 0,
                   "count_stable": c["collection_count_before"] == c["collection_count_after"] == exp.n,
                   "no_empty_topics": rep["topics"]["empty"] == 0}
    _dump(out, rep)
    with open(os.path.join(run, "build_report.md"), "w") as f:
        f.write(report_md(rep))
    print(json.dumps(rep["gate"]), f"knn15={knn:.3f}")
    return rep


def report_md(r):
    t, c, ly = r["topics"], r["counts"], r["layout"]
    rows = [
        ("Backend", r["backend"]),
        ("Pages exported / exact count before / after", f"{c['exported_rows']} / {c['collection_count_before']} / {c['collection_count_after']}"),
        ("Pages not on map", c["pages_not_on_map"]),
        ("Duplicate keys", c["duplicate_keys"]),
        ("Documents / without accession", f"{c['documents']} / {c['documents_without_accession']}"),
        ("Topics (k1) / empty", f"{t['k1']} / {t['empty']}"),
        ("Topic size min / p5 / median / p95 / max", " / ".join(str(round(t['size'][k])) for k in ("min", "p5", "median", "p95", "max"))),
        ("Topics under 5 / 10 / 20 pages", " / ".join(str(t['under_k'][k]) for k in ("5", "10", "20"))),
        ("Topics dissolved under the size floor", f"{t['dissolved_under_floor']} (floor {t['size_floor']})"),
        ("Mean cosine distance to centroid", f"{t['mean_cos_dist_to_centroid']:.4f}"),
        ("Regions (k2); pages per region min / median / max", f"{r['regions']['k2']}; {r['regions']['size_pages']['min']} / {round(r['regions']['size_pages']['median'])} / {r['regions']['size_pages']['max']}"),
        ("kNN-15 preservation", f"{ly['knn15_preservation']:.4f} ({ly['eval_points']} points, seed {ly['eval_seed']})"),
        ("Layout", f"{ly['impl']}, n_neighbors {ly['n_neighbors']}, min_dist {ly['min_dist']}, seeded {ly['seeded']}"),
        ("Times (s): cluster / layout / labels", " / ".join(f"{v:.1f}" if v is not None else "-" for v in (r['times_s']['cluster'], r['times_s']['layout'], r['times_s']['labels']))),
    ]
    s = "# Build report\n\n| Item | Value |\n|---|---|\n" + "".join(f"| {a} | {b} |\n" for a, b in rows)
    s += "\nGate: " + ", ".join(f"{k} = {v}" for k, v in r["gate"].items()) + "\n"
    if ly.get("repeatable_note"):
        s += f"\nNote: {ly['repeatable_note']}.\n"
    return s


def compare(run_a, run_b, out):
    """Quality comparison of two runs on the same export (decision B: quality, not identity)."""
    from sklearn.metrics import adjusted_rand_score
    ra, rb = (_load_json(os.path.join(r, "build_report.json")) for r in (run_a, run_b))
    ta, tb = (np.load(os.path.join(r, "cluster.npz"))["topic"] for r in (run_a, run_b))
    ari = float(adjusted_rand_score(ta, tb))
    keys = [("topics.k1", lambda r: r["topics"]["k1"]),
            ("topic size min", lambda r: r["topics"]["size"]["min"]),
            ("topic size median", lambda r: r["topics"]["size"]["median"]),
            ("topic size max", lambda r: r["topics"]["size"]["max"]),
            ("topics under 20 pages", lambda r: r["topics"]["under_k"]["20"]),
            ("mean cos. dist. to centroid", lambda r: round(r["topics"]["mean_cos_dist_to_centroid"], 4)),
            ("kNN-15 preservation", lambda r: round(r["layout"]["knn15_preservation"], 4)),
            ("cluster time (s)", lambda r: round(r["times_s"]["cluster"], 1)),
            ("layout time (s)", lambda r: round(r["times_s"]["layout"], 1))]
    res = {"a": run_a, "b": run_b, "ari_topics": ari,
           "rows": {k: [f(ra), f(rb)] for k, f in keys}}
    _dump(out + ".json", res)
    s = f"# Compare\n\n| Metric | {ra['backend']} | {rb['backend']} |\n|---|---|---|\n"
    s += "".join(f"| {k} | {a} | {b} |\n" for k, (a, b) in res["rows"].items())
    s += f"\nARI of the topic labels (information only, not a gate): {ari:.4f}\n"
    with open(out + ".md", "w") as f:
        f.write(s)
    print(s)


# ---------------------------------------------------------------- assemble the generation

PUBLISH_SET = ["meta.json", "tiles/", "pages/", "docs.bin"]
SERVER_SIDE = ["lookup.bin"]


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def assemble(exp, run, gen_out, generation, cap=8192):
    """Write the immutable generation folder. Builds in <gen_out>.tmp, then one rename.
    Refuses an existing gen_out."""
    if os.path.exists(gen_out):
        raise FileExistsError(f"{gen_out} exists; a generation is immutable")
    tmp = gen_out + ".tmp"
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp)
    t0 = time.perf_counter()
    cl = np.load(os.path.join(run, "cluster.npz"))
    xy = np.load(os.path.join(run, "layout.npz"))["xy_map"]
    rep = _load_json(os.path.join(run, "build_report.json"))
    lab = _load_json(os.path.join(run, "labels.json"))
    cj, lj = _load_json(os.path.join(run, "cluster.json")), _load_json(os.path.join(run, "layout.json"))
    topic = cl["topic"].astype(np.uint16)
    rot = cl["region_of_topic"].astype(np.int64)
    x, y, keys = xy[:, 0], xy[:, 1], exp.keys

    # lookup.bin (M5, server side)
    with open(os.path.join(tmp, "lookup.bin"), "wb") as f:
        f.write(F.encode_lookup(generation, keys, x, y, topic))

    # page index (Hilbert order) + page table (M6)
    pidx = F.page_index(x, y, keys)
    os.makedirs(os.path.join(tmp, "pages"))
    n_shards = 0
    for s, buf in F.encode_page_shards(keys, exp.docs, exp.pagenos, pidx):
        with open(os.path.join(tmp, "pages", f"{s}.bin"), "wb") as f:
            f.write(buf)
        n_shards += 1

    # doc table
    import uuid
    fn = exp.doc_filenames()
    dkeys = np.unique(exp.docs.view("V16").ravel()).view(np.uint8).reshape(-1, 16)
    accs = [F.accession(fn.get(str(uuid.UUID(bytes=d.tobytes())))) for d in dkeys]
    with open(os.path.join(tmp, "docs.bin"), "wb") as f:
        f.write(F.encode_docs(dkeys, accs))

    # tiles (M4)
    prio = F.priority(keys)
    levels, nbytes = {}, 0
    for z, tx, ty, buf, count, total in F.build_tiles(x, y, topic, pidx, prio, cap):
        d = os.path.join(tmp, "tiles", str(z), str(tx))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{ty}.bin"), "wb") as f:
            f.write(buf)
        nbytes += len(buf)
        levels.setdefault(str(z), []).append([tx, ty, count, total])
    zmax = max(int(z) for z in levels)
    _dump(os.path.join(tmp, "tiles", "index.json"),
          {"format": "cmtile-index", "version": 1, "generation": generation, "zmax": zmax,
           "cap": cap, "fields": ["tx", "ty", "count", "total"], "levels": levels})

    # meta.json
    k1 = len(cl["centroids"])
    sizes = np.bincount(topic.astype(np.int64), minlength=k1)
    topics = []
    for t in range(k1):
        mem = topic == t
        topics.append({"id": t, "region": int(rot[t]), "size": int(sizes[t]),
                       "terms": lab["topics"][t],
                       "center": [round(float(np.median(x[mem])), 6), round(float(np.median(y[mem])), 6)]
                       if sizes[t] else None})
    regions = [{"id": r, "size": int(sizes[rot == r].sum()), "terms": lab["regions"][r],
                "topics": np.flatnonzero(rot == r).tolist()} for r in range(len(cl["region_centroids"]))]
    lk = os.path.join(tmp, "lookup.bin")
    m = exp.manifest
    meta = {
        "format": "cmtile", "version": 1, "generation": generation, "built_at": _now(),
        "map_space": "[0,1]^2, x to the right, y down; uniform scale, aspect kept, 1 % margin",
        "source": {"collection": m["collection"], "rows": exp.n,
                   "count_before": m.get("count_before"), "count_after": m.get("count_after"),
                   "export_started": m.get("started"), "export_finished": m.get("finished"),
                   "summary": m.get("summary", "mean of 32 pooled_rows, L2-normalized (M1)")},
        "build": {"backend": cj["backend"], "versions": {"cluster": cj["versions"], "layout": lj["versions"]},
                  "seed": cj["seed"], "k1": k1, "k2": len(regions), "kmeans_iters": cj["iters"],
                  "topics_impl": cj["topics"]["impl"], "size_floor": cj["topics"].get("size_floor"),
                  "umap": {"impl": lj["info"]["impl"], "n_neighbors": lj["n_neighbors"],
                           "min_dist": lj["min_dist"], "metric": "cosine", "seeded": lj["info"].get("seeded"),
                           "warm_start": lj.get("warm_start")}},
        "n_points": exp.n,
        "tiles": {"path": "tiles/{z}/{x}/{y}.bin", "index": "tiles/index.json", "zmax": zmax,
                  "cap": cap, "header_bytes": F.TILE_HEADER, "record_bytes": 12, "files": sum(len(v) for v in levels.values()),
                  "bytes": nbytes,
                  "priority": "u64 big-endian of SHA-256(point UUID bytes)[0:8]; larger first"},
        "pages": {"path": "pages/{shard}.bin", "per_shard": F.PAGES_PER_SHARD, "shards": n_shards,
                  "header_bytes": 16, "entry_bytes": 36, "order": "Hilbert order 16 of (u16 x, u16 y), ties by key"},
        "docs": {"path": "docs.bin", "entries": int(len(dkeys)), "without_accession": sum(1 for a in accs if not a)},
        "topics": topics, "regions": regions,
        "lookup": {"file": "lookup.bin", "sha256": _sha256(lk), "entries": exp.n, "bytes": os.path.getsize(lk)},
        "publish_set": PUBLISH_SET, "server_side": SERVER_SIDE,
        "report": {"file": "build_report.json", "gate": rep["gate"],
                   "knn15_preservation": rep["layout"]["knn15_preservation"],
                   "topic_size": rep["topics"]["size"]},
    }
    _dump(os.path.join(tmp, "meta.json"), meta)
    for f in ("build_report.json", "build_report.md"):
        shutil.copy(os.path.join(run, f), os.path.join(tmp, f))
    os.rename(tmp, gen_out)
    print(f"assemble: {gen_out}: zmax {zmax}, {meta['tiles']['files']} tiles, {nbytes / 1e6:.1f} MB, "
          f"{n_shards} page shards, {time.perf_counter() - t0:.1f} s")
