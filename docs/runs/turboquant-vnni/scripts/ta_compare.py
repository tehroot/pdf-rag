#!/usr/bin/env python3
"""TA: compare the K3 and K2 results of the binaries (official, stock, opta).

Reads t4_raw.jsonl (written by t4_bench.py). For each config (TA2 = bits2,
TA1 = binary) and each kind (K3, K2), compares the warm-pass results of
every label with the first label of that config, query by query:
  - ids equal (the same 10 pages, in the same order)
  - scores equal (exact float equality), and the largest absolute
    difference if they are not
Prints one line per pair; exit code 1 if any pair differs.

Only reads files.
"""
import json
import os
import sys

HOME = os.path.expanduser("~<user>/tq-t2")
RAW = os.path.join(HOME, "t4_raw.jsonl")


def main():
    recs = {}
    for line in open(RAW):
        r = json.loads(line)
        if r["label"].startswith("TA"):
            recs[(r["label"], r["kind"])] = r["res"]
    bad = 0
    for cfg in ("TA2", "TA1"):
        labels = sorted({l for l, _ in recs if l.split("-")[0] == cfg},
                        key=lambda l: ("official" not in l, "stock" not in l, l))
        for kind in ("K3", "K2"):
            have = [l for l in labels if (l, kind) in recs]
            if len(have) < 2:
                continue
            base = recs[(have[0], kind)]
            for l in have[1:]:
                other = recs[(l, kind)]
                ids_eq = sum(1 for a, b in zip(base, other) if [i for i, _ in a] == [i for i, _ in b])
                sc_eq = sum(1 for a, b in zip(base, other) if a == b)
                diff = max((abs(x[1] - y[1]) for a, b in zip(base, other) for x, y in zip(a, b)), default=0.0)
                ok = ids_eq == len(base) and sc_eq == len(base)
                bad += not ok
                print(f"{cfg} {kind} {have[0]} vs {l}: ids equal {ids_eq}/{len(base)}, "
                      f"ids+scores equal {sc_eq}/{len(base)}, max |score diff| {diff:.3g} "
                      f"{'EQUAL' if ok else 'DIFFERENT'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
