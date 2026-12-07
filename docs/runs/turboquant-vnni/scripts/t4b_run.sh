#!/bin/sh
# T4b: TurboQuant bits2 on `original` with the codes ON DISK (always_ram
# false), cold from the spinning disks and cold from an NVMe L2ARC.
#
#   sudo systemd-run --unit=tq-t4b1 --collect sh /home/<user>/tq-t2/t4b_run.sh part1
#   (Claude attaches the ADATA cache device to wdtest by hand)
#   sudo systemd-run --unit=tq-t4b2 --collect sh /home/<user>/tq-t2/t4b_run.sh part2
#   (Claude moves the ADATA back to tank by hand)
#   sudo systemd-run --unit=tq-t4b3 --collect sh /home/<user>/tq-t2/t4b_run.sh part3
#
# part1  restart qdrant-tq (clean memory), PATCH bits2 always_ram false,
#        rebuild, warm measurement (as T4), 2 cold K3 runs from the WD disks
#        (wdtest has no cache device in part1)
# part2  fill the L2ARC of wdtest with the codes file, then 2 cold K3 runs
#        (ARC empty, L2ARC full: the reads come from NVMe)
# part3  back to {"binary": {"always_ram": true}}, rebuild, baseline check
#
# Only qdrant-tq, pool wdtest and three global ZFS module parameters
# (part2 only, restored at the end of part2) change.
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-04
LOG=$OUT/t4b.log
SEG=/wdtest/qdrant-tq/collections/tq50k/0/segments
ZP=/sys/module/zfs/parameters
CACHE=nvme-ADATA_LEGEND_840_2L422LAE14UP-part1
mkdir -p $OUT

tqpid() {
  ID=$(docker inspect -f '{{.Id}}' qdrant-tq)
  for p in $(pgrep -x qdrant); do grep -q "$ID" /proc/$p/cgroup && echo $p; done
}
state() {
  echo "## state: $1"; date -Is
  free -g | sed -n 2,3p
  zfs list -H -o name,used,avail wdtest/qdrant-tq
  zpool list -v -H wdtest | grep -E '^wdtest|ADATA' | tr -s ' \t' ' '
  curl -s 127.0.0.1:6343/collections/tq50k | python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; print("tq50k", r["status"], r["optimizer_status"], r["segments_count"], r["indexed_vectors_count"])'
  P=$(tqpid); [ -n "$P" ] && grep -E '^(Rss|Pss_Anon|Pss_File|Anonymous|Swap):' /proc/$P/smaps_rollup | tr -s ' ' | tr '\n' ' '; echo
}
codes() {   # the quantized files of original: apparent size and allocated size
  for s in $SEG/*/vector_storage-original; do
    A=$(du -cb $s/quantized* 2>/dev/null | tail -1 | cut -f1)
    B=$(du -c -B1 $s/quantized* 2>/dev/null | tail -1 | cut -f1)
    echo "original $(basename $(dirname $s)) apparent $A B allocated $B B"
  done
}
l2() {      # global L2ARC counters and the read bytes of the ADATA device
  DEV=$(basename $(readlink -f /dev/disk/by-id/$CACHE) | sed 's/p1$//')
  awk '/^l2_(hits|misses|read_bytes|size|asize|rebuild_success|rebuild_bufs) /{printf "%s %s ",$1,$3}' /proc/spl/kstat/zfs/arcstats
  awk -v d=$DEV '$3==d{printf "%s_read_bytes %d", d, $6*512}' /proc/diskstats; echo
}
fail() { echo "STEP FAILED: $*"; state failed; echo "## end rc=1"; exit 1; }
py() { runuser -u $U -- $PY -W ignore "$@"; }
settle() {
  while [ "$(zfs list -Hp -o used wdtest/qdrant-tq)" -gt 107374182400 ]; do sleep 10; done
  echo "zfs settled: $(zfs list -H -o used,avail wdtest/qdrant-tq)"
}
wait_green() {
  S=$(curl -s 127.0.0.1:6343/collections/tq50k | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["status"])')
  if [ "$S" = grey ]; then
    curl -s -X PATCH -H Content-Type:application/json 127.0.0.1:6343/collections/tq50k -d '{"optimizers_config": {}}'; echo
  fi
  until curl -s 127.0.0.1:6343/collections/tq50k | grep -q '"status":"green"'; do sleep 10; done
  echo "green $(date -Is) (was $S)"
}
restart_cold() {   # empty the ARC (and page cache) of pool wdtest; a persistent L2ARC stays
  docker stop qdrant-tq >/dev/null || return 1
  zpool export wdtest || return 1
  zpool import -d /dev/disk/by-id wdtest || return 1
  docker start qdrant-tq >/dev/null || return 1
  echo 0 > /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' qdrant-tq).scope/memory.swap.max
  until curl -sf -m 5 127.0.0.1:6343/readyz >/dev/null; do sleep 5; done
  echo "restarted cold $(date -Is), ARC size $(awk '$1=="size"{print $3}' /proc/spl/kstat/zfs/arcstats)"
}
cold() {    # $1 = label: one cold K3 pass, with the L2ARC counters around it
  restart_cold || fail "restart_cold $1"
  echo "## cold $1"; echo "l2 before: $(l2)"
  py t4_bench.py "$1" --cold nors || fail "cold $1"
  echo "l2 after:  $(l2)"
}
perf_runs() {
  P=$(tqpid)
  echo "## numastat $1"; numastat -p $P | tail -4
  py t4_bench.py "$1" --load 45 nors &
  L=$!
  sleep 10
  echo "## perf stat $1 K3 nors (20 s, 8 clients)"
  perf stat -e cycles,instructions,task-clock -p $P -- sleep 20 2>&1 | grep -E 'cycles|instructions|task-clock|elapsed'
  perf record -F 499 -g -p $P -o $OUT/perf-$1.data -- sleep 10 >/dev/null 2>&1
  echo "## perf top symbols $1 K3 nors"
  perf report -i $OUT/perf-$1.data --stdio --no-children --sort symbol 2>/dev/null | grep -E '^ +[0-9]' | head -12 | cut -c1-200
  wait $L
}

part1() {
  zpool status wdtest | grep -q cache && fail "wdtest has a cache device; part1 needs none"
  echo "## restart qdrant-tq (clean memory)"
  restart_cold || fail restart
  wait_green
  state start
  echo "## O3d: TurboQuant bits2, always_ram false"
  py t2_patch.py T4b-O3d-bits2-disk original '{"turbo": {"bits": "bits2", "always_ram": false}}' || fail patch
  settle
  state "O3d before measure"
  codes
  py t4_bench.py O3d nors || fail "t4_bench O3d"
  perf_runs O3d
  state "O3d after warm"
  cold O3d-hdd-1
  cold O3d-hdd-2
  wait_green
  state "end of part1"
}

part2() {
  zpool status wdtest | grep -q 2L422LAE14UP || fail "the ADATA is not a cache device of wdtest"
  NP=$(cat $ZP/l2arc_noprefetch); HR=$(cat $ZP/l2arc_headroom); MO=$(cat $ZP/l2arc_mfuonly)
  echo "## fill the L2ARC (saved: l2arc_noprefetch $NP, l2arc_headroom $HR, l2arc_mfuonly $MO)"
  restart_cold || fail restart
  echo 0 > $ZP/l2arc_noprefetch     # also cache prefetched (sequential) reads
  echo 0 > $ZP/l2arc_headroom       # scan the full ARC lists, not only the tail
  echo 0 > $ZP/l2arc_mfuonly
  codes
  T=$(for s in $SEG/*/vector_storage-original; do du -c -B1 $s/quantized*; done | awk '$2=="total"{t+=$1} END{print int(t*'"${FILL:-0.9}"')}')
  echo "target L2ARC alloc on the ADATA: $T B; ARC $(awk '$1=="c"||$1=="size"||$1=="c_max"{printf "%s %s ",$1,$3}' /proc/spl/kstat/zfs/arcstats)"
  # Several read passes: a block that the ARC drops before the L2ARC feed
  # writes it is read again in the next pass (part2 of 13:50 stopped at
  # 5.0 of 5.5 GB with one pass).
  P=0; LAST=0
  while :; do
    P=$((P + 1)); echo "read pass $P $(date +%T)"
    cat $SEG/*/vector_storage-original/quantized* > /dev/null 2>&1
    for i in 1 2 3 4 5 6; do
      sleep 30
      A=$(zpool list -v -Hp wdtest | awk '$1 ~ /2L422LAE14UP/{print $3}')   # vdev rows: name size alloc
      echo "$(date +%T) L2ARC alloc on the ADATA: $A B"
    done
    [ "${A:-0}" -ge "$T" ] && break
    [ $((A - LAST)) -lt 104857600 ] && { echo "less than 100 MB more in 3 min; stop the fill"; break; }
    [ $P -ge 8 ] && { echo "8 passes; stop the fill"; break; }
    LAST=$A
  done
  sleep 60   # let the feed write its last log blocks (persistent L2ARC)
  echo $NP > $ZP/l2arc_noprefetch; echo $HR > $ZP/l2arc_headroom; echo $MO > $ZP/l2arc_mfuonly
  echo "restored: l2arc_noprefetch $(cat $ZP/l2arc_noprefetch), l2arc_headroom $(cat $ZP/l2arc_headroom), l2arc_mfuonly $(cat $ZP/l2arc_mfuonly)"
  echo "l2 after fill: $(l2)"
  cold O3d-nvme${SUF:-}-1
  zpool list -v -H wdtest | grep ADATA
  cold O3d-nvme${SUF:-}-2
  wait_green
  state "end of part2"
}

part3() {
  zpool status wdtest | grep -q cache && fail "wdtest still has a cache device"
  echo "## back to O0"
  py t2_patch.py T4b-back original '{"binary": {"always_ram": true}}' || fail patch
  settle
  py t2_patch.py baseline-check || fail baseline-check
  state end
}

{
  cd "$D" || exit 1
  echo "## T4b $1 $(date -Is)"
  case "$1" in
    part1) part1 ;;
    part2) part2 ;;
    part2b) FILL=1.0; SUF=b; part2 ;;
    part2c) FILL=1.3; SUF=c; part2 ;;   # the ADATA also holds about 1 GB of int8 pooled codes (part 2)
    part3) part3 ;;
    *) echo "usage: t4b_run.sh part1|part2|part2b|part2c|part3"; exit 2 ;;
  esac
  echo "## end rc=0 ($1)"
} >> "$LOG" 2>&1
chown -R $U "$OUT" $D/t4_*.json*
