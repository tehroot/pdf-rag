"""TF: for the queries where Xt and S differ, show the scores (read only)."""
import json
from t2_common import DST_C, DST_REST
from t3_bench import QUERIES, k1, k2
from t4_bench import k3
from tf_bench import RS2, NORS, post
qs = json.load(open(QUERIES))
U = f"{DST_REST}/collections/{DST_C}/points/query?timeout=600"
for i, q in enumerate(qs):
    v = q["vectors"]
    s = post(U, k2(v, RS2))["points"]
    res = post(f"{DST_REST}/collections/{DST_C}/points/query/batch?timeout=600",
               {"searches": [k1(v, "pooled_rows", RS2), k1(v, "pooled_cols", RS2)]})
    cand = list(dict.fromkeys(p["id"] for r in res for p in r["points"]))
    x = post(U, k3(v, cand, NORS))["points"]
    if [p["id"] for p in s] != [p["id"] for p in x]:
        print(i, "S :", [(p["id"][:8], round(p["score"], 4)) for p in s[:4]])
        print(i, "Xt:", [(p["id"][:8], round(p["score"], 4)) for p in x[:4]])
        print(i, "same id set:", set(p["id"] for p in s) == set(p["id"] for p in x))
