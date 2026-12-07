#!/bin/sh
# TE: does the energy preference (EPP) hold the clock low at a low load?
# TD: with EPP balance_performance, the clock rises with the load (stock
# 2.11 -> 2.35 GHz, optg 1.76 -> 2.00 GHz). Here: the same steps with EPP
# balance_performance and EPP performance, in the same bits2 session.
#
#   sudo systemd-run --unit=tq-te --collect sh /home/<user>/tq-t2/te_epp.sh
#
# EPP is an OS setting (intel_pstate, HWP), per CPU, at runtime; no reboot.
# It changes for the whole host (production too). The trap sets all 96
# CPUs back to balance_performance at the end, also after a failure.
#
# Steps: official binary, original -> bits2 (rebuild). Then for stock,
# optg (EPP order bp -> perf) and stock, optg (order perf -> bp):
# binary into qdrant-tq, a warm load (td_scale K3 and K2, 8 clients), then
# per EPP: K3 and K2 at 1, 8, 32, 96 clients (td_scale.py, 10 s warm, 30 s
# measured) with perf stat (6 events, the attach is tried up to 3 times).
# Then official binary, original -> binary (rebuild), baseline check.
# Only qdrant-tq and pool wdtest change. Production gets no request.
set -u
U=<user>
D=/home/$U/tq-t2
B=/home/$U/tq-build/bin
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-04
LOG=$OUT/te.log
EV=cycles,ref-cycles,instructions,task-clock,core_power.lvl1_turbo_license,core_power.lvl2_turbo_license
CL="1 8 32 96"
EPPF=/sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference

set_epp() {   # $1 = balance_performance | performance
  for f in $EPPF; do echo "$1" > "$f"; done
  echo "EPP $1: $(cat $EPPF | sort | uniq -c | tr -s ' ' | tr '\n' ';') $(date -Is)"
}
trap 'set_epp balance_performance >> "$LOG" 2>&1' EXIT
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
  for t in 1 2 3; do
    O=$(perf stat -e $EV -p $P -- sleep 20 2>&1)
    echo "$O" | grep -q ref-cycles && break
    echo "perf attach failed (try $t)"
  done
  echo "$O" | grep -E '[0-9]' | grep -v -e '^$' -e 'Ignored open failure'
  B1=$(busy)
  echo "$B0 $B1" | awk '{printf "host busy %.1f %% of 96 CPUs\n", 100*($3-$1)/($4-$2)}'
  wait $L || fail "td_scale $1 $2 $3"
}
epp_steps() {   # $1 = label, $2 = EPP
  set_epp "$2"
  [ "$(cat $EPPF | sort -u)" = "$2" ] || fail "EPP is not $2 on all CPUs"
  sleep 5
  for k in K3 K2; do for c in $CL; do step "$1-$3" $k $c; done; done
}
binary_run() {  # $1 = binary, $2 = label, $3 = first EPP, $4 = second EPP
  use_bin "$1" || fail "use_bin $1"
  P=$(tqpid)
  py td_scale.py "$2-warm" K3 8 5 20 || fail "warm $2"
  py td_scale.py "$2-warm" K2 8 5 40 || fail "warm $2"
  epp_steps "$2" "$3" "$(echo $3 | cut -c1-4)"
  epp_steps "$2" "$4" "$(echo $4 | cut -c1-4)"
}

{
  cd "$D" || exit 1
  echo "## TE $(date -Is)"
  for b in official stock optg; do [ -x $B/qdrant-$b ] || fail "missing $B/qdrant-$b"; done
  echo "governor $(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor)," \
       "no_turbo $(cat /sys/devices/system/cpu/intel_pstate/no_turbo)," \
       "hwp_dynamic_boost $(cat /sys/devices/system/cpu/intel_pstate/hwp_dynamic_boost)," \
       "EPB $(cat /sys/devices/system/cpu/cpu0/power/energy_perf_bias)"
  echo "EPP at start: $(cat $EPPF | sort | uniq -c | tr -s ' ' | tr '\n' ';')"

  echo "## bits2"
  use_bin official || fail "use_bin official"
  py t2_patch.py TE-bits2 original '{"turbo": {"bits": "bits2", "always_ram": true}}' || fail patch
  settle
  binary_run stock TE-stock   balance_performance performance
  binary_run optg  TE-optg    balance_performance performance
  binary_run stock TE-stock-r performance balance_performance
  binary_run optg  TE-optg-r  performance balance_performance
  set_epp balance_performance

  echo "## back to binary, official binary, baseline check"
  use_bin official || fail "use_bin official"
  py t2_patch.py TE-back original '{"binary": {"always_ram": true}}' || fail patch
  settle
  wait_green
  py t2_patch.py baseline-check || fail baseline-check
  echo "## end rc=0"
} >> "$LOG" 2>&1
chown -R $U "$OUT" $D/t4_*.json* $D/td_*.json*
