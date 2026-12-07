#!/usr/bin/env python3
"""T2 step 1, collection part: make `tq50k` on qdrant-tq with the
production config of dtic_archive_pages (read 2026-12-02), with two
differences for the load:

  - default_segment_number 1 (production 18): one data segment of about
    50,000 pages = the work of one production segment (plan, "Size").
  - indexing_threshold 0 during the copy: no HNSW build while the points
    arrive. t2_finish.py sets it to 20,000 (the production value), and
    the optimizer then builds the one indexed segment.

The quantization keeps the production form `always_ram: true`, not
`memory: "pinned"`: Qdrant compares the config literally (finding F13),
so the baseline must be written as production writes it.

Run as <user>. Does nothing if the collection exists.
"""
import json
import sys

from t2_common import DST_C, DST_REST, SRC_C, SRC_REST, log, rest

MV = {"comparator": "max_sim"}
CONFIG = {
    "vectors": {
        "original": {"size": 320, "distance": "Cosine", "on_disk": True,
                     "multivector_config": MV, "hnsw_config": {"m": 0},
                     "quantization_config": {"binary": {"always_ram": True}}},
        "pooled_rows": {"size": 320, "distance": "Cosine", "on_disk": True, "multivector_config": MV},
        "pooled_cols": {"size": 320, "distance": "Cosine", "on_disk": True, "multivector_config": MV},
    },
    "shard_number": 1,
    "replication_factor": 1,
    "on_disk_payload": True,
    "hnsw_config": {"m": 16, "ef_construct": 100, "full_scan_threshold": 10000},
    "quantization_config": {"scalar": {"type": "int8", "quantile": 0.99, "always_ram": True}},
    "optimizers_config": {"default_segment_number": 1, "max_segment_size": 100000000,
                          "indexing_threshold": 0},
}
INDEXES = [("doc_id", "keyword"), ("filename", "keyword"), ("page_number", "integer")]


def main():
    names = [c["name"] for c in rest(DST_REST, "/collections")["collections"]]
    if DST_C in names:
        log(f"{DST_C} exists; nothing done")
    else:
        rest(DST_REST, f"/collections/{DST_C}", CONFIG, method="PUT")
        for field, schema in INDEXES:
            rest(DST_REST, f"/collections/{DST_C}/index?wait=true",
                 {"field_name": field, "field_schema": schema}, method="PUT")
        log(f"{DST_C} made")
    dst = rest(DST_REST, f"/collections/{DST_C}")["config"]
    src = rest(SRC_REST, f"/collections/{SRC_C}")["config"]
    # Show the two configs side by side; only the optimizer values may differ.
    for key in ("params", "hnsw_config", "quantization_config", "optimizer_config"):
        same = src[key] == dst[key]
        print(f"--- {key}: {'same as production' if same else 'DIFFERS'}")
        if not same:
            print("production:", json.dumps(src[key], sort_keys=True))
            print("tq50k:     ", json.dumps(dst[key], sort_keys=True))


if __name__ == "__main__":
    sys.exit(main())
