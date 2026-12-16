#!/usr/bin/env python3
"""O1 visual check: query-to-square overlay on the top hit page. READ ONLY.

For each query:
  1. sidecar /embed_query -> query multivector (rows x 320)
  2. Qdrant query on dtic_archive_pages: prefetch pooled_rows (50), rerank on original -> top hit
  3. retrieve the hit's `original` multivector
  4. layout (doc §4.4): skip leading zero rows, skip 4 prompt rows, take h x w squares,
     7 prompt rows at the end; h, w from smart_resize(page_height, page_width)
  5. score per square = max over query rows of <q_i, d_j>; render over the page PNG
Checks printed per query: the row count matches the layout, and the MaxSim recomputed over
all stored rows equals the Qdrant score (and the share of it that comes from image rows).
Writes o1_<n>.png in the current folder. No write to Qdrant.
"""
import json, math, sys, urllib.request

import numpy as np
from PIL import Image

QDRANT = "http://127.0.0.1:6333"
SIDECAR = "http://127.0.0.1:8090"
IMAGES = "/tank/page-images"
COLL = "dtic_archive_pages"
FACTOR, MIN_PX, MAX_PX = 32, 65536, 1280 * 32 * 32   # processor: shortest_edge 65536, 1,280 tokens
N_BEFORE, N_AFTER = 4, 7
N_QUERY_AUG = 10   # the processor appends 10 <|endoftext|> augmentation tokens to each query
WORDS_ONLY = True  # overlay from the word tokens only (the scores and checks use all rows)
INK_MASK = True    # blank squares (mean ink < INK_MIN) get no color
INK_MIN = 0.02

QUERIES = sys.argv[1:] or [
    "REPORT DOCUMENTATION PAGE",
    "Approved for public release; distribution unlimited",
    "block diagram of the system",
]


def post(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=300))


def smart_resize(h, w):
    """Qwen2-VL rule (transformers image_processing_qwen2_vl.smart_resize)."""
    hb, wb = round(h / FACTOR) * FACTOR, round(w / FACTOR) * FACTOR
    if hb * wb > MAX_PX:
        beta = math.sqrt(h * w / MAX_PX)
        hb, wb = math.floor(h / beta / FACTOR) * FACTOR, math.floor(w / beta / FACTOR) * FACTOR
    elif hb * wb < MIN_PX:
        beta = math.sqrt(MIN_PX / (h * w))
        hb, wb = math.ceil(h * beta / FACTOR) * FACTOR, math.ceil(w * beta / FACTOR) * FACTOR
    return hb // FACTOR, wb // FACTOR


def heat_rgba(grid, size, lo, hi):
    """Map scores to a red-yellow layer; alpha grows with the score."""
    v = np.clip((grid - lo) / max(hi - lo, 1e-6), 0, 1)
    rgba = np.zeros(grid.shape + (4,), dtype=np.uint8)
    rgba[..., 0] = 255
    rgba[..., 1] = (v * 255).astype(np.uint8)
    rgba[..., 3] = (v ** 1.5 * 170).astype(np.uint8)
    return Image.fromarray(rgba, "RGBA").resize(size, Image.BILINEAR)


for n, query in enumerate(QUERIES, 1):
    q = np.asarray(post(f"{SIDECAR}/embed_query", {"query": query})["vectors"], dtype=np.float32)
    res = post(f"{QDRANT}/collections/{COLL}/points/query", {
        "prefetch": {"query": q.tolist(), "using": "pooled_rows", "limit": 50},
        "query": q.tolist(), "using": "original", "limit": 1, "with_payload": True})
    hit = res["result"]["points"][0]
    pl = hit["payload"]
    pt = post(f"{QDRANT}/collections/{COLL}/points", {"ids": [hit["id"]], "with_vector": ["original"],
                                                     "with_payload": False})
    d = np.asarray(pt["result"][0]["vector"]["original"], dtype=np.float32)

    zero = ~d.any(axis=1)
    lead = int(np.argmax(~zero)) if (~zero).any() else len(d)
    h, w = smart_resize(pl["page_height"], pl["page_width"])
    expected = lead + N_BEFORE + h * w + N_AFTER
    sq = d[lead + N_BEFORE: lead + N_BEFORE + h * w]

    sims_all = q @ d.T                                   # query rows x all stored rows
    maxsim_all = float(sims_all.max(axis=1).sum())
    best = sims_all.argmax(axis=1)                       # best stored row per query row
    from_image = float(((best >= lead + N_BEFORE) & (best < lead + N_BEFORE + h * w)).mean())
    qv = q[: len(q) - N_QUERY_AUG] if WORDS_ONLY else q
    grid = (qv @ sq.T).max(axis=0).reshape(h, w)
    grid_aug = (q[len(q) - N_QUERY_AUG:] @ sq.T).max(axis=0)

    img = Image.open(f"{IMAGES}/{pl['page_image_key']}").convert("RGBA")
    gray = np.asarray(img.convert("L").resize((w * 8, h * 8)), dtype=np.float32) / 255.0
    ink = (1.0 - gray).reshape(h, 8, w, 8).mean(axis=(1, 3)).ravel()   # 0 = blank square
    if INK_MASK:   # squares with almost no ink get no color
        grid = np.where(ink.reshape(h, w) >= INK_MIN, grid, grid.min())
    lo, hi = np.percentile(grid, 50), grid.max()
    over = Image.alpha_composite(img, heat_rgba(grid, img.size, lo, hi))
    both = Image.new("RGB", (img.width * 2 + 20, img.height), "white")
    both.paste(img.convert("RGB"), (0, 0))
    both.paste(over.convert("RGB"), (img.width + 20, 0))
    scale = 1400 / both.height
    both.resize((int(both.width * scale), 1400), Image.LANCZOS).save(f"o1_{n}.png")

    def ink_top(scores, k=20):
        return round(float(ink[np.argsort(scores)[::-1][:k]].mean()), 3)

    top = np.argsort(grid.ravel())[::-1][:5]
    print(json.dumps({
        "query": query, "query_rows": len(q), "file": pl["filename"], "page": pl["page_number"],
        "page_px": [pl["page_width"], pl["page_height"]], "grid_hxw": [h, w],
        "rows_stored": len(d), "rows_expected": expected, "layout_ok": expected == len(d),
        "zero_rows_lead": lead, "qdrant_score": round(hit["score"], 4),
        "maxsim_recomputed": round(maxsim_all, 4),
        "share_of_query_rows_matched_on_image": round(from_image, 3),
        "top5_squares_row_col": [[int(i // w), int(i % w), round(float(grid.ravel()[i]), 3)] for i in top],
        "words_only": WORDS_ONLY,
        "ink_of_top20_squares_words": ink_top(grid.ravel()),
        "ink_of_top20_squares_aug": ink_top(grid_aug),
        "out": f"o1_{n}.png"}))
