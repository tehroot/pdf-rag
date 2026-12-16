#!/usr/bin/env python3
"""P1 step export-chunks: chunk text for the topic labels, from production Qdrant. READ ONLY.

Qdrant use: POST /collections/<c>/points/scroll (payload only, no vectors) and
POST /collections/<c>/points/count. One request at a time, --sleep seconds between them.

Output in --out DIR:
  chunks.jsonl   one line per chunk: {"d": doc_id, "p": page_start, "q": page_end, "t": text}
  state.json     checkpoint: lines, bytes, next scroll offset (atomic rename)
  manifest.json  at the end: counts and times
Resume: run the same command again; chunks.jsonl is cut back to the checkpointed size.
Standalone: needs Python 3.9+ only.
"""
import argparse, json, os, sys, time, urllib.error, urllib.request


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


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--qdrant", default="http://127.0.0.1:6333")
    ap.add_argument("--collection", default="dtic_archive")
    ap.add_argument("--out", required=True)
    ap.add_argument("--batch", type=int, default=512)
    ap.add_argument("--sleep", type=float, default=0.2)
    ap.add_argument("--limit", type=int, default=0, help="stop after N chunks (0 = all); for a test")
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    base = f"{args.qdrant}/collections/{args.collection}/points"
    state_path = os.path.join(args.out, "state.json")
    state = {"lines": 0, "bytes": 0, "offset": None, "done": False,
             "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if os.path.exists(state_path):
        with open(state_path) as f:
            state = json.load(f)
        if state.get("done"):
            print(f"already done: {state['lines']} chunks")
            return
    if "count_before" not in state:
        state["count_before"] = post(base + "/count", {"exact": True})["count"]
        write_state(state_path, state)

    out = open(os.path.join(args.out, "chunks.jsonl"), "a+b")
    out.truncate(state["bytes"])
    out.seek(0, os.SEEK_END)
    t0, lines0 = time.time(), state["lines"]
    print(f"start at chunk {state['lines']}, collection count {state['count_before']}", flush=True)
    while True:
        limit = args.batch
        if args.limit:
            limit = min(limit, args.limit - state["lines"])
            if limit <= 0:
                break
        body = {"limit": limit, "with_vector": False,
                "with_payload": ["doc_id", "page_start", "page_end", "text"]}
        if state["offset"] is not None:
            body["offset"] = state["offset"]
        res = post(base + "/scroll", body)
        pts = res["points"]
        if pts:
            buf = "".join(json.dumps({"d": (p.get("payload") or {}).get("doc_id"),
                                      "p": (p.get("payload") or {}).get("page_start"),
                                      "q": (p.get("payload") or {}).get("page_end"),
                                      "t": (p.get("payload") or {}).get("text") or ""},
                                     ensure_ascii=False) + "\n" for p in pts).encode()
            out.write(buf)
            out.flush()
            os.fsync(out.fileno())
            state["lines"] += len(pts)
            state["bytes"] = out.tell()
        state["offset"] = res.get("next_page_offset")
        write_state(state_path, state)
        n = state["lines"]
        if n // 20_480 != (n - len(pts)) // 20_480:
            rate = (n - lines0) / max(time.time() - t0, 1e-9)
            print(f"{n} chunks, {rate:.0f} chunks/s", flush=True)
        if state["offset"] is None:
            break
        time.sleep(args.sleep)
    out.close()

    if state["offset"] is None:
        state["done"] = True
        state["count_after"] = post(base + "/count", {"exact": True})["count"]
        state["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        write_state(state_path, state)
        manifest = {"collection": args.collection, "chunks": state["lines"],
                    "bytes": state["bytes"],
                    **{k: state[k] for k in ("count_before", "count_after", "started", "finished")}}
        with open(os.path.join(args.out, "manifest.json"), "w") as f:
            json.dump(manifest, f, indent=2)
        print(json.dumps(manifest), flush=True)
    else:
        print(f"stopped at --limit: {state['lines']} chunks", flush=True)


if __name__ == "__main__":
    sys.exit(main())
