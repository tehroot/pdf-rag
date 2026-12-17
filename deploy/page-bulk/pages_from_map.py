#!/usr/bin/env python3
"""Page list for the bulk page cache (docs/plans/page-cache-bulk-v1.md), from the map's page
shards, so the C240 does not have to list its page store.

  python3 -I deploy/page-bulk/pages_from_map.py <map>/<generation>/pages > pages.tsv
  python3 -I deploy/page-bulk/pages_from_map.py <map>/<generation>/pages --sample 1000 --seed 1 > sample.tsv

Output: doc_id<TAB>page, one line per page, in page-index order (PageBulk's --manifest).
Needs numpy and mapbuild (mapbuild/src on the path; this script adds it).
"""
import argparse
import glob
import pathlib
import random
import sys
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "mapbuild" / "src"))
from mapbuild.formats import decode_page_shard  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("pages_dir", help="the map generation's pages/ directory (CMPG shards)")
    ap.add_argument("--sample", type=int, help="draw this many pages uniformly instead of all")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rows = []
    for f in sorted(glob.glob(str(pathlib.Path(a.pages_dir) / "*.bin"))):
        _, e = decode_page_shard(pathlib.Path(f).read_bytes())
        rows += [(str(uuid.UUID(bytes=bytes(d))), int(p)) for d, p in zip(e["doc"], e["page_number"])]
    if not rows:
        sys.exit(f"no page shards in {a.pages_dir}")
    if a.sample:
        rows = random.Random(a.seed).sample(rows, a.sample)
    out = sys.stdout
    for d, p in rows:
        out.write(f"{d}\t{p}\n")
    print(f"{len(rows)} pages", file=sys.stderr)


if __name__ == "__main__":
    main()
