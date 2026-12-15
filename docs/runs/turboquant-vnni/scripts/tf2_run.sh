#!/bin/sh
# TF2: the split query with 18 data segments. Root, in a systemd unit:
#
#   sudo systemd-run --unit=tq-tf2 --collect sh /home/<user>/tq-t2/tf2_run.sh
#
# Steps (a restart repeats only what is not done: the copies check the
# count, the full copy has a checkpoint):
#   0. preflight: qdrant-pf on /pftest (XFS), read_ahead_kb 64; tq50k and
#      tq50k_pooled green; space on wdtest/qdrant-tq and /pftest.
#   1. tf2_copy.py pooled: tq50k_pooled_s18 on qdrant-pf (about 5 GB on
#      /pftest), 18 data segments.
#   2. tf2_copy.py full: tq50k_s18 on qdrant-tq (about 83 GB on wdtest),
#      18 data segments. The long step: it reads tq50k and writes the copy
#      on the same two WD disks.
#   3. tf2_bench.py quality and warm.
#   4. Two cold rounds; round 1 Xp18 S18 Xp1 S1, round 2 in reverse.
#      Each cold run: stop both containers; export + import wdtest (empties
#      its ARC); umount + mount /pftest (empties the page cache of the
#      XFS file system); read_ahead_kb 64 again before the mount; start
#      both; swap.max 0; wait for green of all 4 collections; one pass.
# Only reads tq50k and tq50k_pooled; writes only the two new collections.
# tank and production Qdrant get no request and no I/O. Host settings:
# none changed (read_ahead_kb of the test NVMe stays 64, as since TP2).
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-$(date +%F)/tf2
LOG=$OUT/tf2.log
DEV=nvme-ADATA_LEGEND_840_2L422LAE14UP
PART=/dev/disk/by-id/$DEV-part1
NV=$(basename "$(readlink -f /dev/disk/by-id/$DEV)")
MNT=/pftest
RA=64
mkdir -p "$OUT"
chown $U "$(dirname "$OUT")" "$OUT"

fail() { echo "STEP FAILED: $*"; echo "## end rc=1 $(date -Is)"; chown -R $U "$OUT"; exit 1; }
py() { runuser -u $U -- $PY -W ignore "$@"; }
cg() { echo "system.slice/docker-$(docker inspect -f '{{.Id}}' "$1").scope"; }
green() {   # $1 = port, $2 = collection
  until curl -s 127.0.0.1:$1/collections/$2 | grep -q '"status":"green"'; do sleep 5; done
}
disks() {   # wd=sdg1,sdh1+nv=nvme1n1p1
  W=$(zpool status -LP wdtest | awk '$1 ~ /^\/dev\//{sub("/dev/","",$1); printf "%s%s", s, $1; s=","}')
  echo "wd=$W+nv=$(basename "$(readlink -f $PART)")"
}
state() {
  echo "## state: $1 $(date -Is)"
  free -g | sed -n 2p
  zfs list -H -o name,used,avail wdtest/qdrant-tq
  df -h $MNT | tail -1
  awk '$1=="size"{printf "ARC size %.1f GB\n", $3/1e9}' /proc/spl/kstat/zfs/arcstats
  for c in "6343 tq50k" "6343 tq50k_s18" "6353 tq50k_pooled" "6353 tq50k_pooled_s18"; do
    set -- $c
    curl -s 127.0.0.1:$1/collections/$2 | python3 -c 'import json,sys
d=json.load(sys.stdin); r=d.get("result")
print(sys.argv[1], "absent" if not r else "%s points %s segments %s indexed %s" % (
      r["status"], r["points_count"], r["segments_count"], r["indexed_vectors_count"]))' $2
  done
}
restart_cold() {
  docker stop qdrant-tq qdrant-pf >/dev/null || return 1
  zpool export wdtest || return 1
  zpool import -d /dev/disk/by-id wdtest || return 1
  umount $MNT || return 1
  echo $RA > /sys/block/$NV/queue/read_ahead_kb || return 1
  mount -o noatime "$PART" $MNT || return 1
  docker start qdrant-tq qdrant-pf >/dev/null || return 1
  for c in qdrant-tq qdrant-pf; do
    echo 0 > /sys/fs/cgroup/$(cg $c)/memory.swap.max
  done
  until curl -sf -m 5 127.0.0.1:6343/readyz >/dev/null && curl -sf -m 5 127.0.0.1:6353/readyz >/dev/null; do sleep 2; done
  for c in "6343 tq50k" "6343 tq50k_s18" "6353 tq50k_pooled" "6353 tq50k_pooled_s18"; do green $c; done
  echo "restarted cold $(date -Is): read_ahead_kb $NV=$(cat /sys/block/$NV/queue/read_ahead_kb)," \
       "$(awk '$1=="size"{printf "ARC size %.1f GB", $3/1e9}' /proc/spl/kstat/zfs/arcstats)"
}
cold() {    # $1 = label, $2 = path
  restart_cold || fail "restart_cold $1 $2"
  py tf2_bench.py "$OUT" "$(disks)" cold "$1" "$2" || fail "cold $1 $2"
}

{
  cd "$D" || exit 1
  echo "## TF2 $(date -Is)"
  echo "scripts: $(sha256sum tf2_run.sh tf2_copy.py tf2_bench.py | cut -c1-16 | tr '\n' ' ')"
  # --- 0. preflight
  [ "$(findmnt -n -o FSTYPE $MNT)" = xfs ] || fail "preflight: $MNT is not XFS"
  [ "$(cat /sys/block/$NV/queue/read_ahead_kb)" = $RA ] || fail "preflight: read_ahead_kb of $NV is not $RA"
  docker inspect -f '{{range .Mounts}}{{.Source}}{{end}}' qdrant-pf | grep -qx "$MNT/qdrant-pf" || fail "preflight: qdrant-pf storage"
  echo "qdrant-pf env: $(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' qdrant-pf | grep QDRANT__ | tr '\n' ' ')"
  echo "binary qdrant-tq $(docker exec qdrant-tq sha256sum /qdrant/qdrant | cut -c1-16)," \
       "qdrant-pf $(docker exec qdrant-pf sha256sum /qdrant/qdrant | cut -c1-16)"
  AV=$(zfs get -Hp -o value available wdtest/qdrant-tq)
  [ "$AV" -gt 200000000000 ] || fail "preflight: wdtest/qdrant-tq has only $AV bytes free (need 200 GB: copy + build)"
  green 6343 tq50k; green 6353 tq50k_pooled
  echo "disks $(disks)"
  state start

  echo "## 1. copy pooled $(date -Is)"
  py tf2_copy.py pooled || fail "copy pooled"
  echo "## 2. copy full $(date -Is)"
  py tf2_copy.py full || fail "copy full"
  state built

  echo "## 3. quality $(date -Is)"
  py tf2_bench.py "$OUT" "$(disks)" quality || fail quality
  echo "## 3. warm $(date -Is)"
  py tf2_bench.py "$OUT" "$(disks)" warm TF2-warm || fail warm

  echo "## 4. cold round 1 $(date -Is)"
  for p in Xp18 S18 Xp1 S1; do cold TF2-cold1 $p; done
  echo "## 4. cold round 2 $(date -Is)"
  for p in S1 Xp1 S18 Xp18; do cold TF2-cold2 $p; done
  state end
  echo "## end rc=0 $(date -Is)"
} >> "$LOG" 2>&1
chown -R $U "$OUT" $D/tf2_copy_full.done 2>/dev/null
