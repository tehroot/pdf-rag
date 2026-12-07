#!/bin/sh
# T3: the pooled matrix on tq50k (qdrant-tq on pool wdtest).
#
#   sudo systemd-run --unit=tq-t3 --collect sh /home/<user>/tq-t2/t3_run.sh
#
# P0  production: int8 scalar, always_ram (collection level; no per-vector config)
# P1  TurboQuant bits4    P2 bits2    P3 bits1_5    P4 bits1   (always_ram)
# The config goes on pooled_rows AND pooled_cols in one PATCH (one rebuild).
# `original` stays binary. At the end both go back to "Disabled" (= P0) and
# the baseline check runs.
#
# Per config: t3_bench.py (quality + latency, variants rs1 / rs2 / nors),
# then perf: `perf stat` for the 8-client service load with rs2 and with
# nors, and `perf record` with nors (the hot function: TurboQuant scoring
# must show dotprod_raw_avx512_vnni for P1-P4, F5). Also numastat and the
# size of the quantized files.
#
# Only qdrant-tq changes. Production Qdrant gets no request.
# Not in this script: the NUMA series (instance pinned to socket 0); it
# needs the container made again with --cpuset-cpus/--cpuset-mems.
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-03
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
  for v in pooled_rows pooled_cols original; do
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
perf_runs() {   # $1 = label
  P=$(tqpid)
  echo "## numastat $1"; numastat -p $P | tail -4
  for V in rs2 nors; do
    py t3_bench.py "$1" --load 45 $V &
    L=$!
    sleep 10
    echo "## perf stat $1 $V (20 s, 8 clients)"
    perf stat -e cycles,instructions,task-clock -p $P -- sleep 20 2>&1 | grep -E 'cycles|instructions|task-clock|elapsed'
    if [ $V = nors ]; then
      perf record -F 499 -g -p $P -o $OUT/perf-$1.data -- sleep 10 >/dev/null 2>&1
      echo "## perf top symbols $1 nors"
      perf report -i $OUT/perf-$1.data --stdio --no-children --sort symbol 2>/dev/null | grep -E '^ +[0-9]' | head -12
    fi
    wait $L
  done
}
measure() {     # $1 = label
  state "$1 before measure"
  sizes "$1"
  py t3_bench.py "$1" || fail "t3_bench.py $1"
  perf_runs "$1"
}
patch() {       # $1 = label, $2 = config
  py t2_patch.py "$1" pooled_rows,pooled_cols "$2" || fail "t2_patch.py $1"
  settle
}

{
  cd "$D" || exit 1
  conditions
  state start
  echo "## reference";  py t3_bench.py reference || fail reference
  echo "## P0";         measure P0
  i=1
  for b in bits4 bits2 bits1_5 bits1; do
    echo "## P$i: TurboQuant $b"
    patch "T3-P$i-$b" "{\"turbo\": {\"bits\": \"$b\", \"always_ram\": true}}"
    measure "P$i"
    i=$((i + 1))
  done
  echo "## back to P0"
  patch T3-back Disabled
  py t2_patch.py baseline-check || fail baseline-check
  state end
  echo "## end rc=0"
} > "$OUT/t3.log" 2>&1
chown -R $U "$OUT" $D/t3_*.json*
