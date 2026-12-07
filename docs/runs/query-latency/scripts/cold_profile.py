#!/usr/bin/env python3
"""Cold-query profile on vector-store (production, read only).

Repeats the 2026-11-01 measurement (public-search-v1.md section 1: a new
query took 12-18 s end to end) and splits the time into stages. Nothing
is written to Qdrant or to the stack. Only queries are sent.

  python3 cold_profile.py OUT.jsonl

Part A, end to end. For each query of SET_A: one MCP `search_documents`
call (dtic_archive, top_k 5, server defaults: auto -> fusion, rrf), then
the same call again (the warm repeat).

Part B, stages. For each query of SET_B (other queries, so the data is
cold for B too), in the order that the service uses:
  1. ColPali query embed      POST :8090/embed_query
  2. text query embed         POST :8081/v1/embeddings (bge-small)
  3. text search, cold        POST :6333 /points/query on dtic_archive, limit 20
  4. visual search, cold      POST :6333 /points/query on dtic_archive_pages,
                              the service shape (query-path.md 4.3):
                              2 prefetches x 100, hnsw_ef 128, int8
                              rescore with oversampling 2.0; rerank on
                              `original`, limit 10, rescore false
  5. visual search, warm      the same request again

For each call the script records the wall time, Qdrant's own `time`
field, the bytes read from the 4 tank disks (the mirrors) and from the
3 L2ARC NVMe devices (/proc/diskstats), and the ARC and L2ARC hit
counters (/proc/spl/kstat/zfs/arcstats). The queries are new: none is
in recall/queries.txt.
"""
import json
import sys
import time
import urllib.request

KB = "dtic_archive"
MCP = "http://127.0.0.1:8080/mcp"
QD = "http://127.0.0.1:6333"
SIDECAR = "http://127.0.0.1:8090"
LLAMA = "http://127.0.0.1:8081"
HDD = {"sdd", "sde", "sdb"}                        # tank: mirror-0 (bay 9 disk dead since 2026-12-03), mirror-1
L2 = {"nvme2n1", "nvme1n1", "nvme3n1"}             # tank cache devices

SET_A = [
    # 2026-12-03: replaced "corrosion fatigue of aluminum alloys in naval
    # aircraft structures"; it ran once at 12:2x in a failed first run.
    "hydrogen embrittlement of high strength steel fasteners",
    "acoustic signature reduction for diesel electric submarines",
    "human factors evaluation of night vision goggle displays",
    "thermal protection system ablation during ballistic reentry",
    "logistics planning model for ammunition resupply in desert operations",
    "radar cross section measurement of a scale model aircraft",
]
SET_B = [
    "helicopter rotor blade vibration damping with elastomeric bearings",
    "propellant grain cracking under low temperature storage",
    "frequency hopping spread spectrum jamming resistance analysis",
    "wound ballistics of small caliber projectiles in gelatin",
    "ice accretion on wing leading edges in icing tunnel tests",
    "personnel selection test validity for air traffic controllers",
]


def post(url, body, headers=None, timeout=300):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, json.dumps(body).encode(), h, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.headers, r.read()


def io_now():
    rd = {}
    for line in open("/proc/diskstats"):
        f = line.split()
        if f[2] in HDD or f[2] in L2:
            rd[f[2]] = int(f[5]) * 512                  # sectors read
    arc = {}
    for line in open("/proc/spl/kstat/zfs/arcstats").readlines()[2:]:
        k, _, v = line.split()
        if k in ("hits", "misses", "l2_hits", "l2_misses", "size", "l2_size"):
            arc[k] = int(v)
    return rd, arc


def io_delta(a, b):
    (rd0, arc0), (rd1, arc1) = a, b
    return {"hdd_read_mb": round(sum(rd1[d] - rd0[d] for d in HDD) / 1e6, 1),
            "l2arc_read_mb": round(sum(rd1[d] - rd0[d] for d in L2) / 1e6, 1),
            "arc_hits": arc1["hits"] - arc0["hits"], "arc_misses": arc1["misses"] - arc0["misses"],
            "l2_hits": arc1["l2_hits"] - arc0["l2_hits"], "l2_misses": arc1["l2_misses"] - arc0["l2_misses"]}


def timed(fn):
    s = io_now()
    t = time.perf_counter()
    out = fn()
    wall = round(time.perf_counter() - t, 3)
    return out, wall, io_delta(s, io_now())


# --- MCP over Streamable HTTP --------------------------------------------
class Mcp:
    def __init__(self):
        self.sid = None
        self.n = 0
        hd, body = self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                           "clientInfo": {"name": "cold-profile", "version": "1"}})
        self.sid = hd.get("Mcp-Session-Id")
        post(MCP, {"jsonrpc": "2.0", "method": "notifications/initialized"}, self.hdr())

    def hdr(self):
        h = {"Accept": "application/json, text/event-stream"}
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        return h

    def rpc(self, method, params):
        self.n += 1
        hd, raw = post(MCP, {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}, self.hdr())
        text = raw.decode()
        if "text/event-stream" in hd.get("Content-Type", ""):
            text = [l[5:].strip() for l in text.splitlines() if l.startswith("data:")][-1]
        return hd, json.loads(text)

    def search(self, q):
        _, r = self.rpc("tools/call", {"name": "search_documents",
                                       "arguments": {"kb_name": KB, "query": q, "top_k": 5}})
        res = r.get("result", {})
        if "error" in r or res.get("isError"):
            raise SystemExit(f"search_documents failed: {json.dumps(r)[:1000]}")
        return res


def visual_body(v):
    pf = {"hnsw_ef": 128, "quantization": {"rescore": True, "oversampling": 2.0}}
    return {"prefetch": [{"query": v, "using": "pooled_rows", "limit": 100, "params": pf},
                         {"query": v, "using": "pooled_cols", "limit": 100, "params": pf}],
            "query": v, "using": "original", "limit": 10,
            "params": {"quantization": {"rescore": False}}, "with_payload": True}


def qd(coll, body):
    _, raw = post(f"{QD}/collections/{coll}/points/query", body)
    r = json.loads(raw)
    return r["time"], len(r["result"]["points"])


def main(out_path):
    out = open(out_path, "a")

    def rec(d):
        d["at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        out.write(json.dumps(d) + "\n")
        out.flush()
        print(json.dumps(d), flush=True)

    rec({"event": "start", "arc": io_now()[1],
         "meminfo": {l.split(":")[0]: l.split()[1] for l in open("/proc/meminfo")
                     if l.split(":")[0] in ("MemFree", "Cached", "MemAvailable", "SwapFree")}})

    m = Mcp()
    for q in SET_A:
        for kind in ("cold", "warm"):
            _, wall, io = timed(lambda: m.search(q))
            rec({"part": "A", "kind": kind, "query": q, "wall_s": wall, **io})

    for q in SET_B:
        (_, raw), wall, io = timed(lambda: post(f"{SIDECAR}/embed_query", {"query": q}))
        v = json.loads(raw)["vectors"]
        rec({"part": "B", "stage": "1 colpali embed", "query": q, "wall_s": wall, "rows": len(v), **io})

        (_, raw), wall, io = timed(lambda: post(f"{LLAMA}/v1/embeddings",
                                                {"model": "bge-small-en-v1.5", "input": [q]}))
        t = json.loads(raw)["data"][0]["embedding"]
        rec({"part": "B", "stage": "2 text embed", "query": q, "wall_s": wall, **io})

        (qt, n), wall, io = timed(lambda: qd(KB, {"query": t, "limit": 20, "with_payload": True}))
        rec({"part": "B", "stage": "3 text search cold", "query": q, "wall_s": wall, "qdrant_s": qt, "hits": n, **io})

        for stage in ("4 visual search cold", "5 visual search warm"):
            (qt, n), wall, io = timed(lambda: qd(f"{KB}_pages", visual_body(v)))
            rec({"part": "B", "stage": stage, "query": q, "wall_s": wall, "qdrant_s": qt, "hits": n, **io})

    rec({"event": "end", "arc": io_now()[1]})


if __name__ == "__main__":
    main(sys.argv[1])
