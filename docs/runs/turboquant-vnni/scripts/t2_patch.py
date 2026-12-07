#!/usr/bin/env python3
"""T2 steps 6 and 7: change the quantization of one named vector of
tq50k with a per-vector PATCH, and time the rebuild that follows.

  t2_patch.py LABEL VECTOR CONFIG     CONFIG is JSON, or the word Disabled
  t2_patch.py baseline-check          config now = config after part 1
  t2_patch.py resume LABEL VECTOR     no PATCH; wait for a rebuild that a
                                      restart cut, from the saved config

What a PATCH does (v1.19.2 source, collection/src/config.rs:611-645):
it replaces the whole quantization config of VECTOR, with no merge.
"Disabled" sets the per-vector config to None. The name is misleading:
None does not mean "no quantization". The optimizer then uses the
collection-level config (optimizers_builder.rs:218-221), here int8. So
"Disabled" on pooled_rows returns it to the production form, where the
pooled vectors have no per-vector config.

The config-mismatch optimizer compares each segment's config with the
new target with != (F13) and rebuilds a segment that differs. The
script records:
  - the config that GET /collections returns after the PATCH
  - the time from the PATCH to the first non-green status (start)
  - the time from the PATCH to green with all vectors indexed (end)
  - the config of each segment from /telemetry (level 4), before and after
  - check P: the indexed segment now has the expected config of VECTOR
Results are appended to t2_patch.jsonl. Only qdrant-tq is changed.
"""
import json
import os
import sys
import time

from t2_common import DST_C, DST_REST, HOME, log, rest

POLL_S = 15
NO_START_S = 180          # no non-green status in this time: record "no rebuild"
MAX_WAIT_S = 6 * 3600
OUT = os.path.join(HOME, "t2_patch.jsonl")


def coll():
    return rest(DST_REST, f"/collections/{DST_C}")


def segments():
    t = rest(DST_REST, "/telemetry?details_level=4")
    c = [c for c in t["collections"]["collections"] if c["id"] == DST_C][0]
    return [{"type": s["info"]["segment_type"], "points": s["info"]["num_points"],
             "quantization": {k: v.get("quantization_config") for k, v in s["config"]["vector_data"].items()}}
            for s in c["shards"][0]["local"]["segments"]]


def ready(r):
    return (r["status"] == "green" and r["optimizer_status"] == "ok"
            and r["indexed_vectors_count"] >= 3 * r["points_count"] > 0)


def patch(label, vector, cfg_text):
    """VECTOR may be a comma list (T3: "pooled_rows,pooled_cols"). One
    PATCH then sets the same config on each; one rebuild follows."""
    cfg = "Disabled" if cfg_text == "Disabled" else json.loads(cfg_text)
    before = coll()
    if not ready(before):
        raise SystemExit(f"tq50k is not ready: {before['status']}, {before['optimizer_status']}")
    seg_before = segments()
    t0 = time.time()
    rest(DST_REST, f"/collections/{DST_C}",
         {"vectors": {v: {"quantization_config": cfg} for v in vector.split(",")}}, method="PATCH")
    log(f"{label}: PATCH {vector} quantization_config {json.dumps(cfg)}")
    return watch(label, vector, cfg, t0, seg_before)


def watch(label, vector, cfg, t0, seg_before):
    after = coll()
    vectors = vector.split(",")
    expected = {}
    for v in vectors:
        shown = after["config"]["params"]["vectors"][v].get("quantization_config")
        log(f"{label}: GET now shows {v} quantization_config = {json.dumps(shown)}")
        # The effective target: the per-vector config, or the collection-level one.
        expected[v] = shown if shown is not None else after["config"]["quantization_config"]
    shown = {v: after["config"]["params"]["vectors"][v].get("quantization_config") for v in vectors}

    started = None
    last = None
    while True:
        time.sleep(POLL_S)
        el = time.time() - t0
        r = coll()
        state = (r["status"], r["optimizer_status"] if isinstance(r["optimizer_status"], str) else "error",
                 r["segments_count"], r["indexed_vectors_count"])
        if state != last:
            log(f"{label}: {el:.0f} s status %s, optimizer %s, segments %s, indexed vectors %s" % state)
            last = state
        if not isinstance(r["optimizer_status"], str):
            # T2 step 7a: an optimizer error does not clear by itself.
            raise SystemExit(f"{label}: optimizer error after {el:.0f} s: {json.dumps(r['optimizer_status'])}")
        if started is None and r["status"] != "green":
            started = round(el)
        if ready(r) and (started is not None or el > NO_START_S):
            break
        if el > MAX_WAIT_S:
            raise SystemExit(f"{label}: not ready after {MAX_WAIT_S} s")
    end = round(time.time() - t0)
    seg_after = segments()
    indexed = [s for s in seg_after if s["type"] == "indexed"]
    ok = bool(indexed) and all(s["quantization"].get(v) == expected[v] for s in indexed for v in vectors)
    if len(vectors) == 1:   # keep the T2 record shape
        shown, expected = shown[vector], expected[vector]
    res = {"label": label, "vector": vector, "patch": cfg, "get_shows": shown,
           "expected_segment_config": expected, "start_s": started, "end_s": end,
           "rebuild": started is not None, "segments_before": seg_before,
           "segments_after": seg_after, "P_pass": ok,
           "made": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    open(OUT, "a").write(json.dumps(res) + "\n")
    log(f"{label}: done, start {started} s, end {end} s, rebuild {res['rebuild']}, "
        f"P {'PASS' if ok else 'FAIL'}: indexed segment " +
        "; ".join(f"{v} = {json.dumps([s['quantization'].get(v) for s in indexed])}" for v in vectors))
    return 0 if ok else 1


def baseline_check():
    base = json.load(open(os.path.join(HOME, "t2_verify.json")))["config"]
    now = coll()["config"]
    diff = [k for k in set(base) | set(now) if base.get(k) != now.get(k)]
    log("baseline-check", "PASS" if not diff else "FAIL", "differs in: " + ", ".join(sorted(diff)) if diff else "config equals the config after part 1")
    if diff:
        for k in diff:
            print("  part 1:", json.dumps(base.get(k)))
            print("  now:   ", json.dumps(now.get(k)))
    return 0 if not diff else 1


def resume(label, vector):
    """No PATCH: the config change is already saved (a restart cut the
    rebuild). Time from now to ready, then check P."""
    log(f"{label}: resume, no PATCH sent")
    return watch(label, vector, "(saved before the restart)", time.time(), segments())


if __name__ == "__main__":
    if sys.argv[1:] == ["baseline-check"]:
        sys.exit(baseline_check())
    if len(sys.argv) == 4 and sys.argv[1] == "resume":
        sys.exit(resume(sys.argv[2], sys.argv[3]))
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    sys.exit(patch(*sys.argv[1:]))
