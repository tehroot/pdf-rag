#!/usr/bin/env python3
"""T4 document-level agreement (added 2026-12-04 after T4).

Maps every page id in the T4 results to its doc_id (t4_page_docs-2026-12-04.json,
read from tq50k with a read-only POST /points), then compares the ordered list
of distinct documents of each config with the f32 truth (G2 for K3, R for K2)."""
import json,gzip,statistics as st,sys
# Run from docs/runs/turboquant-vnni/logs. Only reads local files.
P=json.load(open('t4_page_docs-2026-12-04.json'))
g2=json.load(open('t4_g2-2026-12-04.json')); Q=list(g2)
R=json.load(open('t3_reference-2026-12-03.json'))
raw=[json.loads(l) for l in gzip.open('t4_raw-2026-12-04.jsonl.gz')]
# duplicate documents: pages with an equal f32 score in G2 but a different doc_id, or the same filename
par={}
def f(x):
    while par.get(x,x)!=x: x=par[x]
    return x
def u(a,b): par[f(a)]=f(b)
for q in Q:
    seen={}
    for i,s in g2[q]:
        d=P[i]['doc_id']
        if s in seen and seen[s]!=d: u(d,seen[s])
        seen.setdefault(s,d)
byname={}
for v in P.values():
    if v['filename'] in byname and byname[v['filename']]!=v['doc_id']: u(v['doc_id'],byname[v['filename']])
    byname.setdefault(v['filename'],v['doc_id'])
ndup=len({d for d in {v['doc_id'] for v in P.values()} if f(d)!=d or any(f(x)==d and x!=d for x in par)})
def docs(ids,canon,k=10):
    out=[]
    for i in ids[:k]:
        d=P[i]['doc_id']; d=f(d) if canon else d
        if d not in out: out.append(d)
    return out
def meas(res,truth,canon):
    t1p,t1d,inT3,ov,ov3=[],[],[],[],[]
    for got,tr in zip(res,truth):
        a=docs(got,canon); b=docs(tr,canon)
        t1p.append(got[0]==tr[0]); t1d.append(a[0]==b[0]); inT3.append(a[0] in b[:3])
        ov.append(len(set(a)&set(b))/len(b)); ov3.append(len(set(a[:3])&set(b[:3]))/min(3,len(b)))
    m=lambda x: round(st.mean(x),3)
    return m(t1p),m(t1d),m(inT3),m(ov3),m(ov)
gt=[[i for i,_ in g2[q]] for q in Q]; rt=[R[q] for q in Q]
print('duplicate doc groups (equal f32 page score or same filename):', ndup, 'docs involved')
print('truth top-10 pages -> distinct docs: G2 mean', round(st.mean(len(docs(t,False)) for t in gt),2), ' R mean', round(st.mean(len(docs(t,False)) for t in rt),2))
print('\nconfig | kind | page top-1 | doc top-1 | doc top-1 in truth top-3 docs | top-3 docs overlap | top-10 docs overlap   [raw doc_id]  || same with duplicates merged')
for r in raw:
    if r['variant'] not in ('nors','rs2') : continue
    res=[[i for i,_ in x] for x in r['res']]
    tr=gt if r['kind']=='K3' else rt
    print(r['label'],r['variant'],r['kind'],meas(res,tr,False),'||',meas(res,tr,True))
