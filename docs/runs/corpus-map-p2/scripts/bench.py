#!/usr/bin/env python3
"""P2 LAN test run client (corpus map P2 gate). One client, sequential. READ ONLY.

Talks only to server-search at 127.0.0.1:8085. Writes only under ~/p2-lan/.
Steps:
  1. route list: every path outside the contract must be 404 with no body
  2. the 50 benchmark queries (recall/queries.txt), one at a time
  3. overlay on the top 3 hit pages with a page image, per query (calibration data;
     the server runs with scale 0.0-1.2, so value u > 0 decodes to (u-1)/254*1.2)
  4. page route: PNG, width, ETag = SHA-256, 304 on If-None-Match
  5. map: a SYNTHETIC lookup "t0" (not a real map; ~/p2-lan/map, never /tank/map) for
     the hit pages of 5 queries; wait for the swap; search again: map + map_generation set
Output: ~/p2-lan/out/results.json and the summary on stdout.
"""
import hashlib, json, os, random, statistics, struct, time, urllib.error, urllib.request, uuid

B = "http://127.0.0.1:8085"
HOME = os.path.expanduser("~/p2-lan")
OUT = f"{HOME}/out"
QUERIES = "/srv/pdf-corpus/ingest/recall/queries.txt"
SCALE_MIN, SCALE_MAX = 0.0, 1.2
NS = uuid.UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8")   # UuidV5 namespace in core


def uuid7():
    ms = int(time.time() * 1000)
    r = random.getrandbits(74)
    v = (ms << 80) | (0x7 << 76) | ((r >> 62) << 64) | (0b10 << 62) | (r & ((1 << 62) - 1))
    return str(uuid.UUID(int=v))


def call(method, path, body=None, headers=None, timeout=180):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"} if data else {}
    h.update(headers or {})
    req = urllib.request.Request(B + path, data=data, method=method, headers=h)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read(), time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read(), time.time() - t0


def wait_up():
    for _ in range(180):
        try:
            call("GET", "/healthz", timeout=10)
            return True
        except Exception:
            time.sleep(1)
    return False


def page_point_id(doc, page):
    return uuid.uuid5(NS, f"{doc}:page:{page}")


def write_lookup(root, gen, entries):
    """lookup.bin v1 (plan §4.2): sorted by key bytes; x, y = round(65535 * v)."""
    entries = sorted(entries, key=lambda e: e[0].bytes)
    buf = bytearray(b"CMLK" + struct.pack("<HH", 1, 22) + gen.encode().ljust(16, b"\0")
                    + struct.pack("<Q", len(entries)))
    for key, x, y, topic in entries:
        buf += key.bytes + struct.pack("<HHH", round(65535 * x), round(65535 * y), topic)
    d = f"{root}/{gen}"
    os.makedirs(d, exist_ok=True)
    with open(f"{d}/lookup.bin", "wb") as f:
        f.write(buf)
    with open(f"{root}/current.tmp", "w") as f:
        f.write(gen + "\n")
    os.replace(f"{root}/current.tmp", f"{root}/current")     # atomic, like the operator


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))] if xs else None


def main():
    os.makedirs(OUT, exist_ok=True)
    res = {"routes": [], "searches": [], "overlays": [], "page": {}, "map": {}}
    assert wait_up(), "server-search did not start"
    st, _, body, dt = call("GET", "/healthz", timeout=30)
    res["health"] = {"status": st, "body": json.loads(body), "s": round(dt, 2)}
    print("healthz", st, body.decode()[:300], flush=True)

    # 1. route list
    for m, p in [("GET", "/q/openapi"), ("GET", "/q/swagger-ui"), ("GET", "/q/health"), ("GET", "/q/dev"),
                 ("POST", "/mcp"), ("GET", "/mcp/sse"), ("POST", "/ingest/directory"), ("POST", "/ingest/upload"),
                 ("GET", "/ingest/jobs"), ("GET", "/kb"), ("DELETE", "/kb/dtic_archive"),
                 ("DELETE", "/ingest/document?doc_id=x"), ("GET", "/nope"), ("GET", "/v1/search")]:
        st, _, b, _ = call(m, p)
        res["routes"].append({"method": m, "path": p, "status": st, "body_bytes": len(b)})
    print("routes", [(r["method"], r["path"], r["status"], r["body_bytes"]) for r in res["routes"]], flush=True)

    # 2 + 3. queries and overlays
    queries = [q.strip() for q in open(QUERIES) if q.strip()]
    for i, q in enumerate(queries, 1):
        rid = uuid7()
        st, _, b, dt = call("POST", "/v1/search", {"request_id": rid, "query": q, "top_k": 5})
        r = json.loads(b) if b else {}
        hits = r.get("hits", [])
        rec = {"i": i, "query": q, "status": st, "s": round(dt, 2), "mode": r.get("mode"),
               "warnings": r.get("warnings"), "timings": r.get("timings"), "map_generation": r.get("map_generation"),
               "visual_rows": ((r.get("internal") or {}).get("embedding") or {}).get("visual", {}) and
                              r["internal"]["embedding"]["visual"]["rows"],
               "hits": [{k: h.get(k) for k in ("rank", "doc_id", "accession", "page", "page_start", "page_end",
                                                "confidence", "page_image", "map")} for h in hits],
               "error": r.get("error")}
        res["searches"].append(rec)
        print(f"q{i:02d} {st} {dt:5.1f}s mode={rec['mode']} rows={rec['visual_rows']} hits={len(hits)} "
              f"pages={[h['page'] for h in hits]} img={[h['page_image'] is not None for h in hits]}", flush=True)
        for h in [h for h in hits if h.get("page_image")][:3]:
            st, _, ob, odt = call("GET", f"/v1/overlay/{rid}/{h['doc_id']}/{h['page']}")
            o = json.loads(ob) if ob else {}
            ov = {"q": i, "rank": h["rank"], "doc_id": h["doc_id"], "page": h["page"], "status": st,
                  "s": round(odt, 2), "error": o.get("error")}
            if st == 200:
                import base64
                vals = base64.b64decode(o["values"])
                scores = [SCALE_MIN + (u - 1) / 254 * (SCALE_MAX - SCALE_MIN) for u in vals if u > 0]
                ov.update({"h": o["h"], "w": o["w"], "squares": len(vals), "colored": len(scores),
                           "p50": pct(scores, 50), "p90": pct(scores, 90), "p99": pct(scores, 99),
                           "max": max(scores) if scores else None})
            res["overlays"].append(ov)
        # change A on real data: a page that is not a hit page of this request
        if i == 1 and hits:
            h = hits[0]
            other = h["page"] + 1000
            st, _, ob, _ = call("GET", f"/v1/overlay/{rid}/{h['doc_id']}/{other}")
            res["changeA"] = {"status": st, "body": ob.decode()[:200]}

    # 4. page route
    img_hit = next((h for s in res["searches"] for h in s["hits"] if h.get("page_image")), None)
    if img_hit:
        p = f"/v1/page/{img_hit['doc_id']}/{img_hit['page']}?w=512"
        st, hd, b, dt = call("GET", p)
        etag = hd.get("ETag") or hd.get("Etag")
        width = struct.unpack(">I", b[16:20])[0] if b[:8] == b"\x89PNG\r\n\x1a\n" else None
        st2, _, b2, _ = call("GET", p, headers={"If-None-Match": etag or ""})
        res["page"] = {"status": st, "s": round(dt, 2), "bytes": len(b), "png_width": width,
                       "etag_ok": etag == '"' + hashlib.sha256(b).hexdigest() + '"', "status_304": st2,
                       "body_304": len(b2)}
    print("page", res["page"], flush=True)

    # 5. map with a SYNTHETIC lookup t0
    first5 = res["searches"][:5]
    pages = {(h["doc_id"], h["page"]) for s in first5 for h in s["hits"]}
    keep = sorted(pages)[: max(1, len(pages) - 2)]          # leave 2 pages out: they must be "not on map"
    write_lookup(f"{HOME}/map", "t0", [(page_point_id(d, p), random.random(), random.random(), n % 1000)
                                       for n, (d, p) in enumerate(keep)])
    for _ in range(90):
        st, _, b, _ = call("GET", "/healthz", timeout=30)
        if json.loads(b).get("map_generation") == "t0":
            break
        time.sleep(2)
    on, off, gens = 0, 0, set()
    keep_set = set(keep)
    mismatch = 0
    for s in first5:
        st, _, b, _ = call("POST", "/v1/search", {"request_id": uuid7(), "query": s["query"], "top_k": 5})
        r = json.loads(b)
        gens.add(r.get("map_generation"))
        for h in r["hits"]:
            inside = (h["doc_id"], h["page"]) in keep_set
            on += h["map"] is not None
            off += h["map"] is None
            mismatch += inside != (h["map"] is not None)
    res["map"] = {"synthetic_generation": "t0", "pages_in_lookup": len(keep), "map_generations": sorted(map(str, gens)),
                  "hits_on_map": on, "hits_not_on_map": off, "mismatches": mismatch}
    print("map", res["map"], flush=True)

    # calibration summary
    ok = [o for o in res["overlays"] if o["status"] == 200 and o.get("colored")]
    res["calibration"] = {
        "overlays_ok": len(ok), "overlays_total": len(res["overlays"]),
        "page_p50_median": statistics.median(o["p50"] for o in ok) if ok else None,
        "page_p90_median": statistics.median(o["p90"] for o in ok) if ok else None,
        "page_max_p05": pct([o["max"] for o in ok], 5), "page_max_p50": pct([o["max"] for o in ok], 50),
        "page_max_p95": pct([o["max"] for o in ok], 95), "page_max_max": max((o["max"] for o in ok), default=None),
        "overlay_s_p50": pct([o["s"] for o in res["overlays"]], 50),
        "overlay_s_p95": pct([o["s"] for o in res["overlays"]], 95),
    }
    ss = [s["s"] for s in res["searches"]]
    res["search_summary"] = {"n": len(ss), "ok": sum(s["status"] == 200 for s in res["searches"]),
                             "s_p50": pct(ss, 50), "s_p95": pct(ss, 95),
                             "modes": sorted({str(s["mode"]) for s in res["searches"]}),
                             "hits_with_page_image": sum(h["page_image"] is not None for s in res["searches"] for h in s["hits"]),
                             "hits_total": sum(len(s["hits"]) for s in res["searches"]),
                             "hit_page_differs_from_page_start": sum(h["page"] != h["page_start"] for s in res["searches"] for h in s["hits"])}
    print("calibration", json.dumps(res["calibration"]), flush=True)
    print("search", json.dumps(res["search_summary"]), flush=True)
    print("changeA", res.get("changeA"), flush=True)
    with open(f"{OUT}/results.json", "w") as f:
        json.dump(res, f, indent=1)


if __name__ == "__main__":
    main()
