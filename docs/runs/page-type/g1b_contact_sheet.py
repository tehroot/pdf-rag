"""Local HTML contact sheet for the user's check of 50 labels (plan §3.5, D3). Not published."""
import json, random, html
S = {o["sid"]: o for o in json.load(open("g1b_sample.json"))}
L = {}
for b in range(4):
    for line in open(f"g1bimg/labels_gb{b}.jsonl"):
        if line.strip():
            r = json.loads(line); L[r["sid"]] = r
rnd = random.Random(1234)
unsure = [s for s in sorted(L) if L[s].get("unsure")]
rnd.shuffle(unsure)
pick = unsure[:25]
rest = [s for s in sorted(L) if s not in pick]
rnd.shuffle(rest)
pick += rest[:50 - len(pick)]
pick.sort()
TYPES = ["subject text", "forms", "front matter", "references", "code", "equations", "tables", "plots",
         "circuits / diagrams", "photos / figures", "blank", "mixed", "unreadable"]
opts = "".join(f"<option>{html.escape(t)}</option>" for t in TYPES)
cards = []
for s in pick:
    o, l = S[s], L[s]
    cards.append(f"""<div class="card"><a href="g1bimg/gb{int(s[1:])//50}/{s}.png" target="_blank"><img src="g1bimg/gb{int(s[1:])//50}/{s}.png" loading="lazy"></a>
<div class="meta"><b>{s}</b> · {html.escape(o['file'] or '')} p{o['page']}<br>
Claude: <b>{html.escape(l['label'])}</b>{' (unsure)' if l.get('unsure') else ''}<br><small>{html.escape(l.get('note',''))}</small><br>
Your label: <select data-sid="{s}"><option value="">= agree</option>{opts}</select></div></div>""")
page = f"""<!doctype html><meta charset="utf-8"><title>Page-type check (50 pages)</title>
<style>body{{font:14px system-ui;margin:16px}}.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}}
.card{{border:1px solid #ccc;padding:8px}}img{{width:100%;max-height:420px;object-fit:contain;background:#f4f4f4}}
.meta{{margin-top:6px}}button{{font-size:15px;padding:6px 14px;margin:10px 0}}</style>
<h2>Page-type check: 50 pages</h2>
<p>Leave "= agree" when Claude's label is right; else choose your label. Then press Save (a JSON file downloads).</p>
<button onclick="save()">Save labels</button>
<div class="grid">{''.join(cards)}</div>
<button onclick="save()">Save labels</button>
<script>
function save(){{const out={{}};document.querySelectorAll('select').forEach(s=>{{out[s.dataset.sid]=s.value||'agree'}});
const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(out,null,1)],{{type:'application/json'}}));
a.download='g1b_user_labels.json';a.click();}}
</script>"""
open("g1b_contact_sheet.html", "w").write(page)
print(len(pick), "pages,", len([s for s in pick if L[s].get('unsure')]), "unsure")
