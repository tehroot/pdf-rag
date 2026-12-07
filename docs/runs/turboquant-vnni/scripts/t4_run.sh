#!/bin/sh
# T4: the `original` matrix on tq50k (qdrant-tq on pool wdtest).
#
#   sudo systemd-run --unit=tq-t4 --collect sh /home/<user>/tq-t2/t4_run.sh
#
# The script waits until unit tq-t3 has ended, and it stops if T3 did not
# end with "## end rc=0". So it can be started while T3 runs.
#
# Pooled stays at P0 (int8). Only the quantization of `original` changes:
#   O0   binary 1 bit (production)            variants nors, rs1, rs2, rs5, rs20
#   O5   binary, query_encoding scalar8bits    nors
#   O6   binary, query_encoding scalar4bits    nors
#   O1   TurboQuant bits1                      nors
#   O2   TurboQuant bits1_5                    nors
#   O3   TurboQuant bits2                      nors
#   O4   TurboQuant bits4                      nors
# then back to the exact baseline text {"binary": {"always_ram": true}}
# and the baseline check. O5 and O6 first: they have no RAM cost and are
# the production candidates; they also time a query_encoding rebuild
# (T2 7a, F13).
#
# Cold runs (O0 only): stop qdrant-tq, export and import pool wdtest (this
# empties the ARC and the page cache of that pool only; production and
# tank are not touched), start qdrant-tq, one K3 pass. Once for each of
# nors, rs1, rs2, rs5.
#
# Only qdrant-tq and pool wdtest change. Production Qdrant gets no request.
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-04
SEG=/wdtest/qdrant-tq/collections/tq50k/0/segments
mkdir -p $OUT

tqpid() {   # the qdrant process of the qdrant-tq container
  ID=$(docker inspect -f '{{.Id}}' qdrant-tq)
  for p in $(pgrep -x qdrant); do grep -q "$ID" /proc/$p/cgroup && echo $p; done
}
state() {
  echo "## state: $1"; date -Is
  free -g | sed -n 2,3p
  echo "pswpout $(awk '/^pswpout/{print $2}' /proc/vmstat)"
  zfs list -H -o name,used,avail wdtest/qdrant-tq
  curl -s 127.0.0.1:6343/collections/tq50k | python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; print("tq50k", r["status"], r["optimizer_status"], r["segments_count"], r["indexed_vectors_count"])'
  P=$(tqpid); [ -n "$P" ] && grep -E '^(Rss|Pss_Anon|Pss_File|Anonymous|Swap):' /proc/$P/smaps_rollup | tr -s ' ' | tr '\n' ' '; echo
}
conditions() {
  echo "## conditions"; date -Is
  docker inspect -f 'qdrant-tq image {{.Image}}' qdrant-tq
  echo "governor $(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null) no_turbo $(cat /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null)"
  echo "swappiness $(cat /proc/sys/vm/swappiness)  qdrant-tq swap.max $(cat /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' qdrant-tq).scope/memory.swap.max)"
  grep -E '^(c_max|size|l2_size) ' /proc/spl/kstat/zfs/arcstats
  zpool status -x
  uname -r
}
sizes() {
  echo "## quantized files: $1"
  for v in original pooled_rows pooled_cols; do
    for s in $SEG/*/vector_storage-$v; do
      echo "$v $(basename $(dirname $s)) $(du -cb $s/quantized* 2>/dev/null | tail -1 | cut -f1) B"
    done
  done
}
settle() {  # ZFS frees a deleted segment some seconds late (T2 step 7a)
  while [ "$(zfs list -Hp -o used wdtest/qdrant-tq)" -gt 107374182400 ]; do sleep 10; done
  echo "zfs settled: $(zfs list -H -o used,avail wdtest/qdrant-tq)"
}
fail() { echo "STEP FAILED: $*"; state failed; echo "## end rc=1"; exit 1; }
py() { runuser -u $U -- $PY -W ignore "$@"; }
perf_runs() {   # $1 = label, $2 = variants for perf stat
  P=$(tqpid)
  echo "## numastat $1"; numastat -p $P | tail -4
  for V in $2; do
    py t4_bench.py "$1" --load 45 $V &
    L=$!
    sleep 10
    echo "## perf stat $1 K3 $V (20 s, 8 clients)"
    perf stat -e cycles,instructions,task-clock -p $P -- sleep 20 2>&1 | grep -E 'cycles|instructions|task-clock|elapsed'
    if [ $V = nors ]; then
      perf record -F 499 -g -p $P -o $OUT/perf-$1.data -- sleep 10 >/dev/null 2>&1
      echo "## perf top symbols $1 K3 nors"
      perf report -i $OUT/perf-$1.data --stdio --no-children --sort symbol 2>/dev/null | grep -E '^ +[0-9]' | head -12 | cut -c1-200
    fi
    wait $L
  done
}
measure() {     # $1 = label, $2 = variants (comma list), $3 = perf variants
  state "$1 before measure"
  sizes "$1"
  py t4_bench.py "$1" "$2" || fail "t4_bench.py $1"
  perf_runs "$1" "${3:-nors}"
}
wait_green() {  # after a restart the status is grey until an update (c240 notes)
  S=$(curl -s 127.0.0.1:6343/collections/tq50k | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["status"])')
  if [ "$S" = grey ]; then
    curl -s -X PATCH -H Content-Type:application/json 127.0.0.1:6343/collections/tq50k -d '{"optimizers_config": {}}'; echo
  fi
  until curl -s 127.0.0.1:6343/collections/tq50k | grep -q '"status":"green"'; do sleep 10; done
  echo "green $(date -Is) (was $S)"
}
patch() {       # $1 = label, $2 = config of original
  py t2_patch.py "$1" original "$2" || fail "t2_patch.py $1"
  settle
}
restart_cold() {   # empty the ARC and page cache of pool wdtest only
  docker stop qdrant-tq >/dev/null || return 1
  zpool export wdtest || return 1
  zpool import -d /dev/disk/by-id wdtest || return 1
  docker start qdrant-tq >/dev/null || return 1
  echo 0 > /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' qdrant-tq).scope/memory.swap.max
  until curl -sf -m 5 127.0.0.1:6343/readyz >/dev/null; do sleep 5; done
  echo "restarted cold $(date -Is), ARC size $(awk '$1=="size"{print $3}' /proc/spl/kstat/zfs/arcstats)"
}

# Wait for T3 (it changes the same collection).
while systemctl is-active --quiet tq-t3; do sleep 60; done
tail -1 $D/results-2026-12-03/t3.log | grep -q '^## end rc=0' || { echo "T3 did not end with rc=0" > $OUT/t4.log; exit 1; }

{
  cd "$D" || exit 1
  conditions
  state start
  echo "## G2";  py t4_bench.py g2 || fail g2
  echo "## O0: binary (production)"
  measure O0 nors,rs1,rs2,rs5,rs20 "nors rs2"
  echo "## O0 cold"
  for V in nors rs1 rs2 rs5; do
    restart_cold || fail "restart_cold $V"
    py t4_bench.py O0 --cold $V || fail "cold $V"
  done
  wait_green
  state "after cold"
  for c in "O5 scalar8bits" "O6 scalar4bits"; do
    set -- $c
    echo "## $1: binary, query_encoding $2"
    patch "T4-$1-$2" "{\"binary\": {\"always_ram\": true, \"query_encoding\": \"$2\"}}"
    measure "$1" nors
  done
  i=1
  for b in bits1 bits1_5 bits2 bits4; do
    echo "## O$i: TurboQuant $b"
    patch "T4-O$i-$b" "{\"turbo\": {\"bits\": \"$b\", \"always_ram\": true}}"
    measure "O$i" nors
    i=$((i + 1))
  done
  echo "## back to O0"
  patch T4-back '{"binary": {"always_ram": true}}'
  py t2_patch.py baseline-check || fail baseline-check
  state end
  echo "## end rc=0"
} > "$OUT/t4.log" 2>&1
chown -R $U "$OUT" $D/t4_*.json*
