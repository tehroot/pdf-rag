#!/usr/bin/env python3
"""TA: are the result differences between binaries only the order of tied scores?

ta_compare.py needs exact list equality. tq50k has exact score ties (34
duplicate documents give identical pages; ties_in_top10_mean 0.42), and
the order of tied pages changes from run to run, also for the same
binary. This script compares, query by query, for every pair of labels
of each config (TA2 = bits2, TA1 = binary) and kind (K3, K2):
  exact            the lists are equal (ids and scores, in order)
  score lists      the 10 scores are equal, position by position
  up to tie order  the (score, id) pairs are equal when ids with equal
                   score can change places; ids at the last score of the
                   list may differ (a tie across the top-10 cut)

  python - [CFG ...] < ta_ties.py      (on the C240, as <user>)

CFG: label prefixes, default TA2 TA1 (TB2 TB1 for the gated test).

Only reads t4_raw.jsonl.
"""
import itertools
import json
import os
import sys

RAW = os.path.expanduser("~<user>/tq-t2/t4_raw.jsonl")


def key(res):
    last = res[-1][1]
    return sorted((s, i) for i, s in res if s != last), sum(1 for _, s in res if s == last)


CFGS = sys.argv[1:] or ["TA2", "TA1"]
recs = {}
for line in open(RAW):
    r = json.loads(line)
    if r["label"].split("-")[0] in CFGS:
        recs[(r["label"], r["kind"])] = r["res"]
for cfg in CFGS:
    labs = sorted({l for l, _ in recs if l.split("-")[0] == cfg},
                  key=lambda l: ("official" not in l, "stock" not in l, l))
    for kind in ("K3", "K2"):
        have = [l for l in labs if (l, kind) in recs]
        for a, b in itertools.combinations(have, 2):
            A, B = recs[(a, kind)], recs[(b, kind)]
            n = len(A)
            exact = sum(1 for x, y in zip(A, B) if x == y)
            sc = sum(1 for x, y in zip(A, B) if [s for _, s in x] == [s for _, s in y])
            tie = sum(1 for x, y in zip(A, B) if key(x) == key(y))
            print(f"{kind} {a:13} vs {b:13}: exact {exact}/{n}, score lists equal {sc}/{n}, "
                  f"equal up to tie order {tie}/{n}")
