#!/usr/bin/env python3
"""T2 step 2: select whole documents at random until the sum is at least
50,000 pages. Writes t2_docs.json. Read-only on production (one facet call).

Repeatable: the facet result is sorted by doc_id before the shuffle, and
the seed is fixed, so the same corpus gives the same list.
"""
import json
import os
import random
import statistics
import sys
import time

from t2_common import DOCS, SRC_C, SRC_REST, log, rest

SEED = 20261202
TARGET = 50000


def main():
    if os.path.exists(DOCS):
        log(f"{DOCS} exists; nothing done")
        return
    hits = rest(SRC_REST, f"/collections/{SRC_C}/facet",
                {"key": "doc_id", "limit": 100000, "exact": True})["hits"]
    counts = sorted((h["value"], h["count"]) for h in hits)
    total = sum(c for _, c in counts)
    log(f"production: {len(counts)} documents, {total} pages")
    order = counts[:]
    random.Random(SEED).shuffle(order)
    chosen, pages = [], 0
    for doc, n in order:
        if pages >= TARGET:
            break
        chosen.append([doc, n])
        pages += n
    sizes = [n for _, n in chosen]
    out = {
        "made": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": SRC_C, "source_docs": len(counts), "source_pages": total,
        "seed": SEED, "target_pages": TARGET,
        "docs": len(chosen), "pages": pages,
        "pages_per_doc": {"median": statistics.median(sizes), "mean": round(statistics.mean(sizes), 1),
                          "min": min(sizes), "max": max(sizes)},
        "doc_pages": chosen,
    }
    json.dump(out, open(DOCS, "w"), indent=1)
    log(f"selected {len(chosen)} documents, {pages} pages -> {DOCS}")
    print(json.dumps({k: v for k, v in out.items() if k != "doc_pages"}, indent=1))


if __name__ == "__main__":
    sys.exit(main())
