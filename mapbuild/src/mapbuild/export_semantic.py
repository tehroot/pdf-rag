#!/usr/bin/env python3
"""g4 semantic export: aggregate EmbeddingGemma 2 chunk vectors to page level + cross-modal
ColPali -> EmbeddingGemma 2 projection for scan-only (tq=0) pages + nuisance page exclusion.

Two stages so C240 (Qdrant host) and big-dumb (A100 GPU) each do what they're best at:

  1. scroll-eg2  (on C240, read-only against Qdrant dtic_archive):
       Reads an existing page export (keys.u128, doc.u128, pageno.u32) and scrolls
       `dtic_archive` dense vectors (default Matryoshka 512d prefix), accumulating the
       span-weighted mean vector per page in RAM and writing:
         eg2_pages.f32    (N, dim) float32 L2-normalized (zeros where weight == 0)
         eg2_weights.f32  (N,) float32 chunk weight sum per page
         eg2_manifest.json

  2. build-g4-export  (on big-dumb A100 or CPU):
       - Computes the nuisance exclusion mask:
           exclude: blank (prim==7), intentionally-left-blank, FORMS-dominant admin forms
           keep:    subject, figure, tables, code, references, FRONT (TOC/ack/preface/title)
       - Trains a cross-modal projector (ColPali 320d -> EG2 dim) on paired kept pages
         with a document-level held-out validation split (zero doc leakage) and writes
         projector_eval.json (cosine similarity + top-10 retrieval agreement).
       - Produces a standard mapbuild export dir (`summaries.f32`, `keys.u128`, `doc.u128`,
         `pageno.u32`, `docs.jsonl`, `manifest.json`, `kept_g3_rows.i32`) where:
           * text-bearing pages use their true EmbeddingGemma 2 page vector
           * textless pages in text-bearing docs blend neighbor EG2 + projected ColPali
           * scan-only docs use projected ColPali in the same unit-sphere semantic space
"""
import argparse
import json
import os
import re
import sys
import time
import uuid

import numpy as np

from . import pagetype as PT

ILB_RE = re.compile(
    r"(?:this\s+page\s+(?:is\s+|has\s+been\s+)?intentionally\s+(?:left\s+)?blank"
    r"|intentionally\s+(?:left\s+)?blank"
    r"|page\s+intentionally\s+blank)",
    re.I,
)


def _l2n(x, eps=1e-12):
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    return x / np.maximum(norms, eps)


def build_page_index(docs_u8, pagenos_u32):
    """Build compact sorted (doc_idx << 24) | page_number lookup arrays."""
    n = len(pagenos_u32)
    doc_idx = {}
    dcol = np.empty(n, dtype=np.int64)
    for i in range(n):
        b = docs_u8[i].tobytes()
        di = doc_idx.get(b)
        if di is None:
            di = len(doc_idx)
            doc_idx[b] = di
        dcol[i] = di
    codes = (dcol << 24) | pagenos_u32.astype(np.int64)
    order = np.argsort(codes)
    return doc_idx, codes[order], order


def scroll_eg2(pages_export_dir, out_dir, qdrant_url="http://127.0.0.1:6333",
               collection="dtic_archive", dim=512, batch=2048, sleep=0.0,
               api_key=None, limit=0):
    """Scroll Qdrant chunk dense vectors and accumulate per-page L2-normalized means."""
    import urllib3

    os.makedirs(out_dir, exist_ok=True)
    manifest_in = json.load(open(os.path.join(pages_export_dir, "manifest.json")))
    n = int(manifest_in["rows"])
    docs = np.fromfile(os.path.join(pages_export_dir, "doc.u128"), np.uint8).reshape(n, 16)
    pagenos = np.fromfile(os.path.join(pages_export_dir, "pageno.u32"), "<u4")
    assert len(pagenos) == n

    t_idx = time.perf_counter()
    doc_idx, codes_s, order = build_page_index(docs, pagenos)
    print(f"indexed {n:,} pages across {len(doc_idx):,} docs in {time.perf_counter() - t_idx:.1f} s",
          flush=True)

    acc = np.zeros((n, dim), dtype=np.float32)
    wt = np.zeros(n, dtype=np.float32)

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["api-key"] = api_key
    http = urllib3.PoolManager(maxsize=4)
    base = f"{qdrant_url.rstrip('/')}/collections/{collection}/points"

    def post(path, body, retries=8):
        raw = json.dumps(body).encode()
        for attempt in range(retries):
            try:
                r = http.request("POST", base + path, body=raw, headers=headers, timeout=300.0)
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}: {r.data[:300]}")
                return json.loads(r.data)["result"]
            except Exception as e:
                wait = min(5 * (2 ** attempt), 120)
                print(f"scroll retry {attempt + 1}/{retries} after error: {e} (sleep {wait}s)",
                      flush=True)
                time.sleep(wait)
        raise SystemExit(f"giving up after {retries} retries on {base + path}")

    count_before = post("/count", {"exact": True})["count"]
    print(f"scrolling {collection}: {count_before:,} chunks -> dim={dim} (batch={batch})", flush=True)

    t0 = time.perf_counter()
    offset = None
    chunks_seen = 0
    chunks_matched = 0
    chunks_skipped_doc = 0
    chunks_no_vec = 0
    next_log = 200_000

    while True:
        lim = batch if not limit else min(batch, limit - chunks_seen)
        if lim <= 0:
            break
        body = {
            "limit": lim,
            "with_payload": ["doc_id", "page_start", "page_end"],
            "with_vector": [""],
        }
        if offset is not None:
            body["offset"] = offset
        res = post("/scroll", body)
        pts = res["points"]
        if pts:
            row_ids = []
            weights = []
            vecs = []
            for p in pts:
                pl = p.get("payload") or {}
                d_str = pl.get("doc_id")
                if not d_str:
                    chunks_skipped_doc += 1
                    continue
                try:
                    di = doc_idx.get(uuid.UUID(str(d_str)).bytes)
                except ValueError:
                    di = None
                if di is None:
                    chunks_skipped_doc += 1
                    continue
                ps = pl.get("page_start")
                pe = pl.get("page_end")
                if ps is None:
                    continue
                ps_i = int(ps)
                pe_i = int(pe) if pe is not None and int(pe) >= ps_i else ps_i
                vec = p.get("vector")
                if isinstance(vec, dict):
                    vec = vec.get("")
                if not vec or len(vec) < dim:
                    chunks_no_vec += 1
                    continue
                span = pe_i - ps_i + 1
                w = 1.0 / span
                matched_any = False
                base_code = di << 24
                for pg in range(ps_i, min(pe_i + 1, ps_i + 32)):
                    c = base_code | pg
                    j = int(np.searchsorted(codes_s, c))
                    if j < n and codes_s[j] == c:
                        row_ids.append(int(order[j]))
                        weights.append(w)
                        vecs.append(vec[:dim])
                        matched_any = True
                if matched_any:
                    chunks_matched += 1

            if row_ids:
                V = np.asarray(vecs, dtype=np.float32)
                V = _l2n(V)
                W = np.asarray(weights, dtype=np.float32)
                idx = np.asarray(row_ids, dtype=np.int64)
                np.add.at(acc, idx, V * W[:, None])
                np.add.at(wt, idx, W)

            chunks_seen += len(pts)
            if chunks_seen >= next_log:
                dt = max(time.perf_counter() - t0, 1e-9)
                rate = chunks_seen / dt
                rem = max(count_before - chunks_seen, 0) / max(rate, 1.0)
                covered = int((wt > 0).sum())
                print(
                    f"  {chunks_seen:,}/{count_before:,} ({100.0 * chunks_seen / max(count_before, 1):.1f}%) "
                    f"| {rate:,.0f} chunks/s | ETA {rem / 60:.1f} min | pages covered {covered:,}",
                    flush=True,
                )
                next_log += 200_000

        offset = res.get("next_page_offset")
        if offset is None:
            break
        if sleep > 0:
            time.sleep(sleep)

    # Normalize accumulated page vectors where wt > 0
    has = wt > 0
    norms = np.linalg.norm(acc[has], axis=1, keepdims=True)
    acc[has] /= np.maximum(norms, 1e-12)

    pages_path = os.path.join(out_dir, "eg2_pages.f32")
    wt_path = os.path.join(out_dir, "eg2_weights.f32")
    acc.astype("<f4", copy=False).tofile(pages_path)
    wt.astype("<f4", copy=False).tofile(wt_path)

    count_after = post("/count", {"exact": True})["count"]
    dt = time.perf_counter() - t0
    man = {
        "source_pages_export": os.path.abspath(pages_export_dir),
        "collection": collection,
        "rows": n,
        "dim": dim,
        "chunks_seen": chunks_seen,
        "chunks_matched": chunks_matched,
        "chunks_skipped_doc": chunks_skipped_doc,
        "chunks_no_vec": chunks_no_vec,
        "pages_with_eg2": int(has.sum()),
        "pages_without_eg2": int((~has).sum()),
        "coverage_pct": round(100.0 * float(has.mean()), 2),
        "count_before": count_before,
        "count_after": count_after,
        "seconds": round(dt, 1),
        "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    with open(os.path.join(out_dir, "eg2_manifest.json"), "w") as f:
        json.dump(man, f, indent=2)
    print("DONE:", json.dumps(man, indent=2), flush=True)
    return man


def compute_nuisance_mask(field_u16, scores_u8, ilb_mask=None, exclude_forms=True):
    """Return boolean mask of pages to EXCLUDE from the g4 semantic corpus map.

    Excludes:
      - blank pages (primary == P_BLANK)
      - intentionally-left-blank pages (ilb_mask == True)
      - FORMS-dominant administrative pages (primary == P_FRONT_FORMS and s_forms > s_front)

    Preserves:
      - subject text, figures, tables, code, references, unknown
      - FRONT-dominant pages (table of contents, acknowledgments, preface, title pages)
    """
    prim = (np.asarray(field_u16) & 0xF).astype(np.int64)
    excl = prim == PT.P_BLANK
    if ilb_mask is not None:
        excl = excl | np.asarray(ilb_mask, dtype=bool)
    if exclude_forms:
        # SCORE_ORDER[0] == FORMS, SCORE_ORDER[1] == FRONT
        s_forms = scores_u8[:, 0]
        s_front = scores_u8[:, 1]
        excl = excl | ((prim == PT.P_FRONT_FORMS) & (s_forms > s_front))
    return excl


def fit_ridge_projector(x_colpali, y_eg2, lam=1e-2):
    """Closed-form Ridge regression W: (D_in, D_out) minimizing ||X W - Y||_F^2 + lam ||W||_F^2."""
    d_in = x_colpali.shape[1]
    # Accumulate normal equations in float64 chunks to avoid huge temporary allocations.
    xtx = np.zeros((d_in, d_in), dtype=np.float64)
    xty = np.zeros((d_in, y_eg2.shape[1]), dtype=np.float64)
    bs = 131072
    for s in range(0, len(x_colpali), bs):
        xb = x_colpali[s:s + bs].astype(np.float64, copy=False)
        yb = y_eg2[s:s + bs].astype(np.float64, copy=False)
        xtx += xb.T @ xb
        xty += xb.T @ yb
    xtx.flat[:: d_in + 1] += lam * len(x_colpali)
    w = np.linalg.solve(xtx, xty).astype(np.float32)
    return w


def fit_mlp_projector(x_train, y_train, x_val, y_val, epochs=6, batch_size=8192, lr=1e-3,
                      hidden=1024, seed=1234):
    """Train a 2-layer residual MLP (ColPali -> EG2) with cosine loss on PyTorch GPU if available."""
    import torch
    import torch.nn as nn
    import torch.nn.functional as F

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    torch.manual_seed(seed)
    d_in, d_out = x_train.shape[1], y_train.shape[1]

    class ResidualProjector(nn.Module):
        def __init__(self):
            super().__init__()
            self.lin = nn.Linear(d_in, d_out, bias=False)
            self.net = nn.Sequential(
                nn.Linear(d_in, hidden),
                nn.LayerNorm(hidden),
                nn.GELU(),
                nn.Linear(hidden, hidden),
                nn.LayerNorm(hidden),
                nn.GELU(),
                nn.Linear(hidden, d_out),
            )

        def forward(self, x):
            return F.normalize(self.lin(x) + self.net(x), dim=-1)

    model = ResidualProjector().to(device)
    # Initialize linear skip with closed-form Ridge so epoch 0 starts strong
    w_ridge = fit_ridge_projector(x_train, y_train)
    with torch.no_grad():
        model.lin.weight.copy_(torch.from_numpy(w_ridge.T).to(device))
        nn.init.zeros_(model.net[-1].weight)
        nn.init.zeros_(model.net[-1].bias)

    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs)
    n = len(x_train)
    rng = np.random.default_rng(seed)
    xv = torch.from_numpy(np.ascontiguousarray(x_val)).to(device)
    yv = torch.from_numpy(np.ascontiguousarray(y_val)).to(device)

    best_cos = -1.0
    best_state = None
    for ep in range(epochs):
        model.train()
        perm = rng.permutation(n)
        for s in range(0, n, batch_size):
            idx = perm[s:s + batch_size]
            xb = torch.from_numpy(x_train[idx]).to(device, non_blocking=True)
            yb = torch.from_numpy(y_train[idx]).to(device, non_blocking=True)
            pred = model(xb)
            loss = (1.0 - (pred * yb).sum(dim=-1)).mean()
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
        sched.step()
        model.eval()
        with torch.no_grad():
            cos_sum = 0.0
            for s in range(0, len(x_val), batch_size):
                p = model(xv[s:s + batch_size])
                cos_sum += float((p * yv[s:s + batch_size]).sum(dim=-1).sum().item())
            val_cos = cos_sum / len(x_val)
        print(f"  MLP epoch {ep + 1}/{epochs}: val_cos={val_cos:.4f}", flush=True)
        if val_cos > best_cos:
            best_cos = val_cos
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}

    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()

    def predict(x_arr):
        out = np.empty((len(x_arr), d_out), dtype=np.float32)
        with torch.no_grad():
            for s in range(0, len(x_arr), 16384):
                xb = torch.from_numpy(np.ascontiguousarray(x_arr[s:s + 16384])).to(device)
                out[s:s + 16384] = model(xb).cpu().numpy()
        return out

    return predict, best_cos, w_ridge


def evaluate_projector(pred_val, y_val, n_ret=5000, seed=1234):
    """Evaluate projected vectors vs true EG2 on held-out doc pages."""
    cos = np.einsum("ij,ij->i", pred_val, y_val)
    rng = np.random.default_rng(seed)
    m = min(n_ret, len(y_val))
    q = rng.choice(len(y_val), size=m, replace=False)
    # Retrieval test inside the held-out pool: does pred_val[q] retrieve y_val[q] in top-1 / top-10?
    # And how much do pred_val[q]'s top-10 neighbors in y_val overlap true y_val[q]'s top-10?
    r1 = r10 = r50 = 0
    for s in range(0, m, 256):
        qi = q[s:s + 256]
        sims = pred_val[qi] @ y_val.T
        self_sim = sims[np.arange(len(qi)), qi]
        ranks = (sims > self_sim[:, None]).sum(axis=1)
        r1 += int((ranks < 1).sum())
        r10 += int((ranks < 10).sum())
        r50 += int((ranks < 50).sum())
    return {
        "n_val": int(len(y_val)),
        "mean_cosine": round(float(cos.mean()), 4),
        "p10_cosine": round(float(np.percentile(cos, 10)), 4),
        "median_cosine": round(float(np.median(cos)), 4),
        "p90_cosine": round(float(np.percentile(cos, 90)), 4),
        "self_recall_at_1": round(r1 / m, 4),
        "self_recall_at_10": round(r10 / m, 4),
        "self_recall_at_50": round(r50 / m, 4),
        "pool_size": int(len(y_val)),
    }


def build_g4_export(pages_export_dir, eg2_dir, pt_dir, out_dir, ilb_mask_path=None,
                    val_docs_frac=0.02, use_mlp=True, seed=1234):
    """Build the unified g4 semantic export directory for mapbuild."""
    os.makedirs(out_dir, exist_ok=True)
    pman = json.load(open(os.path.join(pages_export_dir, "manifest.json")))
    eman = json.load(open(os.path.join(eg2_dir, "eg2_manifest.json")))
    n = int(pman["rows"])
    d_vis = int(pman.get("dim", 320))
    d_sem = int(eman["dim"])
    assert int(eman["rows"]) == n

    colpali = np.memmap(os.path.join(pages_export_dir, "summaries.f32"), "<f4", "r", shape=(n, d_vis))
    keys = np.fromfile(os.path.join(pages_export_dir, "keys.u128"), np.uint8).reshape(n, 16)
    docs = np.fromfile(os.path.join(pages_export_dir, "doc.u128"), np.uint8).reshape(n, 16)
    pagenos = np.fromfile(os.path.join(pages_export_dir, "pageno.u32"), "<u4")
    eg2 = np.memmap(os.path.join(eg2_dir, "eg2_pages.f32"), "<f4", "r", shape=(n, d_sem))
    wt = np.fromfile(os.path.join(eg2_dir, "eg2_weights.f32"), "<f4")

    field = np.load(os.path.join(pt_dir, "final_field.npy"))
    scores = np.load(os.path.join(pt_dir, "final_scores.npy"))
    ilb_mask = np.load(ilb_mask_path) if (ilb_mask_path and os.path.exists(ilb_mask_path)) else None

    excl = compute_nuisance_mask(field, scores, ilb_mask=ilb_mask, exclude_forms=True)
    keep_rows = np.flatnonzero(~excl).astype(np.int32)
    nk = len(keep_rows)
    print(f"g4 filter: total={n:,} excluded={int(excl.sum()):,} ({100.0 * excl.mean():.2f}%) "
          f"kept={nk:,}", flush=True)

    # Document-level train/val split on kept paired pages
    kept_wt = wt[keep_rows]
    has_eg2 = kept_wt > 0
    paired_idx = keep_rows[has_eg2]
    unpaired_idx = keep_rows[~has_eg2]
    print(f"  kept paired (true EG2): {len(paired_idx):,} ({100.0 * has_eg2.mean():.2f}%) | "
          f"textless (projected): {len(unpaired_idx):,}", flush=True)

    doc_view = docs.view("V16").ravel()
    paired_docs = doc_view[paired_idx]
    uniq_docs = np.unique(paired_docs)
    rng = np.random.default_rng(seed)
    n_val_docs = max(1, int(round(len(uniq_docs) * val_docs_frac)))
    val_doc_set = set(rng.choice(uniq_docs, size=n_val_docs, replace=False).tolist())
    is_val = np.array([d in val_doc_set for d in paired_docs.tolist()], dtype=bool)
    tr_rows = paired_idx[~is_val]
    va_rows = paired_idx[is_val]
    # Cap validation evaluation slice to 50,000 pages for crisp, fast metrics
    if len(va_rows) > 50_000:
        va_rows = rng.choice(va_rows, size=50_000, replace=False)
    print(f"  projector split: train={len(tr_rows):,} pages, val={len(va_rows):,} pages "
          f"({n_val_docs:,} held-out docs)", flush=True)

    x_tr = np.asarray(colpali[tr_rows], dtype=np.float32)
    y_tr = np.asarray(eg2[tr_rows], dtype=np.float32)
    x_va = np.asarray(colpali[va_rows], dtype=np.float32)
    y_va = np.asarray(eg2[va_rows], dtype=np.float32)

    t0 = time.perf_counter()
    eval_report = {}
    if use_mlp:
        predict_fn, mlp_cos, w_ridge = fit_mlp_projector(x_tr, y_tr, x_va, y_va, seed=seed)
        ridge_val = _l2n(x_va @ w_ridge)
        mlp_val = predict_fn(x_va)
        eval_report["ridge"] = evaluate_projector(ridge_val, y_va, seed=seed)
        eval_report["mlp"] = evaluate_projector(mlp_val, y_va, seed=seed)
        eval_report["chosen"] = "mlp" if eval_report["mlp"]["mean_cosine"] >= eval_report["ridge"]["mean_cosine"] else "ridge"
        if eval_report["chosen"] == "ridge":
            predict_fn = lambda arr: _l2n(np.asarray(arr, dtype=np.float32) @ w_ridge)
    else:
        w_ridge = fit_ridge_projector(x_tr, y_tr)
        ridge_val = _l2n(x_va @ w_ridge)
        eval_report["ridge"] = evaluate_projector(ridge_val, y_va, seed=seed)
        eval_report["chosen"] = "ridge"
        predict_fn = lambda arr: _l2n(np.asarray(arr, dtype=np.float32) @ w_ridge)
    eval_report["seconds"] = round(time.perf_counter() - t0, 1)
    print("projector eval:", json.dumps(eval_report, indent=2), flush=True)

    # Assemble unified (nk, d_sem) semantic vectors
    out_vecs = np.empty((nk, d_sem), dtype=np.float32)
    # 1) Text-bearing pages get true EG2 vectors
    out_vecs[has_eg2] = eg2[paired_idx]
    # 2) Textless pages get projected ColPali (blended 50/50 with doc mean EG2 if doc has text)
    if len(unpaired_idx) > 0:
        proj_unpaired = predict_fn(colpali[unpaired_idx])
        # Compute doc-level mean EG2 for documents that have at least one text page
        all_udocs, inv_kept = np.unique(doc_view[keep_rows], return_inverse=True)
        doc_eg2 = np.zeros((len(all_udocs), d_sem), dtype=np.float32)
        doc_cnt = np.zeros(len(all_udocs), dtype=np.int32)
        np.add.at(doc_eg2, inv_kept[has_eg2], out_vecs[has_eg2])
        np.add.at(doc_cnt, inv_kept[has_eg2], 1)
        has_doc = doc_cnt > 0
        doc_eg2[has_doc] = _l2n(doc_eg2[has_doc])

        unpaired_doc_inv = inv_kept[~has_eg2]
        in_text_doc = has_doc[unpaired_doc_inv]
        blended = proj_unpaired.copy()
        if np.any(in_text_doc):
            blended[in_text_doc] = _l2n(
                0.5 * proj_unpaired[in_text_doc] + 0.5 * doc_eg2[unpaired_doc_inv[in_text_doc]]
            )
        out_vecs[~has_eg2] = blended
        print(f"  textless breakdown: {int(in_text_doc.sum()):,} blended w/ doc EG2, "
              f"{int((~in_text_doc).sum()):,} pure scan-only projected", flush=True)

    # Write standard mapbuild export directory
    out_vecs.astype("<f4", copy=False).tofile(os.path.join(out_dir, "summaries.f32"))
    keys[keep_rows].tofile(os.path.join(out_dir, "keys.u128"))
    docs[keep_rows].tofile(os.path.join(out_dir, "doc.u128"))
    pagenos[keep_rows].astype("<u4", copy=False).tofile(os.path.join(out_dir, "pageno.u32"))
    keep_rows.tofile(os.path.join(out_dir, "kept_g3_rows.i32"))

    # Copy docs.jsonl filtered to kept doc_ids
    kept_doc_strs = {str(uuid.UUID(bytes=b)) for b in np.unique(doc_view[keep_rows]).tolist()}
    with open(os.path.join(pages_export_dir, "docs.jsonl")) as fin, \
         open(os.path.join(out_dir, "docs.jsonl"), "w") as fout:
        seen = set()
        for line in fin:
            r = json.loads(line)
            did = r.get("doc_id")
            if did in kept_doc_strs and did not in seen:
                seen.add(did)
                fout.write(line)

    manifest = {
        "collection": pman["collection"],
        "rows": int(nk),
        "dim": int(d_sem),
        "files": {
            "summaries.f32": {"bytes_per_row": int(d_sem) * 4},
            "keys.u128": {"bytes_per_row": 16},
            "doc.u128": {"bytes_per_row": 16},
            "pageno.u32": {"bytes_per_row": 4},
        },
        "summary": f"EmbeddingGemma 2 {d_sem}d page mean + {eval_report['chosen']} ColPali->EG2 projection for scan-only pages; blank/ILB/admin forms excluded",
        "key_order": "filtered Qdrant scroll order",
        "count_before": int(nk),
        "count_after": int(nk),
        "source_rows_before_filter": int(n),
        "excluded_nuisance_pages": int(excl.sum()),
        "kept_true_eg2_pages": int(has_eg2.sum()),
        "kept_projected_pages": int((~has_eg2).sum()),
        "bad_doc_id": 0,
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    with open(os.path.join(out_dir, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=2)
    with open(os.path.join(out_dir, "projector_eval.json"), "w") as f:
        json.dump(eval_report, f, indent=2)
    print(f"g4 export written to {out_dir}: {nk:,} rows x {d_sem}d", flush=True)
    return manifest, eval_report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mapbuild-semantic")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("scroll-eg2")
    p1.add_argument("--pages-export", required=True)
    p1.add_argument("--out", required=True)
    p1.add_argument("--qdrant", default="http://127.0.0.1:6333")
    p1.add_argument("--collection", default="dtic_archive")
    p1.add_argument("--dim", type=int, default=512)
    p1.add_argument("--batch", type=int, default=2048)
    p1.add_argument("--sleep", type=float, default=0.0)
    p1.add_argument("--api-key-env", default="QDRANT_API_KEY")
    p1.add_argument("--limit", type=int, default=0)

    p2 = sub.add_parser("build-g4-export")
    p2.add_argument("--pages-export", required=True)
    p2.add_argument("--eg2-dir", required=True)
    p2.add_argument("--pt-dir", required=True)
    p2.add_argument("--out", required=True)
    p2.add_argument("--ilb-mask", default=None)
    p2.add_argument("--val-docs-frac", type=float, default=0.02)
    p2.add_argument("--ridge-only", action="store_true")
    p2.add_argument("--seed", type=int, default=1234)

    a = ap.parse_args(argv)
    if a.cmd == "scroll-eg2":
        key = os.environ.get(a.api_key_env) if a.api_key_env else None
        scroll_eg2(a.pages_export, a.out, a.qdrant, a.collection, a.dim, a.batch, a.sleep, key, a.limit)
    else:
        build_g4_export(a.pages_export, a.eg2_dir, a.pt_dir, a.out, a.ilb_mask,
                        a.val_docs_frac, not a.ridge_only, a.seed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
