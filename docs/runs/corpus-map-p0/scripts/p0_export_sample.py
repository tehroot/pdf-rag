#!/usr/bin/env python3
"""Export a sample of page summaries from production Qdrant. READ ONLY.

summary = mean of the 32 `pooled_rows` vectors of a page, L2-normalized (decision M1).
Scrolls dtic_archive_pages in pages of --batch points with only `pooled_rows`, sleeps
--sleep seconds between requests (low rate: production search runs on the same host).
Writes <out>.npy (N x 320 float32) and <out>.ids.txt (point id per row).
"""
import argparse, json, time, urllib.request

import numpy as np

ap = argparse.ArgumentParser()
ap.add_argument("--qdrant", default="http://127.0.0.1:6333")
ap.add_argument("--collection", default="dtic_archive_pages")
ap.add_argument("--n", type=int, default=100_000)
ap.add_argument("--batch", type=int, default=256)
ap.add_argument("--sleep", type=float, default=0.2)
ap.add_argument("--out", default="summaries_100k")
args = ap.parse_args()

url = f"{args.qdrant}/collections/{args.collection}/points/scroll"
rows, ids, offset, t0 = [], [], None, time.time()
while len(rows) < args.n:
    body = {"limit": min(args.batch, args.n - len(rows)), "with_payload": False,
            "with_vector": ["pooled_rows"]}
    if offset is not None:
        body["offset"] = offset
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    res = json.load(urllib.request.urlopen(req, timeout=300))["result"]
    for p in res["points"]:
        m = np.asarray(p["vector"]["pooled_rows"], dtype=np.float32).mean(axis=0)
        rows.append(m / max(np.linalg.norm(m), 1e-12))
        ids.append(str(p["id"]))
    offset = res.get("next_page_offset")
    if offset is None:
        break
    if len(rows) % 10_240 < args.batch:
        print(f"{len(rows)} points, {time.time() - t0:.0f} s", flush=True)
    time.sleep(args.sleep)

np.save(args.out + ".npy", np.stack(rows).astype(np.float32))
with open(args.out + ".ids.txt", "w") as f:
    f.write("\n".join(ids) + "\n")
print(f"done: {len(rows)} summaries in {time.time() - t0:.0f} s -> {args.out}.npy")
