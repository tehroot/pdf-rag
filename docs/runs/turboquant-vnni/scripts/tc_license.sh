#!/bin/sh
# TC: why does the clock fall (2.11 -> 1.76 GHz) with the TurboQuant batch
# kernel? Reads the AVX-512 frequency-license counters of Cascade Lake under
# the 8-client K3 load, stock against optg (gated option A), on tq50k bits2.
#
#   sudo systemd-run --unit=tq-tc --collect sh /home/<user>/tq-t2/tc_license.sh
#
# Counters (perf stat -p <qdrant pid>, 20 s, 10 s into a 45 s load):
#   cycles, ref-cycles   actual clock = cycles / ref-cycles x 2.1 GHz (TSC)
#   instructions, task-clock
#   core_power.lvl0_turbo_license   core cycles in license level 0 (scalar, SSE, light AVX2)
#   core_power.lvl1_turbo_license   level 1 (heavy AVX2, light AVX-512)
#   core_power.lvl2_turbo_license   level 2 (heavy AVX-512)
#   core_power.throttle             core cycles the core is throttled
# Also the CPU frequency settings (governor, no_turbo, EPP), read only.
#
# Steps: official binary, original -> bits2 (rebuild), then stock, optg,
# stock, optg; then official binary, original -> binary (rebuild), baseline
# check. Only qdrant-tq and pool wdtest change. Production gets no request.
set -u
U=<user>
D=/home/$U/tq-t2
B=/home/$U/tq-build/bin
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-04
LOG=$OUT/tc.log
EV=cycles,ref-cycles,instructions,task-clock,core_power.lvl0_turbo_license,core_power.lvl1_turbo_license,core_power.lvl2_turbo_license,core_power.throttle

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
license() {   # $1 = binary, $2 = label
  use_bin "$1" || fail "use_bin $1"
  P=$(tqpid)
  py t4_bench.py "$2" nors || fail "t4_bench $2"   # the TA/TB measurement; also warms the caches
  py t4_bench.py "$2" --load 45 nors &
  L=$!
  sleep 10
  echo "## perf stat $2 K3 nors (20 s, 8 clients)"
  perf stat -e $EV -p $P -- sleep 20 2>&1 | grep -E '[0-9]' | grep -v '^$'
  wait $L
}

{
  cd "$D" || exit 1
  echo "## TC $(date -Is)"
  for b in official stock optg; do [ -x $B/qdrant-$b ] || fail "missing $B/qdrant-$b"; done
  echo "governor $(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor)," \
       "no_turbo $(cat /sys/devices/system/cpu/intel_pstate/no_turbo)," \
       "max $(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq) kHz," \
       "EPP $(cat /sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference 2>/dev/null)"
  grep -m1 'model name' /proc/cpuinfo

  echo "## bits2"
  use_bin official || fail "use_bin official"
  py t2_patch.py TC-bits2 original '{"turbo": {"bits": "bits2", "always_ram": true}}' || fail patch
  settle
  license stock TC2-stock
  license optg  TC2-optg
  license stock TC2-stock-r
  license optg  TC2-optg-r

  echo "## back to binary, official binary, baseline check"
  use_bin official || fail "use_bin official"
  py t2_patch.py TC-back original '{"binary": {"always_ram": true}}' || fail patch
  settle
  wait_green
  py t2_patch.py baseline-check || fail baseline-check
  echo "## end rc=0"
} >> "$LOG" 2>&1
chown -R $U "$OUT" $D/t4_*.json*
