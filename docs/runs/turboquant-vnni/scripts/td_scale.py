#!/usr/bin/env python3
"""TD: closed-loop scaling load on tq50k (qdrant-tq). Only reads.

  td_scale.py LABEL KIND CLIENTS [WARM MEAS]

KIND    K3 (the rerank of C, `nors`) or K2 (the service shape, P0 rs2
        prefetch, `nors` rerank). The bodies are the same as in t4_bench.py.
CLIENTS the number of clients. Each client is a closed loop: send a query,
        wait for the answer, send the next query. Each client has its own
        keep-alive connection. Clients run as threads, at most 4 in one
        process (the Python GIL), so 96 clients = 24 processes.
WARM    seconds that are not counted (default 10).
MEAS    the measure window in seconds after WARM (default 30). A request
        counts if it ends in the window.

The clients rotate through the 50 test queries; each client starts at a
different query. Unlike t4_bench.py (batches of 50 queries, so the
clients go idle at the end of each batch), the load stays constant.

Prints one line and appends one JSON record to td_results.jsonl:
q/s, p50/p90/p99/max latency, errors, and the CPU time of the client
processes (the clients run on the same host and take CPU from Qdrant).
"""
import http.client
import json
import math
import multiprocessing as mp
import os
import statistics as st
import sys
import threading
import time
from urllib.parse import urlsplit

from t2_common import DST_C, DST_REST, HOME, log
from t3_bench import QUERIES, k2
from t4_bench import C_FILE, PREFETCH, k3, variant

RES = os.path.join(HOME, "td_results.jsonl")
PER_PROC = 4
HOST = urlsplit(DST_REST).hostname
PORT = urlsplit(DST_REST).port
PATH = f"/collections/{DST_C}/points/query?timeout=600"
HDR = {"Content-Type": "application/json"}


def client(bodies, start, t0, t1, out, err):
    conn = http.client.HTTPConnection(HOST, PORT, timeout=620)
    i = start
    while time.time() < t1:
        body = bodies[i % len(bodies)]
        i += 1
        t = time.perf_counter()
        try:
            conn.request("POST", PATH, body, HDR)
            r = conn.getresponse()
            r.read()
            ok = r.status == 200
        except (OSError, http.client.HTTPException):
            conn.close()
            conn = http.client.HTTPConnection(HOST, PORT, timeout=620)
            ok = False
        lat = time.perf_counter() - t
        end = time.time()
        if t0 <= end < t1:
            (out if ok else err).append(lat)
    conn.close()


def proc(bodies, starts, t0, t1, q):
    outs = [[] for _ in starts]
    errs = [[] for _ in starts]
    th = [threading.Thread(target=client, args=(bodies, s, t0, t1, o, e))
          for s, o, e in zip(starts, outs, errs)]
    [t.start() for t in th]
    [t.join() for t in th]
    c = os.times()
    q.put(([x for o in outs for x in o], sum(len(e) for e in errs), c.user + c.system))


def main(label, kind, clients, warm, meas):
    qs = json.load(open(QUERIES))
    if kind == "K3":
        cand = json.load(open(C_FILE))
        bodies = [json.dumps(k3(q["vectors"], cand[q["query"]], variant("nors"))).encode() for q in qs]
    elif kind == "K2":
        bodies = [json.dumps(k2(q["vectors"], PREFETCH)).encode() for q in qs]
    else:
        raise SystemExit(__doc__)
    nproc = math.ceil(clients / PER_PROC)
    starts = [c * len(bodies) // clients for c in range(clients)]
    groups = [starts[p::nproc] for p in range(nproc)]
    t0 = time.time() + 1 + warm          # 1 s to start the processes
    t1 = t0 + meas
    ctx = mp.get_context("fork")
    q = ctx.Queue()
    ps = [ctx.Process(target=proc, args=(bodies, g, t0, t1, q)) for g in groups]
    [p.start() for p in ps]
    got = [q.get() for _ in ps]
    [p.join() for p in ps]
    lat = sorted(x for g in got for x in g[0])
    errors = sum(g[1] for g in got)
    cpu = sum(g[2] for g in got)
    pct = lambda p: round(lat[min(len(lat) - 1, int(p * len(lat)))], 4) if lat else None
    rec = {"label": label, "kind": kind, "variant": "nors", "clients": clients, "procs": nproc,
           "meas_s": meas, "n": len(lat), "qps": round(len(lat) / meas, 2),
           "p50_s": round(st.median(lat), 4) if lat else None, "p90_s": pct(0.90), "p99_s": pct(0.99),
           "max_s": round(lat[-1], 4) if lat else None, "errors": errors,
           "client_cpu_s": round(cpu, 1), "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    open(RES, "a").write(json.dumps(rec) + "\n")
    log(label, kind, f"{clients} clients", f"{rec['qps']} q/s, p50 {rec['p50_s']} s, p99 {rec['p99_s']} s,",
        f"errors {errors}, client CPU {round(cpu / (warm + meas), 2)} CPUs")


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) not in (3, 5):
        raise SystemExit(__doc__)
    w, m = (int(a[3]), int(a[4])) if len(a) == 5 else (10, 30)
    main(a[0], a[1], int(a[2]), w, m)
