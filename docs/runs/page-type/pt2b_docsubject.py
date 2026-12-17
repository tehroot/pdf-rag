"""Doc-subject labels: for each topic, c-TF-IDF over the subject-text pages of the documents
of its pages (weighted by the topic's pages per document). For page-type topics, where the
topic's own text names the type (code identifiers, citations), not the subject."""
import json, sys, uuid
import numpy as np, scipy.sparse as sp
from sklearn.feature_extraction.text import CountVectorizer
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import steps, pagetype as PT
N = 934834
docs = np.fromfile("doc.u128", np.uint8).reshape(N, 16); pg = np.fromfile("pageno.u32", "<u4").astype(np.int64)
prim = (np.load("final_field.npy") & 0xF).astype(int)
cl = np.load("cluster.npz"); topic = cl["topic"].astype(int); rot = cl["region_of_topic"].astype(int)
didx = {}; dcol = np.empty(N, np.int64)
for i in range(N): dcol[i] = didx.setdefault(docs[i].tobytes(), len(didx))
nd = len(didx)
code = dcol * (1 << 24) + pg; order = np.argsort(code); cs = code[order]
chunk_doc = []
def texts():
    with open("chunksg1/chunks.jsonl", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line); t = r.get("t") or ""
            try: di = didx.get(uuid.UUID(str(r.get("d"))).bytes)
            except ValueError: di = None
            p = r.get("p")
            if di is None or p is None or not t.strip(): continue
            j = np.searchsorted(cs, di * (1 << 24) + int(p))
            if j >= len(cs) or cs[j] != di * (1 << 24) + int(p): continue
            if prim[order[j]] != PT.P_SUBJECT: continue
            chunk_doc.append(di); yield t
cv = CountVectorizer(token_pattern=steps.TOKEN, lowercase=True, stop_words="english", min_df=5, max_df=0.5,
                     max_features=300_000, dtype=np.int32)
X = cv.fit_transform(texts()); vocab = cv.get_feature_names_out()
keep = np.array([not PT.is_page_type_term(w) for w in vocab]); X = X[:, np.flatnonzero(keep)]; vocab = vocab[keep]
cd = np.asarray(chunk_doc)
D = (sp.csr_matrix((np.ones(len(cd)), (cd, np.arange(len(cd)))), shape=(nd, len(cd))) @ X).tocsr()   # doc x V
rs = np.asarray(D.sum(axis=1)).ravel(); D = sp.diags(1.0 / np.maximum(rs, 1)) @ D                      # doc profile
W = sp.csr_matrix((np.ones(N), (topic, dcol)), shape=(967, nd))                                       # topic x doc page counts
T = (W @ D).tocsr()
top = steps.ctfidf_top(T, 10, vocab)
json.dump({"topics": [[w for w, _ in r] for r in top], "chunks_used": int(len(cd)), "vocab": int(len(vocab))},
          open("rung1/labels_docsubject.json", "w"), indent=1)
print("chunks used", len(cd), "vocab", len(vocab))
pick = json.load(open("pt2b_topic_pick.json"))
for i in pick: print(f"t{i:<4} {' '.join(top[i][j][0] for j in range(min(6, len(top[i]))))}")
