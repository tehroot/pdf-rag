"""PT1 (plan page-type-v1 §3.2): per-page text features of g1, read only.

Reads /tank/map/work/g1/export/{doc.u128,pageno.u32} and work/g1/chunks/chunks.jsonl.
Writes only to OUT (default ~/pt1): features.f32 (rows = export rows, cols = FEATURES),
vocab.txt (top 50,000 words), features.json (names, stats).
Run: PYTHONPATH=<dir of mapbuild/src> python pt1_features.py [OUT] [WORKERS]
"""
import json, os, sys, time, uuid
from collections import Counter
from multiprocessing import Pool
import numpy as np
from mapbuild import pagetype as PT

E = "/tank/map/work/g1/export/"
CH = "/tank/map/work/g1/chunks/chunks.jsonl"
OUT = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/pt1")
W = int(sys.argv[2]) if len(sys.argv) > 2 else 8
VOCAB_N, VOCAB_EVERY = 50_000, 10

docs = np.fromfile(E + "doc.u128", np.uint8).reshape(-1, 16)
pg = np.fromfile(E + "pageno.u32", "<u4")
N = len(pg)
DOC = {}
ROW = {}
for i in range(N):
    di = DOC.setdefault(docs[i].tobytes(), len(DOC))
    ROW[(di << 24) | int(pg[i])] = i
VOCAB = None


def ranges(path, n):
    size = os.path.getsize(path)
    cuts = [0]
    with open(path, "rb") as f:
        for k in range(1, n):
            f.seek(size * k // n)
            f.readline()
            cuts.append(f.tell())
    cuts.append(size)
    return list(zip(cuts[:-1], cuts[1:]))


def lines(rng):
    a, b = rng
    with open(CH, "rb") as f:
        f.seek(a)
        while f.tell() < b:
            line = f.readline()
            if not line:
                break
            yield line


def vocab_part(rng):
    c = Counter()
    for j, line in enumerate(lines(rng)):
        if j % VOCAB_EVERY == 0:
            c.update(PT.vocab_tokens(json.loads(line).get("t") or ""))
    return c.most_common(400_000)


def feat_part(rng):
    acc = np.zeros((N, len(PT.FEATURES)), np.float32)
    st = Counter()
    for line in lines(rng):
        r = json.loads(line)
        st["chunks"] += 1
        di = DOC.get(uuid.UUID(str(r.get("d"))).bytes)
        p = r.get("p")
        if di is None or p is None:
            st["unmatched"] += 1
            continue
        q = r.get("q") or p
        rows = [ROW.get((di << 24) | pp) for pp in range(int(p), int(q) + 1)]
        rows = [x for x in rows if x is not None]
        if not rows:
            st["no_row"] += 1
            continue
        v = np.asarray(PT.text_features(r.get("t") or "", VOCAB), np.float32) / len(rows)
        for x in rows:
            acc[x] += v
        st["spanning"] += len(rows) > 1
    return acc, dict(st)


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    t0 = time.time()
    rs = ranges(CH, W)
    with Pool(W) as pool:
        tot = Counter()
        for part in pool.map(vocab_part, rs):
            tot.update(dict(part))
    VOCAB = frozenset(w for w, _ in tot.most_common(VOCAB_N))
    with open(os.path.join(OUT, "vocab.txt"), "w") as f:
        f.write("\n".join(w for w, _ in tot.most_common(VOCAB_N)))
    t1 = time.time()
    print(f"vocab: {len(VOCAB)} words, {t1 - t0:.0f} s", flush=True)
    acc = np.zeros((N, len(PT.FEATURES)), np.float32)
    st = Counter()
    with Pool(W) as pool:          # forked after VOCAB is set
        for a, s in pool.imap_unordered(feat_part, rs):
            acc += a
            st.update(s)
    acc.tofile(os.path.join(OUT, "features.f32"))
    meta = {"rows": N, "features": PT.FEATURES, "page_type_version": PT.PAGE_TYPE_VERSION,
            "vocab": len(VOCAB), "vocab_every": VOCAB_EVERY, "stats": dict(st),
            "pages_with_chunks": int((acc[:, PT.F["chunks"]] > 0).sum()),
            "seconds_vocab": round(t1 - t0), "seconds_features": round(time.time() - t1),
            "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    json.dump(meta, open(os.path.join(OUT, "features.json"), "w"), indent=1)
    print(json.dumps(meta), flush=True)
