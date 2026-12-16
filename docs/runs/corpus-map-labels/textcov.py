import json, uuid, numpy as np
E = "/tank/map/work/g1/export/"
cl = np.load("/tank/map/work/g1/gpu/cluster.npz")
topic = cl["topic"].astype(np.int64); region = cl["region_of_topic"].astype(np.int64)[topic]
docs = np.fromfile(E + "doc.u128", np.uint8).reshape(-1, 16); pg = np.fromfile(E + "pageno.u32", "<u4").astype(np.int64)
idx = {}
dcol = np.empty(len(pg), np.int64)
for i, d in enumerate(docs):
    dcol[i] = idx.setdefault(d.tobytes(), len(idx))
code = dcol * (1 << 24) + pg
order = np.argsort(code); code_s = code[order]
chars = np.zeros(len(pg), np.int64)      # chars of chunks that START on the page
cover = np.zeros(len(pg), np.bool_)      # page inside [p, q] of any chunk
span = 0; n = 0; miss = 0
with open("/tank/map/work/g1/chunks/chunks.jsonl", encoding="utf-8") as f:
    for line in f:
        r = json.loads(line); n += 1
        di = idx.get(uuid.UUID(str(r["d"])).bytes)
        p = r.get("p"); q = r.get("q") or p
        if di is None or p is None:
            miss += 1; continue
        if q > p: span += 1
        for page in range(int(p), int(q) + 1):
            c = di * (1 << 24) + page
            j = np.searchsorted(code_s, c)
            if j < len(code_s) and code_s[j] == c:
                row = order[j]; cover[row] = True
                if page == p: chars[row] += len(r.get("t") or "")
def agg(lab, k):
    out = []
    for g in range(k):
        m = lab == g
        c = chars[m]
        out.append({"id": g, "pages": int(m.sum()), "no_text": int((~cover[m]).sum()),
                    "under_200": int((c < 200).sum()), "median_chars": float(np.median(c))})
    return out
print(json.dumps({"chunks": n, "chunks_spanning_pages": span, "chunks_unmatched": miss,
                  "pages": int(len(pg)), "no_text_pages": int((~cover).sum()),
                  "regions": agg(region, 40), "topics": agg(topic, 967)}))
