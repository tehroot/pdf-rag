#!/usr/bin/env python3
"""T2 step 3: copy the selected documents from production to tq50k.

For each document: gRPC `scroll` on production with the filter
doc_id = <id> (read only), 8 pages per call, vectors and payload; then a
gRPC `upsert` of the same 8 points to tq50k, wait=true. The point ids
stay the same, so a repeat of a document writes the same points again.

Checkpoint: one JSON line per finished document in t2_copy.done. A
restart skips those documents.

  t2_copy.py --dry-run         one batch of the first document: sizes, times
  t2_copy.py --workers 4       the full copy (run it in a systemd unit)
"""
import argparse
import json
import os
import sys
import time
from multiprocessing import Pool

from t2_common import DOCS, DONE, DST_C, SRC_C, grpc_client, log

BATCH = 8   # pages per request: the multivector batch gotcha in CLAUDE.md
_src = _dst = None


def _init():
    global _src, _dst
    _src = grpc_client(6333, 6334)
    _dst = grpc_client(6343, 6344)


def _flt(doc):
    from qdrant_client import models
    return models.Filter(must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc))])


def _points(recs):
    from qdrant_client import models
    return [models.PointStruct(id=r.id, vector=r.vector, payload=r.payload) for r in recs]


def copy_doc(item):
    doc, expected = item
    t0 = time.time()
    t_read = t_write = 0.0
    off, pages, tokens = None, 0, 0
    while True:
        t = time.time()
        recs, off = _src.scroll(SRC_C, scroll_filter=_flt(doc), limit=BATCH, offset=off,
                                with_payload=True, with_vectors=True)
        t_read += time.time() - t
        if recs:
            t = time.time()
            _dst.upsert(DST_C, points=_points(recs), wait=True)
            t_write += time.time() - t
            pages += len(recs)
            tokens += sum(len(r.vector["original"]) for r in recs)
        if off is None:
            break
    return {"doc": doc, "pages": pages, "expected": expected, "tokens": tokens,
            "s": round(time.time() - t0, 2), "read_s": round(t_read, 2), "write_s": round(t_write, 2)}


def dry_run(docs):
    _init()
    doc, n = docs[0]
    t = time.time()
    recs, off = _src.scroll(SRC_C, scroll_filter=_flt(doc), limit=BATCH,
                            with_payload=True, with_vectors=True)
    t_read = time.time() - t
    toks = [len(r.vector["original"]) for r in recs]
    mb = sum(toks) * 320 * 4 / 1e6
    log(f"scroll: doc {doc} ({n} pages): {len(recs)} points, tokens {toks}, "
        f"original about {mb:.1f} MB f32, {t_read:.2f} s")
    r0 = recs[0]
    print("payload of the first point:", json.dumps(r0.payload))
    print("vector names and row counts:", {k: len(v) for k, v in r0.vector.items()})
    t = time.time()
    _dst.upsert(DST_C, points=_points(recs), wait=True)
    log(f"upsert of {len(recs)} points to {DST_C}: {time.time() - t:.2f} s (the full copy writes them again)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    sel = json.load(open(DOCS))
    docs = [tuple(d) for d in sel["doc_pages"]]
    if a.dry_run:
        return dry_run(docs)

    done = set()
    if os.path.exists(DONE):
        done = {json.loads(line)["doc"] for line in open(DONE)}
    todo = [d for d in docs if d[0] not in done]
    total_pages = sum(n for _, n in todo)
    log(f"{len(docs)} documents selected, {len(done)} done before, {len(todo)} to copy "
        f"({total_pages} pages), {a.workers} workers")

    t0 = time.time()
    pages = tokens = ndocs = 0
    bad = []
    with Pool(a.workers, initializer=_init) as pool, open(DONE, "a") as f:
        for r in pool.imap_unordered(copy_doc, todo):
            if r["pages"] != r["expected"]:
                bad.append(r)
                log("COUNT MISMATCH", json.dumps(r))
                continue                       # not written to DONE: a restart repeats it
            f.write(json.dumps(r) + "\n")
            f.flush()
            ndocs += 1
            pages += r["pages"]
            tokens += r["tokens"]
            if ndocs % 25 == 0 or ndocs == len(todo):
                el = time.time() - t0
                rate = pages / el
                log(f"{ndocs}/{len(todo)} docs, {pages}/{total_pages} pages, {rate:.1f} pages/s, "
                    f"{tokens * 1280 / el / 1e6:.0f} MB/s original f32, "
                    f"ETA {(total_pages - pages) / rate / 60:.0f} min")
    log(f"end: {ndocs} documents, {pages} pages, {tokens} tokens, {time.time() - t0:.0f} s, "
        f"{len(bad)} mismatches")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
