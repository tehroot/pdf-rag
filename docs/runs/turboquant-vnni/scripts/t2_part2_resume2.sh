#!/bin/sh
# T2 part 2, second resume (2026-12-03). In tq-t2c, step 7a stopped at
# 22:45:08 with "Not enough space available for optimization, needed:
# 164.86 GiB, available: 85.33 GiB". Cause: ZFS frees the blocks of the
# deleted 6b segment some seconds after the delete; 7a started 2 s after
# 6b ended. Fix at 03:57: quota of tank/qdrant-tq 250G -> 400G, then an
# empty optimizers_config PATCH started the 7a rebuild. tq-t2c was stopped
# because its 6 h watch limit (from 22:44:51) ends before the rebuild.
#
#   sudo systemctl stop tq-t2c
#   sudo systemd-run --unit=tq-t2e --collect sh /home/<user>/tq-t2/t2_part2_resume2.sh
# (tq-t2d ran the first form of this script, with a wrong "resume 7a";
#  it was stopped at 03:59 before it wrote a result.)
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-02

state() {
  echo "## state: $1"; date -Is
  free -g | sed -n 2,3p
  for n in /sys/devices/system/node/node[0-9]*; do
    printf "%s free %s GB  " "${n##*/}" "$(awk '/MemFree/{printf "%.0f", $4/1048576}' $n/meminfo)"; done; echo
  echo "pswpout $(awk '/^pswpout/{print $2}' /proc/vmstat)"
  zfs list -H -o name,used,avail tank/qdrant-tq
  echo "production qdrant $(grep VmSwap /proc/$(pgrep -o -x qdrant)/status)"
}
run() {
  runuser -u $U -- $PY -W ignore "$@"
  rc=$?
  if [ $rc -ne 0 ]; then echo "STEP FAILED rc=$rc: $*"; state failed; echo "## end rc=$rc"; exit $rc; fi
}
settle() {   # wait until ZFS has freed the old segment: used < 100G
  while [ "$(zfs list -Hp -o used tank/qdrant-tq)" -gt 107374182400 ]; do sleep 10; done
  echo "zfs settled: $(zfs list -H -o used,avail tank/qdrant-tq)"
}

{
  cd "$D" || exit 1
  # Correction 03:59: 7a ended green at 03:57:56 in tq-t2c (P PASS), and
  # tq-t2c sent the 7b PATCH at 03:57:56 before it was stopped. So this
  # unit resumes 7b. 7b clean time = end_s + (resume start - 03:57:56).
  echo "## 7b PATCH sent by tq-t2c at 2026-12-03 03:57:56"
  state before
  echo "## step 7b (resume): original back to the baseline text"; run t2_patch.py resume 7b-back-baseline original
  settle; state end
  echo "## baseline check";                              run t2_patch.py baseline-check
  echo "## end rc=0"
} >> "$OUT/t2d.log" 2>&1
chown -R $U "$OUT"
