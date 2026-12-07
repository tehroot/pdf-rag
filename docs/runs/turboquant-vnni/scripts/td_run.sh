#!/bin/sh
# TD: scaling test. How do q/s, latency and the clock change from 1 to 96
# clients, stock against optg (gated option A), on tq50k bits2? And how
# much does the second socket add?
#
#   sudo systemd-run --unit=tq-td --collect sh /home/<user>/tq-t2/td_run.sh
#
# Per binary (stock, optg, stock, optg):
#   1. the binary into qdrant-tq; t4_bench.py LABEL nors (the TB/TC
#      measurement; it also warms the caches).
#   2. K3, then K2: td_scale.py at 1 2 4 8 16 24 32 48 64 96 clients
#      (10 s warm, 30 s measured). In each step, 13 s after the start,
#      20 s of perf stat on the Qdrant process (6 events, so that no
#      multiplexing is expected; license 0 = cycles - L1 - L2) and the host
#      CPU busy share from /proc/stat.
#   3. One socket: all Qdrant threads pinned to node 0 (CPUs 0-23,48-71)
#      with taskset (runtime only; the next restart clears it). K3 and K2
#      at 24 and 48 clients. Then back to all CPUs.
# Then: official binary, original -> binary (rebuild), baseline check.
#
# Only qdrant-tq and pool wdtest change. Production Qdrant gets no request,
# but at 64-96 clients the host CPUs are full, so production is slower then.
set -u
U=<user>
D=/home/$U/tq-t2
B=/home/$U/tq-build/bin
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-04
LOG=$OUT/td.log
EV=cycles,ref-cycles,instructions,task-clock,core_power.lvl1_turbo_license,core_power.lvl2_turbo_license
CL="1 2 4 8 16 24 32 48 64 96"
NODE0=0-23,48-71

tqpid() {
  ID=$(docker inspect -f '{{.Id}}' qdrant-tq)
  for p in $(pgrep -x qdrant); do grep -q "$ID" /proc/$p/cgroup && echo $p; done
}
fail() { echo "STEP FAILED: $*"; echo "## end rc=1"; exit 1; }
py() { runuser -u $U -- $PY -W ignore "$@"; }
settle() {
  while [ "$(zfs list -Hp -o used wdtest/qdrant-tq)" -gt 107374182400 ]; do sleep 10; done
  echo "zfs settled: $(zfs list -H -o used,avail wdtest/qdrant-tq)"
}
wait_green() {
  until curl -s 127.0.0.1:6343/collections/tq50k | grep -q '"status":"green"'; do sleep 10; done
  echo "green $(date -Is)"
}
use_bin() {   # $1 = official | stock | optg
  docker stop qdrant-tq >/dev/null || return 1
  docker cp $B/qdrant-$1 qdrant-tq:/qdrant/qdrant || return 1
  docker start qdrant-tq >/dev/null || return 1
  echo 0 > /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' qdrant-tq).scope/memory.swap.max
  until curl -sf -m 5 127.0.0.1:6343/readyz >/dev/null; do sleep 5; done
  wait_green
  echo "binary $1: $(docker exec qdrant-tq sha256sum /qdrant/qdrant | cut -c1-16) $(date -Is)"
}
busy() { head -1 /proc/stat | awk '{print $2+$3+$4+$7+$8, $2+$3+$4+$5+$6+$7+$8+$9}'; }
step() {      # $1 = label, $2 = K3 | K2, $3 = clients
  py td_scale.py "$1" "$2" "$3" 10 30 &
  L=$!
  sleep 13
  B0=$(busy)
  echo "## perf $1 $2 $3"
  perf stat -e $EV -p $P -- sleep 20 2>&1 | grep -E '[0-9]' | grep -v '^$'
  B1=$(busy)
  echo "$B0 $B1" | awk '{printf "host busy %.1f %% of 96 CPUs\n", 100*($3-$1)/($4-$2)}'
  wait $L || fail "td_scale $1 $2 $3"
}
binary_run() {  # $1 = binary, $2 = label
  use_bin "$1" || fail "use_bin $1"
  P=$(tqpid)
  echo "threads $(ls /proc/$P/task | wc -l)"
  py t4_bench.py "$2" nors || fail "t4_bench $2"
  for k in K3 K2; do for c in $CL; do step "$2" $k $c; done; done
  echo "## one socket (node 0) $2"
  taskset -a -cp $NODE0 $P >/dev/null || fail "taskset $NODE0"
  taskset -cp $P
  for k in K3 K2; do for c in 24 48; do step "$2-s1" $k $c; done; done
  taskset -a -cp 0-95 $P >/dev/null || fail "taskset 0-95"
  taskset -cp $P
  numastat -p $P | tail -4
}

{
  cd "$D" || exit 1
  echo "## TD $(date -Is)"
  for b in official stock optg; do [ -x $B/qdrant-$b ] || fail "missing $B/qdrant-$b"; done
  echo "governor $(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor)," \
       "no_turbo $(cat /sys/devices/system/cpu/intel_pstate/no_turbo)," \
       "EPP $(cat /sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference 2>/dev/null)," \
       "nmi_watchdog $(cat /proc/sys/kernel/nmi_watchdog)"
  uptime

  echo "## bits2"
  use_bin official || fail "use_bin official"
  py t2_patch.py TD-bits2 original '{"turbo": {"bits": "bits2", "always_ram": true}}' || fail patch
  settle
  binary_run stock TD-stock
  binary_run optg  TD-optg
  binary_run stock TD-stock-r
  binary_run optg  TD-optg-r

  echo "## back to binary, official binary, baseline check"
  use_bin official || fail "use_bin official"
  py t2_patch.py TD-back original '{"binary": {"always_ram": true}}' || fail patch
  settle
  wait_green
  py t2_patch.py baseline-check || fail baseline-check
  echo "## end rc=0"
} >> "$LOG" 2>&1
chown -R $U "$OUT" $D/t4_*.json* $D/td_*.json*
