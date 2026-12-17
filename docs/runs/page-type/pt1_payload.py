"""PT1 (plan page-type-v1 §3.2): page payload of g1 pages, read only.

Scrolls dtic_archive_pages (main Qdrant, 127.0.0.1:6333) with the READ-ONLY key from the
environment (QDRANT_READ_ONLY_API_KEY, given by systemd EnvironmentFile; never on a
command line). Payload fields only, no vectors, 1,000 points per request, 50 ms pause.
Writes only to OUT (default ~/pt1): payload.i32 (rows = export rows; cols = text_quality,
page_image_size_bytes, page_width, page_height; -1 = missing), payload.json.
"""
import json, os, sys, time, urllib.request, uuid
import numpy as np

E = "/tank/map/work/g1/export/"
OUT = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/pt1")
URL = "http://127.0.0.1:6333/collections/dtic_archive_pages/points/scroll"
FIELDS = ["text_quality", "page_image_size_bytes", "page_width", "page_height"]
KEY = os.environ["QDRANT_READ_ONLY_API_KEY"]

keys = np.fromfile(E + "keys.u128", np.uint8).reshape(-1, 16)
ROW = {keys[i].tobytes(): i for i in range(len(keys))}
out = np.full((len(keys), len(FIELDS)), -1, np.int32)
seen = unknown = calls = 0
offset = None
t0 = time.time()
while True:
    body = {"limit": 1000, "with_payload": {"include": FIELDS}, "with_vector": False}
    if offset is not None:
        body["offset"] = offset
    req = urllib.request.Request(URL, json.dumps(body).encode(), method="POST",
                                 headers={"api-key": KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        res = json.load(r)["result"]
    calls += 1
    for p in res["points"]:
        i = ROW.get(uuid.UUID(str(p["id"])).bytes)
        if i is None:
            unknown += 1
            continue
        seen += 1
        pl = p.get("payload") or {}
        out[i] = [int(pl[f]) if isinstance(pl.get(f), (int, float)) else -1 for f in FIELDS]
    offset = res.get("next_page_offset")
    if offset is None:
        break
    time.sleep(0.05)
os.makedirs(OUT, exist_ok=True)
out.tofile(os.path.join(OUT, "payload.i32"))
meta = {"rows": len(keys), "fields": FIELDS, "points_seen": seen, "points_not_in_export": unknown,
        "rows_missing": int((out[:, 0] < 0).sum()), "calls": calls,
        "seconds": round(time.time() - t0), "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
json.dump(meta, open(os.path.join(OUT, "payload.json"), "w"), indent=1)
print(json.dumps(meta), flush=True)
