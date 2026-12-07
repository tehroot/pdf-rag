#!/bin/sh
# TF step 3: copy, quality, warm and cold measurements. Runs after
# tf_setup.sh, in a systemd unit:
#
#   sudo systemd-run --unit=tq-tf --collect sh /home/<user>/tq-t2/tf_run.sh
#
# 1. tf_copy.py: tq50k_pooled on qdrant-pf (NVMe), the pooled vectors of
#    tq50k copied, HNSW built.
# 2. tf_bench.py quality (S, Xt, Xp at 1 client; this also warms both).
# 3. tf_bench.py warm (S and Xp at 1 and 8 clients, 3 passes each).
# 4. Two cold rounds. Each cold run: stop both containers, export and
#    import wdtest and nvtest (this empties their ARC; neither pool has a
#    cache device), start both, wait for green, one pass of 50 queries at
#    1 client. Round 1: S, then Xp. Round 2: Xp, then S.
# Only reads tq50k. Writes only tq50k_pooled (qdrant-pf, pool nvtest).
# Production gets no request; tank gets no I/O.
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-04
LOG=$OUT/tf.log

fail() { echo "STEP FAILED: $*"; echo "## end rc=1"; exit 1; }
py() { runuser -u $U -- $PY -W ignore "$@"; }
disks() {   # wd=sdg1,sdh1+nv=nvme1n1p1, from the pools as they are now
  W=$(zpool status -LP wdtest | awk '$1 ~ /^\/dev\//{sub("/dev/","",$1); printf "%s%s", s, $1; s=","}')
  N=$(zpool status -LP nvtest | awk '$1 ~ /^\/dev\//{sub("/dev/","",$1); printf "%s%s", s, $1; s=","}')
  echo "wd=$W+nv=$N"
}
green() {   # $1 = port, $2 = collection
  until curl -s 127.0.0.1:$1/collections/$2 | grep -q '"status":"green"'; do sleep 10; done
}
state() {
  echo "## state: $1 $(date -Is)"
  free -g | sed -n 2p
  zfs list -H -o name,used,avail wdtest/qdrant-tq nvtest/qdrant-pf
  awk '$1=="size"{printf "ARC size %.1f GB\n", $3/1e9}' /proc/spl/kstat/zfs/arcstats
  for c in "6343 tq50k" "6353 tq50k_pooled"; do
    set -- $c
    curl -s 127.0.0.1:$1/collections/$2 | python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; print(sys.argv[1], r["status"], r["points_count"], "segments", r["segments_count"], "indexed", r["indexed_vectors_count"])' $2
  done
}
restart_cold() {
  docker stop qdrant-tq qdrant-pf >/dev/null || return 1
  zpool export wdtest || return 1
  zpool export nvtest || return 1
  zpool import -d /dev/disk/by-id wdtest || return 1
  zpool import -d /dev/disk/by-id nvtest || return 1
  docker start qdrant-tq qdrant-pf >/dev/null || return 1
  for c in qdrant-tq qdrant-pf; do
    echo 0 > /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' $c).scope/memory.swap.max
  done
  until curl -sf -m 5 127.0.0.1:6343/readyz >/dev/null && curl -sf -m 5 127.0.0.1:6353/readyz >/dev/null; do sleep 5; done
  green 6343 tq50k
  green 6353 tq50k_pooled
  echo "restarted cold $(date -Is), $(awk '$1=="size"{printf "ARC size %.1f GB", $3/1e9}' /proc/spl/kstat/zfs/arcstats)"
}
cold() {    # $1 = label, $2 = S | Xp
  restart_cold || fail "restart_cold $1 $2"
  py tf_bench.py "$(disks)" cold "$1" "$2" || fail "cold $1 $2"
}

{
  cd "$D" || exit 1
  echo "## TF $(date -Is)"
  echo "binary qdrant-tq $(docker exec qdrant-tq sha256sum /qdrant/qdrant | cut -c1-16)," \
       "qdrant-pf $(docker exec qdrant-pf sha256sum /qdrant/qdrant | cut -c1-16)"
  echo "disks $(disks)"
  state start

  echo "## copy"
  py tf_copy.py || fail copy
  state copied

  echo "## quality"
  py tf_bench.py "$(disks)" quality || fail quality
  echo "## warm"
  py tf_bench.py "$(disks)" warm TF-warm || fail warm

  echo "## cold round 1"
  cold TF-cold1 S
  cold TF-cold1 Xp
  echo "## cold round 2"
  cold TF-cold2 Xp
  cold TF-cold2 S
  state end
  echo "## end rc=0"
} >> "$LOG" 2>&1
chown -R $U "$OUT" $D/tf_*.jsonl
