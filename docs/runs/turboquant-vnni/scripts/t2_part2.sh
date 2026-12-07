#!/bin/sh
# T2 part 2: G1, then the two PATCH round trips (plan steps 5-7).
# Four rebuilds of the 50,087-point segment; at 46 min each (the part 1
# build) the run takes about 3 h. Run it in a transient systemd unit:
#
#   sudo systemd-run --unit=tq-t2b --collect sh /home/<user>/tq-t2/t2_part2.sh
#
# Changes only qdrant-tq (tank/qdrant-tq). Production is not read.
# Disk: a rebuild writes a new segment before it deletes the old one, so
# tank/qdrant-tq peaks at about 2 x 82 GB = 165 GB (quota 250 GB).
# A step that fails stops the run: the next PATCH needs a ready collection.
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-$(date +%F)
mkdir -p "$OUT" && chown $U "$OUT"

state() {
  echo "## state: $1"; date -Is
  free -g | sed -n 2,3p
  zfs list -H -o name,used,avail tank/qdrant-tq
  echo "production qdrant $(grep VmSwap /proc/$(pgrep -o -x qdrant)/status)"
}
run() {   # run as <user>; stop the whole run on a failure
  runuser -u $U -- $PY -W ignore "$@"
  rc=$?
  if [ $rc -ne 0 ]; then echo "STEP FAILED rc=$rc: $*"; state failed; echo "## end rc=$rc"; exit $rc; fi
}

{
  cd "$D" || exit 1
  state before
  echo "## step 5: G1";                                  run t2_g1.py
  echo "## step 6a: pooled_rows to TurboQuant bits4";    run t2_patch.py 6a-turbo-bits4 pooled_rows '{"turbo": {"bits": "bits4", "always_ram": true}}'
  state after-6a
  echo "## step 6b: pooled_rows back to int8";           run t2_patch.py 6b-back-int8 pooled_rows Disabled
  state after-6b
  echo "## step 7a: original query_encoding scalar8bits"; run t2_patch.py 7a-qenc-8bit original '{"binary": {"always_ram": true, "query_encoding": "scalar8bits"}}'
  state after-7a
  echo "## step 7b: original back to the baseline text";  run t2_patch.py 7b-back-baseline original '{"binary": {"always_ram": true}}'
  state end
  echo "## baseline check";                              run t2_patch.py baseline-check
  echo "## end rc=0"
} > "$OUT/t2b.log" 2>&1
chown -R $U "$OUT"
