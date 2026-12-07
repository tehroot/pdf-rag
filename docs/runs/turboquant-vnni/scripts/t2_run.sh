#!/bin/sh
# T2 steps 3 and 4: the copy, the build of the indexed segment, the checks.
# Long (an estimate of 30 to 90 min), so it runs in a transient systemd unit:
#
#   sudo systemd-run --unit=tq-t2 --collect sh /home/<user>/tq-t2/t2_run.sh
#
# Before: t2_setup.sh, t2_collection.py, t2_select.py, t2_copy.py --dry-run.
# The Python steps run as <user> (runuser). Root is only for the
# disk counters. Changes to the host: writes tank/qdrant-tq (through
# qdrant-tq) and ~/tq-t2/. Production is only read: about 84 GB from the
# tank disks through its mmap, which also pushes other files out of the
# page cache, so production searches are slower until it is warm again.
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-$(date +%F)
mkdir -p "$OUT" && chown $U "$OUT"

# Bytes read and written by the tank disks (sectors x 512), from /sys.
# The sdX names change between boots, so take them from zpool status.
DISKS=$(zpool status -L tank | awk '$1 ~ /^sd[a-z]+$/ {print $1}')
disk_io() {
  for d in $DISKS; do cat /sys/block/$d/stat; done |
    awk -v tag="$1" '{r += $3; w += $7} END {printf "%s tank disks: read %.1f GB, written %.1f GB (since boot)\n", tag, r*512/1e9, w*512/1e9}'
}
state() {
  date -Is; uptime; free -g | sed -n 2,3p
  zfs list -o name,used,avail,usedsnap tank/qdrant tank/qdrant-tq
  awk '/^(size|c_max|l2_size|l2_hits|l2_misses) /{printf "%s=%s ", $1, $3} END {print ""}' /proc/spl/kstat/zfs/arcstats
  disk_io "$1"
}

{
  echo "## state before"; state before
  echo "## production ingest queue (must be empty)"
  curl -s -m 10 127.0.0.1:8080/ingest/jobs | $PY -c 'import json,sys; d=json.load(sys.stdin); print("pending", d.get("pending"))' || echo "ingest service did not answer"
  echo "## copy"
  cd "$D" && runuser -u $U -- $PY t2_copy.py --workers 4
  rc=$?
  echo "## state after the copy"; state after-copy
  if [ $rc -ne 0 ]; then echo "COPY FAILED rc=$rc; the build is not started"; exit $rc; fi
  echo "## build and checks"
  runuser -u $U -- $PY t2_finish.py
  rc=$?
  echo "## state at the end"; state end
  echo "## end rc=$rc"
} > "$OUT/t2.log" 2>&1
chown -R $U "$OUT"
