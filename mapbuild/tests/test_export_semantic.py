import json
import os
import uuid

import numpy as np

from mapbuild import export_semantic as ES
from mapbuild import pagetype as PT
from mapbuild import steps as S


def test_compute_nuisance_mask_excludes_blank_ilb_admin_keeps_refs_and_front():
    # 7 synthetic pages covering all key categories
    # 0: subject, 1: blank, 2: FRONT-dominant (TOC/ack), 3: FORMS-dominant (admin form),
    # 4: references, 5: FRONT-dominant but ILB, 6: figure
    prim = np.array([
        PT.P_SUBJECT,
        PT.P_BLANK,
        PT.P_FRONT_FORMS,
        PT.P_FRONT_FORMS,
        PT.P_REFS,
        PT.P_FRONT_FORMS,
        PT.P_FIGURE,
    ], dtype=np.uint16)
    scores = np.zeros((7, 12), dtype=np.uint8)
    # SCORE_ORDER[0]=FORMS, SCORE_ORDER[1]=FRONT
    scores[2, 0], scores[2, 1] = 20, 200   # FRONT-dominant (TOC / acknowledgments) -> KEEP
    scores[3, 0], scores[3, 1] = 210, 30   # FORMS-dominant (DTIC admin form) -> EXCLUDE
    scores[5, 0], scores[5, 1] = 10, 200   # FRONT-dominant, flagged ILB -> EXCLUDE
    ilb = np.array([False, False, False, False, False, True, False])

    excl = ES.compute_nuisance_mask(prim, scores, ilb_mask=ilb, exclude_forms=True)
    assert excl.tolist() == [False, True, False, True, False, True, False]


def test_build_g4_export_ridge_and_dynamic_dim(tmp_path):
    rng = np.random.default_rng(42)
    n, d_vis, d_sem = 200, 32, 64
    pdir = tmp_path / "pages_exp"
    edir = tmp_path / "eg2"
    ptdir = tmp_path / "pt"
    odir = tmp_path / "g4_exp"
    for d in (pdir, edir, ptdir):
        d.mkdir()

    # Synthetic linear relationship between ColPali and EG2 so ridge achieves high cosine
    W_true = rng.normal(size=(d_vis, d_sem)).astype(np.float32)
    colpali = ES._l2n(rng.normal(size=(n, d_vis)).astype(np.float32))
    eg2 = ES._l2n(colpali @ W_true + 0.05 * rng.normal(size=(n, d_sem)).astype(np.float32))

    # 20 documents x 10 pages each; last 4 docs are pure scan-only (wt == 0)
    doc_uuids = [uuid.uuid4() for _ in range(20)]
    docs_arr = np.empty((n, 16), dtype=np.uint8)
    keys_arr = np.empty((n, 16), dtype=np.uint8)
    pagenos = np.empty(n, dtype=np.uint32)
    wt = np.ones(n, dtype=np.float32)
    for i in range(n):
        di = i // 10
        docs_arr[i] = np.frombuffer(doc_uuids[di].bytes, dtype=np.uint8)
        keys_arr[i] = np.frombuffer(uuid.uuid4().bytes, dtype=np.uint8)
        pagenos[i] = (i % 10) + 1
        if di >= 16:
            wt[i] = 0.0
            eg2[i] = 0.0
    # One textless figure page inside doc 0 (blended w/ doc EG2)
    wt[3] = 0.0
    eg2[3] = 0.0

    colpali.astype("<f4").tofile(pdir / "summaries.f32")
    keys_arr.tofile(pdir / "keys.u128")
    docs_arr.tofile(pdir / "doc.u128")
    pagenos.astype("<u4").tofile(pdir / "pageno.u32")
    with open(pdir / "docs.jsonl", "w") as f:
        for i, du in enumerate(doc_uuids):
            f.write(json.dumps({"doc_id": str(du), "filename": f"DTIC_AD{i:06d}.pdf"}) + "\n")
    with open(pdir / "manifest.json", "w") as f:
        json.dump({"collection": "dtic_archive_pages_pooled", "rows": n, "dim": d_vis}, f)

    eg2.astype("<f4").tofile(edir / "eg2_pages.f32")
    wt.astype("<f4").tofile(edir / "eg2_weights.f32")
    with open(edir / "eg2_manifest.json", "w") as f:
        json.dump({"rows": n, "dim": d_sem}, f)

    # Mark 10 blank and 10 FORMS-dominant pages -> 180 kept
    field = np.full(n, PT.P_SUBJECT, dtype=np.uint16)
    scores = np.zeros((n, 12), dtype=np.uint8)
    field[0:10] = PT.P_BLANK
    field[10:20] = PT.P_FRONT_FORMS
    scores[10:20, 0] = 220
    scores[10:20, 1] = 10
    # Mark 10 FRONT-dominant (TOC) + 10 REFS -> MUST BE KEPT
    field[20:30] = PT.P_FRONT_FORMS
    scores[20:30, 0] = 15
    scores[20:30, 1] = 230
    field[30:40] = PT.P_REFS
    np.save(ptdir / "final_field.npy", field)
    np.save(ptdir / "final_scores.npy", scores)

    man, ev = ES.build_g4_export(
        str(pdir), str(edir), str(ptdir), str(odir),
        val_docs_frac=0.15, use_mlp=False, seed=42,
    )
    assert man["rows"] == 180
    assert man["dim"] == d_sem
    assert man["excluded_nuisance_pages"] == 20
    assert ev["ridge"]["mean_cosine"] > 0.90

    # Verify mapbuild steps.Export reads dynamic dim cleanly
    exp = S.Export(str(odir))
    assert exp.n == 180
    assert exp.dim == d_sem
    assert exp.summaries.shape == (180, d_sem)
    assert np.all(np.isfinite(exp.x()))
