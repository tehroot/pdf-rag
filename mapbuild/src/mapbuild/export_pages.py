#!/usr/bin/env python3
"""P1 step export-pages: one summary vector per page from production Qdrant. READ ONLY.

summary = mean of the 32 `pooled_rows` vectors of a page, L2-normalized (plan decision M1).

Qdrant use: POST /collections/<c>/points/scroll and POST /collections/<c>/points/count
only. No other endpoint. One request at a time, --sleep seconds between requests.

Outputs in --out DIR (raw little-endian arrays, one row per page, scroll order):
  summaries.f32   N x 320 float32
  keys.u128       N x 16 B   page point UUID (bytes in canonical hex order, as lookup.bin)
  doc.u128        N x 16 B   payload doc_id as UUID bytes (zeros if not a UUID; counted)
  pageno.u32      N x uint32 payload page_number
  docs.jsonl      {"doc_id", "filename"} once per doc_id per batch (duplicates possible; dedupe later)
  state.json      checkpoint: rows written + next scroll offset (atomic rename)
  manifest.json   at the end: counts, shapes, times, collection count before/after

Resume: run the same command again. The files are cut back to the row count in
state.json, and the scroll continues from its offset.
Standalone: needs Python 3.9+ and numpy only.
"""
import argparse, json, os, sys, time, urllib.error, urllib.request, uuid

import numpy as np

DIM = 320
FILES = {"summaries.f32": DIM * 4, "keys.u128": 16, "doc.u128": 16, "pageno.u32": 4}


def post(url, body, timeout=300, retries=8):
    data = json.dumps(body).encode()
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data, {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)["result"]
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            wait = min(5 * 2 ** attempt, 300)
            print(f"request failed ({e}); retry {attempt + 1}/{retries} in {wait} s", flush=True)
            time.sleep(wait)
    raise SystemExit(f"giving up after {retries} retries: {url}")


def write_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def uuid_bytes(s):
    try:
        return uuid.UUID(str(s)).bytes, True
    except (ValueError, TypeError, AttributeError):
        return b"\0" * 16, False


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--qdrant", default="http://127.0.0.1:6333")
    ap.add_argument("--collection", default="dtic_archive_pages")
    ap.add_argument("--out", required=True)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--sleep", type=float, default=0.2)
    ap.add_argument("--limit", type=int, default=0, help="stop after N rows (0 = all); for a test")
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    base = f"{args.qdrant}/collections/{args.collection}/points"
    state_path = os.path.join(args.out, "state.json")
    state = {"rows": 0, "offset": None, "done": False, "bad_doc_id": 0, "docs_bytes": 0,
             "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if os.path.exists(state_path):
        with open(state_path) as f:
            state = json.load(f)
        if state.get("done"):
            print(f"already done: {state['rows']} rows")
            return
    if "count_before" not in state:
        state["count_before"] = post(base + "/count", {"exact": True})["count"]
        write_state(state_path, state)

    # Cut each file back to the checkpointed row count (drops a partial last batch).
    fh = {}
    for name, size in FILES.items():
        p = os.path.join(args.out, name)
        f = open(p, "a+b")
        f.truncate(state["rows"] * size)
        f.seek(0, os.SEEK_END)
        fh[name] = f
    docs_f = open(os.path.join(args.out, "docs.jsonl"), "a+b")
    docs_f.truncate(state["docs_bytes"])
    docs_f.seek(0, os.SEEK_END)

    t0, rows0 = time.time(), state["rows"]
    print(f"start at row {state['rows']}, collection count {state['count_before']}", flush=True)
    while True:
        limit = args.batch
        if args.limit:
            limit = min(limit, args.limit - state["rows"])
            if limit <= 0:
                break
        body = {"limit": limit, "with_payload": ["doc_id", "page_number", "filename"],
                "with_vector": ["pooled_rows"]}
        if state["offset"] is not None:
            body["offset"] = state["offset"]
        res = post(base + "/scroll", body)
        pts = res["points"]
        if pts:
            summ = np.empty((len(pts), DIM), dtype="<f4")
            keys, docs = bytearray(), bytearray()
            pagenos = np.empty(len(pts), dtype="<u4")
            batch_docs = {}
            for i, p in enumerate(pts):
                v = np.asarray(p["vector"]["pooled_rows"], dtype=np.float32)
                if v.ndim != 2 or v.shape[1] != DIM:
                    raise SystemExit(f"point {p['id']}: pooled_rows shape {v.shape}")
                m = v.mean(axis=0)
                summ[i] = m / max(float(np.linalg.norm(m)), 1e-12)
                k, ok = uuid_bytes(p["id"])
                if not ok:
                    raise SystemExit(f"point id is not a UUID: {p['id']}")
                keys += k
                pl = p.get("payload") or {}
                d, ok = uuid_bytes(pl.get("doc_id"))
                docs += d
                state["bad_doc_id"] += 0 if ok else 1
                pagenos[i] = int(pl.get("page_number", 0))
                batch_docs.setdefault(str(pl.get("doc_id")), pl.get("filename"))
            fh["summaries.f32"].write(summ.tobytes())
            fh["keys.u128"].write(bytes(keys))
            fh["doc.u128"].write(bytes(docs))
            fh["pageno.u32"].write(pagenos.tobytes())
            docs_f.write("".join(json.dumps({"doc_id": d, "filename": fn}) + "\n"
                                 for d, fn in batch_docs.items()).encode())
            for f in (*fh.values(), docs_f):
                f.flush()
                os.fsync(f.fileno())
            state["rows"] += len(pts)
            state["docs_bytes"] = docs_f.tell()
        state["offset"] = res.get("next_page_offset")
        write_state(state_path, state)
        n = state["rows"]
        if n // 10_240 != (n - len(pts)) // 10_240:
            rate = (n - rows0) / max(time.time() - t0, 1e-9)
            print(f"{n} rows, {rate:.0f} rows/s", flush=True)
        if state["offset"] is None:
            break
        time.sleep(args.sleep)

    for f in (*fh.values(), docs_f):
        f.close()
    if state["offset"] is None:
        state["done"] = True
        state["count_after"] = post(base + "/count", {"exact": True})["count"]
        state["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        write_state(state_path, state)
        manifest = {"collection": args.collection, "rows": state["rows"], "dim": DIM,
                    "files": {k: {"bytes_per_row": v} for k, v in FILES.items()},
                    "summary": "mean of pooled_rows, L2-normalized, float32 LE",
                    "key_order": "Qdrant scroll order (point id)",
                    **{k: state[k] for k in ("count_before", "count_after", "bad_doc_id",
                                             "started", "finished")}}
        with open(os.path.join(args.out, "manifest.json"), "w") as f:
            json.dump(manifest, f, indent=2)
        print(json.dumps(manifest), flush=True)
        if state["count_after"] != state["rows"] or state["count_before"] != state["rows"]:
            print("WARNING: row count differs from the collection count", flush=True)
    else:
        print(f"stopped at --limit: {state['rows']} rows", flush=True)


if __name__ == "__main__":
    sys.exit(main())
