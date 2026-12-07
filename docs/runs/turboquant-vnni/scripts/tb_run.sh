#!/bin/sh
# TB: test of the GATED MaxSim option A (binary "optg") on tq50k (qdrant-tq,
# pool wdtest). Same method as ta_run.sh; the helper functions are the same.
#
#   sudo systemd-run --unit=tq-tb --collect sh /home/<user>/tq-t2/tb_run.sh
#
# The gate: the new loop (one score_points call per query row) only when the
# storage scores the run with a batch kernel (TurboQuant in RAM or mmap);
# else the old per-pair loop. Expected: binary and int8 as stock, bits2 K3
# as opta, bits2 K2 faster than stock.
#
# tq50k is binary now (end of TA), so:
# Part 1: binary (no rebuild). Measure stock, optg, stock, optg.
# Part 2: original -> TurboQuant bits2, always_ram true (rebuild, official
#   binary). Measure stock, optg, opta, stock, optg.
# Part 3: original -> binary (rebuild, official binary). Baseline check,
#   ta_ties.py TB1 TB2.
#
# Only qdrant-tq and pool wdtest change. Production Qdrant gets no request.
set -u
U=<user>
D=/home/$U/tq-t2
B=/home/$U/tq-build/bin
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-04
LOG=$OUT/tb.log
mkdir -p $OUT

tqpid() {
  ID=$(docker inspect -f '{{.Id}}' qdrant-tq)
  for p in $(pgrep -x qdrant); do grep -q "$ID" /proc/$p/cgroup && echo $p; done
}
state() {
  echo "## state: $1"; date -Is
  free -g | sed -n 2,3p
  zfs list -H -o name,used,avail wdtest/qdrant-tq
  curl -s 127.0.0.1:6343/collections/tq50k | python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; print("tq50k", r["status"], r["optimizer_status"], r["segments_count"], r["indexed_vectors_count"])'
  P=$(tqpid); [ -n "$P" ] && grep -E '^(Rss|Pss_Anon|Pss_File|Anonymous|Swap):' /proc/$P/smaps_rollup | tr -s ' ' | tr '\n' ' '; echo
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
use_bin() {   # $1 = official | stock | opta | optg
  docker stop qdrant-tq >/dev/null || return 1
  docker cp $B/qdrant-$1 qdrant-tq:/qdrant/qdrant || return 1
  docker start qdrant-tq >/dev/null || return 1
  echo 0 > /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' qdrant-tq).scope/memory.swap.max
  until curl -sf -m 5 127.0.0.1:6343/readyz >/dev/null; do sleep 5; done
  wait_green
  echo "binary $1: $(docker exec qdrant-tq sha256sum /qdrant/qdrant | cut -c1-16) $(date -Is)"
}
perf_runs() {   # $1 = label
  P=$(tqpid)
  echo "## numastat $1"; numastat -p $P | tail -4
  py t4_bench.py "$1" --load 45 nors &
  L=$!
  sleep 10
  echo "## perf stat $1 K3 nors (20 s, 8 clients)"
  perf stat -e cycles,instructions,task-clock -p $P -- sleep 20 2>&1 | grep -E 'cycles|instructions|task-clock|elapsed'
  perf record -F 499 -g -p $P -o $OUT/perf-$1.data -- sleep 10 >/dev/null 2>&1
  echo "## perf top symbols $1 K3 nors"
  perf report -i $OUT/perf-$1.data --stdio --no-children --sort symbol 2>/dev/null | grep -E '^ +[0-9]' | head -14 | cut -c1-220
  wait $L
}
measure() {     # $1 = binary, $2 = label
  use_bin "$1" || fail "use_bin $1"
  state "$2 before measure"
  py t4_bench.py "$2" nors || fail "t4_bench $2"
  perf_runs "$2"
}

{
  cd "$D" || exit 1
  echo "## TB $(date -Is)"
  for b in official stock opta optg; do [ -x $B/qdrant-$b ] || fail "missing $B/qdrant-$b"; done
  sha256sum $B/qdrant-*
  state start

  echo "## part 1: binary, always_ram true (no rebuild)"
  measure stock TB1-stock
  measure optg  TB1-optg
  measure stock TB1-stock-r
  measure optg  TB1-optg-r

  echo "## part 2: TurboQuant bits2, always_ram true"
  use_bin official || fail "use_bin official"
  py t2_patch.py TB-bits2 original '{"turbo": {"bits": "bits2", "always_ram": true}}' || fail patch
  settle
  measure stock TB2-stock
  measure optg  TB2-optg
  measure opta  TB2-opta
  measure stock TB2-stock-r
  measure optg  TB2-optg-r

  echo "## part 3: back to binary, official binary, baseline check"
  use_bin official || fail "use_bin official"
  py t2_patch.py TB-back original '{"binary": {"always_ram": true}}' || fail patch
  settle
  wait_green
  py t2_patch.py baseline-check || fail baseline-check
  py ta_ties.py TB1 TB2
  state end
  echo "## end rc=0"
} >> "$LOG" 2>&1
chown -R $U "$OUT" $D/t4_*.json*
