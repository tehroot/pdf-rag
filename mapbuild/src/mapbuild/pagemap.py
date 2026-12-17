"""Page-type add-on of a generation (plan docs/plans/page-type-v1.md §5.1, §6; run doc
docs/runs/page-type/README.md): pagetypes/ (CMPT), pagescores/ (CMPS), names.json, and their
entries in the mutable relations.json. The generation's own files do not change.

Inputs per export row (Qdrant scroll order): the field (u16) and the 12 score bytes, from
pagetype.combine() with the classifier. They are written in page-index order.
"""
import json
import os
import uuid

import numpy as np

from . import formats as F
from . import pagetype as PT
from .m7 import Gen, _dir_hash, _dump, _sha

# Okabe-Ito (colour-blind safe), one per primary type.
TYPE_COLORS = ["#000000", "#999999", "#E69F00", "#56B4E9", "#009E73", "#F0E442", "#0072B2", "#D55E00"]
FIGURE_KINDS = [(PT.PLOTS, "plots"), (PT.CIRCUITS, "circuits / diagrams"), (PT.PHOTOS, "photos / figures")]
BOILERPLATE = ("forms / front matter", "blank")   # type-only names (PT2b rule)


# ---------------------------------------------------------------- labels

def doc_subject_labels(exp, run, chunks_dir, field_rows, n_terms=10, min_df=5, max_features=300_000,
                       out_name="labels_docsubject.json"):
    """Per topic: c-TF-IDF over the subject-text pages of the documents of its pages,
    weighted by the topic's pages per document (run doc, PT2b). field_rows: (n,) u16 per
    export row."""
    import scipy.sparse as sp
    from sklearn.feature_extraction.text import CountVectorizer
    from . import steps
    cl = np.load(os.path.join(run, "cluster.npz"))
    topic = cl["topic"].astype(np.int64)
    k1 = len(cl["centroids"])
    prim = (np.asarray(field_rows) & 0xF).astype(np.int64)
    didx, dcol = {}, np.empty(exp.n, np.int64)
    for i, d in enumerate(exp.docs):
        dcol[i] = didx.setdefault(d.tobytes(), len(didx))
    nd = len(didx)
    code = dcol * (1 << 24) + exp.pagenos.astype(np.int64)
    order = np.argsort(code)
    cs = code[order]
    chunk_doc = []

    def texts():
        with open(os.path.join(chunks_dir, "chunks.jsonl"), encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                t = r.get("t") or ""
                try:
                    di = didx.get(uuid.UUID(str(r.get("d"))).bytes)
                except ValueError:
                    di = None
                p = r.get("p")
                if di is None or p is None or not t.strip():
                    continue
                c = di * (1 << 24) + int(p)
                j = np.searchsorted(cs, c)
                if j >= len(cs) or cs[j] != c or prim[order[j]] != PT.P_SUBJECT:
                    continue
                chunk_doc.append(di)
                yield t

    cv = CountVectorizer(token_pattern=steps.TOKEN, lowercase=True, stop_words="english",
                         min_df=min_df, max_df=0.5, max_features=max_features, dtype=np.int32)
    X = cv.fit_transform(texts())
    vocab = cv.get_feature_names_out()
    keep = np.array([not PT.is_page_type_term(w) for w in vocab])
    X, vocab = X[:, np.flatnonzero(keep)], vocab[keep]
    cd = np.asarray(chunk_doc)
    D = (sp.csr_matrix((np.ones(len(cd)), (cd, np.arange(len(cd)))), shape=(nd, len(cd))) @ X).tocsr()
    D = sp.diags(1.0 / np.maximum(np.asarray(D.sum(axis=1)).ravel(), 1.0)) @ D
    W = sp.csr_matrix((np.ones(exp.n), (topic, dcol)), shape=(k1, nd))
    T = (W @ D).tocsr()
    top = steps.ctfidf_top(T, n_terms, vocab)
    rot = cl["region_of_topic"].astype(np.int64)
    k2 = len(cl["region_centroids"])
    R = (sp.csr_matrix((np.ones(k1), (rot, np.arange(k1))), shape=(k2, k1)) @ T).tocsr()
    rtop = steps.ctfidf_top(R, n_terms, vocab)
    out = {"topics": [[t for t, _ in r] for r in top], "regions": [[t for t, _ in r] for r in rtop],
           "chunks_used": int(len(cd)),
           "vocab": int(len(vocab)), "rule": "subject-text chunks of the topic's documents, "
           "weighted by the topic's pages per document; page-type terms removed; c-TF-IDF"}
    _dump(os.path.join(run, out_name), out)
    return out


# ---------------------------------------------------------------- names

def _mix(prim):
    c = np.bincount(prim, minlength=len(PT.PRIMARY_NAMES)).astype(np.float64)
    return c / max(len(prim), 1)


def type_part(prim, scores):
    """Type words of a name (run doc PT2b): one non-subject type >= 50 % of the pages, or two
    types >= 25 % each with a sum >= 50 %. "figure" becomes its dominant fine kind."""
    col = {k: j for j, k in enumerate(PT.SCORE_ORDER)}
    c = _mix(prim)

    def word(k):
        if k != PT.P_FIGURE:
            return PT.PRIMARY_NAMES[k]
        m = prim == PT.P_FIGURE
        sums = [scores[m, col[f]].astype(np.float64).sum() for f, _ in FIGURE_KINDS]
        return FIGURE_KINDS[int(np.argmax(sums))][1]

    cand = [int(k) for k in np.argsort(-c, kind="stable") if k not in (PT.P_SUBJECT, PT.P_UNKNOWN)]
    if cand and c[cand[0]] >= 0.5:
        return word(cand[0]), c
    if len(cand) >= 2 and c[cand[0]] >= 0.25 and c[cand[1]] >= 0.25 and c[cand[0]] + c[cand[1]] >= 0.5:
        return word(cand[0]) + " / " + word(cand[1]), c
    return None, c


def _join(terms, k):
    return ", ".join(terms[:k]) if len(terms) >= 2 else ""


def make_names(gen, field, scores, subject, docsubject):
    """names.json body. gen: m7.Gen; field (n,) u16 and scores (n, 12) u8 by page index;
    subject: labels_subject.json ({"regions", "topics"}); docsubject: {"topics"}."""
    prim = (np.asarray(field) & 0xF).astype(np.int64)
    meta = gen.meta
    topic = gen.topic
    t_region = np.array([t["region"] for t in meta["topics"]], np.int64)
    region = t_region[topic]
    regions, topics = [], []
    for r in meta["regions"]:
        m = region == r["id"]
        tn, c = type_part(prim[m], scores[m])
        # page-type regions: the subject of their documents (their own text names the type)
        terms = (docsubject.get("regions") or subject["regions"])[r["id"]] if tn else subject["regions"][r["id"]]
        name = tn if tn in BOILERPLATE else (_join(terms, 3) or tn or "(no subject terms)")
        cs = [(t["center"], t["size"]) for t in meta["topics"] if t["region"] == r["id"] and t["center"]]
        w = np.array([s for _, s in cs], np.float64)
        center = (np.array([p for p, _ in cs]) * w[:, None]).sum(0) / w.sum() if cs else None
        regions.append({"id": r["id"], "name": name, "type": tn, "subject_terms": terms[:5],
                        "center": [round(float(v), 6) for v in center] if center is not None else None,
                        "pages": int(m.sum()),
                        "mix": {PT.PRIMARY_NAMES[k]: round(float(c[k]), 3) for k in range(len(c)) if c[k] >= 0.01}})
    for t in meta["topics"]:
        m = topic == t["id"]
        tn, _ = type_part(prim[m], scores[m])
        terms = docsubject["topics"][t["id"]] if tn else subject["topics"][t["id"]]
        name = tn if tn in BOILERPLATE else (_join(terms, 3) or tn or "(no subject terms)")
        topics.append({"id": t["id"], "region": t["region"], "name": name, "type": tn,
                       "subject_terms": terms[:5], "subject_source": "documents" if tn else "topic"})
    counts = np.bincount(prim, minlength=len(PT.PRIMARY_NAMES))
    return {
        "format": "cmnames", "version": 1, "generation": meta["generation"],
        "page_type_version": PT.PAGE_TYPE_VERSION,
        "types": [{"code": k, "name": n, "color": TYPE_COLORS[k], "pages": int(counts[k])}
                  for k, n in enumerate(PT.PRIMARY_NAMES)],
        "field_layout": {"primary_bits": "0-3", "type_flag_bit": "type + 3 (types 2-7, bits 5-10)",
                         "flags": [{"bit": b, "name": n} for b, n in sorted(PT.FLAG_NAMES.items())]},
        "score_order": [PT.TYPE_NAMES[k] if k != PT.NOISE else "bad text layer" for k in PT.SCORE_ORDER],
        "regions": regions, "topics": topics,
        "rules": "name = 3 subject terms (user, 2026-12-16: no type words in names; the type is a "
                 "colour cue from 'type'); page-type regions and topics take the subject terms of "
                 "their documents; forms / front matter and blank: the type name; "
                 "type = >= 50 % one type, or two types >= 25 % each (figure: its fine kind)",
    }


# ---------------------------------------------------------------- add-on files

def _write_shards(od, n, per, enc):
    if os.path.exists(od):
        raise FileExistsError(f"{od} exists")
    tmp = od + ".tmp"
    os.makedirs(tmp, exist_ok=True)
    total = 0
    for s in range(0, n, per):
        buf = enc(s, min(n, s + per))
        with open(os.path.join(tmp, f"{s // per}.bin"), "wb") as f:
            f.write(buf)
        total += len(buf)
    os.rename(tmp, od)
    return total


def addon(gen_dir, export_keys, out, field_rows, scores_rows, names):
    """Write pagetypes/, pagescores/ and names.json for an existing generation into `out`
    (a work folder; the publish is an operator step). export_keys (n, 16) u8: the key of each
    row of field_rows / scores_rows."""
    for d in ("pagetypes", "pagescores", "names.json"):
        if os.path.exists(os.path.join(out, d)):
            raise FileExistsError(f"{os.path.join(out, d)} exists")
    gen = Gen(gen_dir)
    if len(export_keys) != gen.n or len(field_rows) != gen.n or len(scores_rows) != gen.n:
        raise ValueError("rows must cover every page of the generation")
    pidx = gen.page_index_of_keys(np.asarray(export_keys, np.uint8))
    field = np.zeros(gen.n, np.uint16)
    scores = np.zeros((gen.n, F.N_SCORES), np.uint8)
    field[pidx] = field_rows
    scores[pidx] = scores_rows
    os.makedirs(out, exist_ok=True)
    bt = _write_shards(os.path.join(out, "pagetypes"), gen.n, F.PAGETYPES_PER_SHARD,
                       lambda a, b: F.encode_pagetypes_shard(a, field[a:b]))
    bs = _write_shards(os.path.join(out, "pagescores"), gen.n, F.PAGESCORES_PER_SHARD,
                       lambda a, b: F.encode_pagescores_shard(a, scores[a:b]))
    if names.get("generation") != gen.meta["generation"]:
        raise ValueError("names.json is for another generation")
    _dump(os.path.join(out, "names.json"), names)
    stats = {"pages": gen.n, "page_type_version": PT.PAGE_TYPE_VERSION,
             "pagetypes_bytes": bt, "pagescores_bytes": bs,
             "types": {PT.PRIMARY_NAMES[k]: int(v) for k, v in
                       enumerate(np.bincount(field & 0xF, minlength=len(PT.PRIMARY_NAMES)))}}
    _dump(os.path.join(out, "pagetype.stats.json"), stats)
    return field, scores, stats


def relations_add(relations_in, out):
    """relations.json with the page-type kinds added: reads the current manifest (the
    published one) and writes out/relations.json. The other entries do not change."""
    man = json.load(open(relations_in))
    names = json.load(open(os.path.join(out, "names.json")))
    if names["generation"] != man["generation"]:
        raise ValueError("names.json and relations.json are for different generations")
    tv = names["page_type_version"]
    pt = _dir_hash(os.path.join(out, "pagetypes"))
    ps = _dir_hash(os.path.join(out, "pagescores"))
    man["files"]["pagetypes"] = {"format": "CMPT", "version": 1, "type_version": tv,
                                 "path": "pagetypes/{shard}.bin", "shards": pt["files"],
                                 "pages_per_shard": F.PAGETYPES_PER_SHARD, "bytes": pt["bytes"],
                                 "sha256": pt["sha256_of_file_hashes"]}
    man["files"]["pagescores"] = {"format": "CMPS", "version": 1, "type_version": tv,
                                  "path": "pagescores/{shard}.bin", "shards": ps["files"],
                                  "pages_per_shard": F.PAGESCORES_PER_SHARD, "bytes": ps["bytes"],
                                  "sha256": ps["sha256_of_file_hashes"]}
    p = os.path.join(out, "names.json")
    man["files"]["names"] = {"format": "cmnames", "version": 1, "type_version": tv, "path": "names.json",
                             "bytes": os.path.getsize(p), "sha256": _sha(p)}
    _dump(os.path.join(out, "relations.json"), man)
    return man
