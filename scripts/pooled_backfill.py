#!/usr/bin/env python3
"""Backfill <kb>_pages_pooled on the pooled Qdrant from <kb>_pages on the main one.

P5 step 5f, host step H6 (docs/plans/pooled-nvme-split-code-v1.md §3,
docs/runs/split-query/README.md). The main instance is only READ (scroll with
the read-only key); the pooled instance gets the writes (full key).

Each point keeps its id and gets only pooled_rows + pooled_cols and the payload
fields doc_id, filename, page_number: the same projection as
ColPaliPipeline.toPooledPoints, so the dual write (pooled-write=true) and this
backfill produce identical points. Upserts are idempotent by id, so a rerun or a
resume after a crash is safe.

Modes:
  create   create <kb>_pages_pooled + payload indexes if missing (the layout of
           QdrantClient.MultiVectorConfig.pooledOnDiskInt8 + POOLED_OPTIMIZERS)
  copy     scroll + upsert; --limit N stops after N points (the ETA measurement);
           resumable through --state (the next scroll offset after each batch)
  verify   exact counts of both collections, and a sample of points compared
           bit for bit (vectors) and field for field (payload)

Keys come from the environment, never from the command line:
  QDRANT_READ_ONLY_API_KEY  main instance (read)
  QDRANT_API_KEY            pooled instance (write)

Requires qdrant-client (gRPC). Example (C240, inside a systemd-run unit):
  python3 pooled_backfill.py --kb dtic_archive copy --limit 10000 --state ~/h6/state.json
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
import urllib.request
import uuid

from qdrant_client import QdrantClient, models

POOLED_FIELDS = ("doc_id", "filename", "page_number")
POOLED_VECTORS = ("pooled_rows", "pooled_cols")
# 64 MB gRPC messages: a 128-point batch with two 32 x 320 f32 multivectors per
# point is about 10 MB; the default 4 MB receive limit would refuse it.
GRPC_OPTIONS = {"grpc.max_send_message_length": 64 << 20,
                "grpc.max_receive_message_length": 64 << 20}


def log(*a):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), *a, flush=True)


def client(host, rest_port, grpc_port, key):
    return QdrantClient(host=host, port=rest_port, grpc_port=grpc_port, prefer_grpc=True,
                        api_key=key or None, https=False, timeout=600,
                        grpc_options=GRPC_OPTIONS, check_compatibility=False)


def rest(method, url, key, body=None):
    req = urllib.request.Request(url, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


def create(args, pooled_key):
    """The same request body as ColPaliPipeline.ensureCollection with the dual write on."""
    base = f"http://{args.pooled_host}:{args.pooled_rest_port}/collections/{args.pooled_collection}"
    status, info = rest("GET", base, pooled_key)
    if status == 200:
        log("exists:", args.pooled_collection, "status", info["result"]["status"])
    elif status == 404:
        main = client(args.main_host, args.main_rest_port, args.main_grpc_port,
                      os.environ.get("QDRANT_READ_ONLY_API_KEY", ""))
        dim = main.get_collection(args.main_collection).config.params.vectors["pooled_rows"].size
        vec = {"size": dim, "distance": "Cosine", "multivector_config": {"comparator": "max_sim"},
               "hnsw_config": {"m": 16},
               "quantization_config": {"scalar": {"type": "int8", "quantile": 0.99, "always_ram": True}},
               "on_disk": True}
        body = {"vectors": {v: vec for v in POOLED_VECTORS},
                "optimizers_config": {"default_segment_number": 18, "max_segment_size": 100_000_000}}
        status, _ = rest("PUT", base, pooled_key, body)
        if status != 200:
            sys.exit(f"create failed: HTTP {status}")
        log("created:", args.pooled_collection, "dim", dim)
    else:
        sys.exit(f"GET {args.pooled_collection}: HTTP {status}")
    for field, schema in (("doc_id", "keyword"), ("filename", "keyword"), ("page_number", "integer")):
        status, _ = rest("PUT", base + "/index?wait=true", pooled_key,
                         {"field_name": field, "field_schema": schema})
        log("index", field, schema, "HTTP", status)


def project(p):
    vec = {v: p.vector[v] for v in POOLED_VECTORS}
    payload = {f: (p.payload or {}).get(f) for f in POOLED_FIELDS}
    return models.PointStruct(id=p.id, vector=vec, payload=payload)


def copy(args, main, pooled):
    offset = None
    done = 0
    if args.state and os.path.exists(args.state):
        with open(args.state) as f:
            st = json.load(f)
        offset, done = st.get("offset"), st.get("done", 0)
        log("resume at offset", offset, "after", done, "points")
    t0 = time.time()
    n0 = done
    while True:
        tr = time.time()
        points, nxt = main.scroll(args.main_collection, limit=args.batch, offset=offset,
                                  with_payload=list(POOLED_FIELDS), with_vectors=list(POOLED_VECTORS))
        tw = time.time()
        if points:
            pooled.upsert(args.pooled_collection, points=[project(p) for p in points], wait=True)
        te = time.time()
        done += len(points)
        offset = nxt
        if args.state:
            tmp = args.state + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"offset": offset, "done": done}, f)
            os.replace(tmp, args.state)
        rate = (done - n0) / max(te - t0, 1e-9)
        log(f"done={done} batch={len(points)} read={tw - tr:.2f}s write={te - tw:.2f}s "
            f"rate={rate:.0f} pts/s")
        if nxt is None:
            log("end of collection")
            break
        if args.limit and done - n0 >= args.limit:
            log(f"limit reached: {done - n0} points in {te - t0:.0f} s")
            break
    total = main.count(args.main_collection, exact=False).count
    rate = (done - n0) / max(time.time() - t0, 1e-9)
    log(f"rate {rate:.0f} pts/s; about {total} points in the main collection; "
        f"ETA for the rest: {(total - done) / max(rate, 1e-9) / 3600:.1f} h")


def _uuid_int(pid):
    """Qdrant orders numeric ids before UUIDs, and UUIDs as 128-bit numbers."""
    return -1 if isinstance(pid, int) else uuid.UUID(str(pid)).int


def _range_worker(i, n, bounds, a):
    """One id range, in its own process (the client decodes vectors in Python: one
    process per range scales with cores; threads share the GIL and stay at one core)."""
    ro_key = os.environ["QDRANT_READ_ONLY_API_KEY"]
    rw_key = os.environ["QDRANT_API_KEY"]
    main = client(a["main_host"], a["main_rest_port"], a["main_grpc_port"], ro_key)
    pooled = client(a["pooled_host"], a["pooled_rest_port"], a["pooled_grpc_port"], rw_key)
    end = None if bounds[i + 1] is None else uuid.UUID(bounds[i + 1]).int
    sfile = f"{a['state']}.{i}" if a["state"] else None
    st = {"workers": n, "offset": bounds[i], "done": 0, "finished": False}
    if sfile and os.path.exists(sfile):
        with open(sfile) as f:
            st = json.load(f)
        if st.get("workers") != n:
            raise SystemExit(f"{sfile} was written with workers={st.get('workers')}, not {n}")
    if st["finished"]:
        return 0
    offset, mine, batches, t0 = st["offset"], 0, 0, time.time()
    per_limit = (a["limit"] + n - 1) // n if a["limit"] else 0
    while True:
        points, nxt = main.scroll(a["main_collection"], limit=a["batch"], offset=offset,
                                  with_payload=list(POOLED_FIELDS), with_vectors=list(POOLED_VECTORS))
        inside = [p for p in points if end is None or _uuid_int(p.id) < end]
        if inside:
            pooled.upsert(a["pooled_collection"], points=[project(p) for p in inside], wait=True)
        finished = (nxt is None or len(inside) < len(points)
                    or (end is not None and _uuid_int(nxt) >= end))
        offset = nxt
        mine += len(inside)
        batches += 1
        st = {"workers": n, "offset": offset, "done": st["done"] + len(inside), "finished": finished}
        if sfile:
            with open(sfile + ".tmp", "w") as f:
                json.dump(st, f)
            os.replace(sfile + ".tmp", sfile)
        if batches % 20 == 0 or finished:
            log(f"range {i}: done={st['done']}{' FINISHED' if finished else ''} "
                f"({mine / max(time.time() - t0, 1e-9):.0f} pts/s in this process)")
        if finished or (per_limit and mine >= per_limit):
            return mine


def copy_sharded(args, make_main):
    """--workers N: split the UUID id space into N equal ranges; one PROCESS per range.

    Each process scrolls its range from its start id (a range start need not be a
    point id) and stops at the next range start. State: one resume file per range,
    <state>.<i>; a file written with another N is refused.
    """
    from concurrent.futures import ProcessPoolExecutor
    n = args.workers
    bounds = [None] + [str(uuid.UUID(int=(i << 128) // n)) for i in range(1, n)] + [None]
    a = {k: getattr(args, k) for k in ("main_host", "main_rest_port", "main_grpc_port", "pooled_host",
                                       "pooled_rest_port", "pooled_grpc_port", "main_collection",
                                       "pooled_collection", "batch", "limit", "state")}
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=n) as ex:
        copied = sum(f.result() for f in [ex.submit(_range_worker, i, n, bounds, a) for i in range(n)])
    el = time.time() - t0
    rate = copied / max(el, 1e-9)
    done = 0
    for i in range(n):
        sfile = f"{args.state}.{i}" if args.state else None
        if sfile and os.path.exists(sfile):
            with open(sfile) as f:
                done += json.load(f)["done"]
    total = make_main().count(args.main_collection, exact=False).count
    log(f"{copied} points in {el:.0f} s = {rate:.0f} pts/s with {n} processes; {done} copied in all; "
        f"about {total} points in the main collection; ETA for the rest: "
        f"{max(total - done, 0) / max(rate, 1e-9) / 3600:.2f} h")


def verify(args, main, pooled):
    a = main.count(args.main_collection, exact=True).count
    b = pooled.count(args.pooled_collection, exact=True).count
    log(f"exact counts: main {a}, pooled {b}, {'EQUAL' if a == b else 'DIFFERENT'}")
    # A sample: random scroll windows of the main collection, compared point by point.
    rng = random.Random(args.seed)
    checked = bad = 0
    offset = None
    while checked < args.sample:
        skip = rng.randint(0, 50)
        for _ in range(skip):
            _, offset = main.scroll(args.main_collection, limit=args.batch, offset=offset,
                                    with_payload=False, with_vectors=False)
            if offset is None:
                break
        pts, offset = main.scroll(args.main_collection, limit=min(64, args.sample - checked),
                                  offset=offset, with_payload=list(POOLED_FIELDS),
                                  with_vectors=list(POOLED_VECTORS))
        got = {p.id: p for p in pooled.retrieve(args.pooled_collection, ids=[p.id for p in pts],
                                                with_payload=True, with_vectors=True)}
        for p in pts:
            q = got.get(p.id)
            checked += 1
            if q is None or any(p.vector[v] != q.vector[v] for v in POOLED_VECTORS) \
                    or any((p.payload or {}).get(f) != (q.payload or {}).get(f) for f in POOLED_FIELDS):
                bad += 1
                log("MISMATCH", p.id)
        # offset None = the end: the next window starts again at the beginning.
    log(f"sample: {checked} points checked, {bad} mismatches")
    return 0 if a == b and bad == 0 else 1


def main_():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kb", required=True)
    ap.add_argument("--main-host", default="127.0.0.1")
    ap.add_argument("--main-rest-port", type=int, default=6333)
    ap.add_argument("--main-grpc-port", type=int, default=6334)
    ap.add_argument("--pooled-host", default="127.0.0.1")
    ap.add_argument("--pooled-rest-port", type=int, default=6335)
    ap.add_argument("--pooled-grpc-port", type=int, default=6336)
    ap.add_argument("--batch", type=int, default=128)
    sub = ap.add_subparsers(dest="mode", required=True)
    sub.add_parser("create")
    c = sub.add_parser("copy")
    c.add_argument("--limit", type=int, default=0, help="stop after N points (0 = all)")
    c.add_argument("--state", help="resume file (next scroll offset); with --workers N: <state>.<i> per id range")
    c.add_argument("--workers", type=int, default=1,
                   help="N processes over N equal UUID ranges (1 = one sequential stream)")
    v = sub.add_parser("verify")
    v.add_argument("--sample", type=int, default=1000)
    v.add_argument("--seed", type=int, default=20261216)
    args = ap.parse_args()
    args.main_collection = f"{args.kb}_pages"
    args.pooled_collection = f"{args.kb}_pages_pooled"

    ro_key = os.environ.get("QDRANT_READ_ONLY_API_KEY", "")
    rw_key = os.environ.get("QDRANT_API_KEY", "")
    if not ro_key or not rw_key:
        sys.exit("set QDRANT_READ_ONLY_API_KEY (main, read) and QDRANT_API_KEY (pooled, write)")
    if args.mode == "create":
        create(args, rw_key)
        return 0
    main = client(args.main_host, args.main_rest_port, args.main_grpc_port, ro_key)
    pooled = client(args.pooled_host, args.pooled_rest_port, args.pooled_grpc_port, rw_key)
    if args.mode == "copy":
        if args.workers > 1:
            copy_sharded(args, lambda: client(args.main_host, args.main_rest_port, args.main_grpc_port, ro_key))
        else:
            copy(args, main, pooled)
        return 0
    return verify(args, main, pooled)


if __name__ == "__main__":
    sys.exit(main_())
