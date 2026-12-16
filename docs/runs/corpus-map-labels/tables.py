"""Markdown tables for the run doc, and topics-g1.tsv.
Inputs: cls.json (classify.py), final.json (final.py), textcov.json (textcov.py),
samples.json (sample.py), texts.jsonl (chunk text of the sample pages)."""
import json

c = json.load(open("cls.json"))
fin = {int(k): v for k, v in json.load(open("final.json")).items()}
tc = json.load(open("textcov.json"))
s = json.load(open("samples.json"))
N = 934834
tx = {}
for line in open("texts.jsonl"):
    try:
        r = json.loads(line)
    except ValueError:
        continue
    if "text" in r:
        tx[(r["doc"], r["page"])] = r["text"]


def term_md(terms, classes):
    return " ".join(f"**{t}**" if k not in ("subject", "filler") else t for t, k in zip(terms, classes))


out = ["| Region | Label (top 10 terms; **bold** = page-type term) | Pages | % of pages | "
       "Label rule (A) | Page-type topics (B) | Low-text pages (C) | Final class | Final category |",
       "|---:|---|---:|---:|---|---:|---:|---|---|"]
for r in c["regions"]:
    f = fin[r["id"]]
    kind = f"**{f['kind']}**" if f["kind"] == "page-type" else f["kind"]
    out.append(f"| {r['id']} | {term_md(r['terms'], r['classes'])} | {r['size']:,} | "
               f"{100*r['size']/N:.2f} | {r['kind']} ({r['n_type_terms']}) | "
               f"{100*f['pt_topics']:.0f} % | {100*f['low_text']:.0f} % | {kind} | {f['category'] or '-'} |")
open("t_regions.md", "w").write("\n".join(out) + "\n")

out = ["| Region (final category) | File | Page | Topic | Start of the first chunk that starts on the page |",
       "|---|---|---:|---:|---|"]
for rid, v in s.items():
    f = fin[int(rid)]
    if f["kind"] != "page-type":
        continue
    for p in v:
        t = " ".join(tx.get((p["doc"], p["page"]), "").split())
        t = (t[:90] + " …") if len(t) > 90 else t
        t = (t.replace("|", "\\|").replace("*", "\\*").replace("_", "\\_").replace("`", "'")
             or "(no chunk starts on this page)")
        out.append(f"| {rid} ({f['category']}) | {p['file']} | {p['page']} | {p['topic']} | {t} |")
open("t_samples.md", "w").write("\n".join(out) + "\n")

with open("topics-g1.tsv", "w") as fh:
    fh.write("topic\tregion\tpages\tclass\tcategory\tpage_type_terms\tlow_text_pct\tterms\n")
    for t, x in zip(c["topics"], tc["topics"]):
        fh.write(f"{t['id']}\t{t['region']}\t{t['size']}\t{t['kind']}\t{t['category']}\t"
                 f"{t['n_type_terms']}\t{100*x['under_200']/x['pages']:.0f}\t{' '.join(t['terms'])}\n")
