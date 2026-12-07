#!/bin/sh
# TP: profile of the cold split query on NVMe. Runs after TF, on the TF
# layout (qdrant-pf on nvtest = NVMe, qdrant-tq on wdtest = WD HDDs), in a
# systemd unit:
#
#   sudo systemd-run --unit=tq-tp --collect sh /home/<user>/tq-t2/tp_run.sh
#
# Each pass = the 50 queries of Xp (tp_bench.py), 1 client.
#   0. preflight: each perf command runs for 1 s; any error stops the run.
#   1. cold-light: cold restart (as TF); query timestamps, perf stat per
#      Qdrant process, diskstats sampler (2 ms), snapshots before and after
#      (ARC, zpool iostat -l/-w/-r/-q, vmstat, cpuidle, per-thread schedstat).
#   2. cold-full: cold restart; the same, plus three perf recordings:
#        trace  system-wide sched_switch/wakeup + block issue/complete of the
#               pool disks (no stacks): on-CPU, off-CPU, run-queue wait per
#               thread; device time and queue depth per I/O
#        block  the stack of each switch-out of a Qdrant thread (cgroup of
#               each container): why a thread waits
#        cpu    system-wide CPU samples at 499 Hz with stacks: where the CPU
#               time goes, also in the ZFS kernel threads
#   3. warm-full: directly after 2, the same instrumentation (data now in
#      ARC and page cache): the CPU-only baseline.
#   4. warm-light: timestamps and counters only (the overhead of perf in
#      warm).
# cold-light against cold-full gives the overhead of the perf recordings.
#
# Only reads tq50k and tq50k_pooled. No collection, pool property, host
# setting or production service changes. Restarts qdrant-tq and qdrant-pf
# 2 times with an export and import of wdtest and nvtest, as TF. tank gets
# no I/O. Output: ~/tq-t2/results-2026-12-07/tp/ on the root disk (perf data
# files stay there; text exports are made while the containers run, so
# that perf finds the Qdrant symbols).
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
R=$D/results-2026-12-07
OUT=$R/tp
LOG=$OUT/tp.log
mkdir -p "$OUT"
chown $U "$R" "$OUT"

fail() { echo "STEP FAILED: $*"; echo "## end rc=1"; exit 1; }
py() { runuser -u $U -- $PY -W ignore "$@"; }
qpid() { docker top "$1" -eo pid,comm | awk '$2=="qdrant"{print $1}'; }
cg() { echo "system.slice/docker-$(docker inspect -f '{{.Id}}' "$1").scope"; }
devt() { awk -F: '{print $1*1048576+$2}' /sys/block/$1/dev; }
green() {   # $1 = port, $2 = collection
  until curl -s 127.0.0.1:$1/collections/$2 | grep -q '"status":"green"'; do sleep 10; done
}

restart_cold() {   # the same as tf_run.sh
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

snap() {   # $1 = file prefix
  # NOTE: the run of 2026-12-07 used `P` here, which overwrote the `P` of
  # pass(); the pass files got the names <label>-before.* and export_perf
  # found nothing (tp_export.sh made the exports by hand). Fixed: `S`.
  S=$OUT/$1
  cat /proc/spl/kstat/zfs/arcstats > $S.arcstats
  for o in l w r q; do zpool iostat -pv -$o wdtest nvtest > $S.zpool-$o 2>&1; done
  cat /proc/diskstats > $S.diskstats
  cat /proc/vmstat > $S.vmstat
  grep -H . /sys/devices/system/cpu/cpu[0-9]*/cpuidle/state[0-9]*/name \
            /sys/devices/system/cpu/cpu[0-9]*/cpuidle/state[0-9]*/usage \
            /sys/devices/system/cpu/cpu[0-9]*/cpuidle/state[0-9]*/time > $S.cpuidle
  for c in qdrant-pf qdrant-tq; do
    p=$(qpid $c)
    cat /proc/$p/status > $S.$c.status
    grep -H . /proc/$p/task/*/comm /proc/$p/task/*/schedstat > $S.$c.threads
  done
}

perf_all() {   # $1 = output prefix, then the command after `--` (preflight) or nothing
  P=$1; shift
  perf record -q -a -k CLOCK_MONOTONIC -o $P.trace.data \
    -e sched:sched_switch -e sched:sched_wakeup -e sched:sched_wakeup_new \
    -e block:block_rq_issue --filter "$DEVF" \
    -e block:block_rq_complete --filter "$DEVF" "$@" & R1=$!
  perf record -q -a -k CLOCK_MONOTONIC -g -o $P.block.data \
    -e sched:sched_switch,sched:sched_switch -G "$CGPF,$CGTQ" "$@" & R2=$!
  perf record -q -a -k CLOCK_MONOTONIC -g -F 499 -o $P.cpu.data "$@" & R3=$!
}

export_perf() {   # $1 = file prefix; text exports while the containers run
  P=$OUT/$1
  perf script -i $P.trace.data -F comm,pid,tid,cpu,time,event,trace --ns 2>/dev/null | gzip > $P.trace.txt.gz
  perf script -i $P.block.data -F comm,pid,tid,time,event,trace,ip,sym --ns 2>/dev/null | gzip > $P.block.txt.gz
  perf script -i $P.cpu.data -F comm,pid,tid,cpu,time,ip,sym,dso --ns 2>/dev/null | gzip > $P.cpu.txt.gz
  perf report -i $P.cpu.data --stdio --no-children --sort comm,dso,sym -g none --percent-limit 0.2 > $P.cpu-report.txt 2>/dev/null
  perf sched timehist -i $P.trace.data -s > $P.timehist-summary.txt 2>/dev/null
  perf sched timehist -i $P.trace.data -p "$(qpid qdrant-pf),$(qpid qdrant-tq)" 2>/dev/null | gzip > $P.timehist.txt.gz
}

pass() {   # $1 = label, $2 = light | full
  L=$1; P=$OUT/$L
  PF=$(qpid qdrant-pf); TQ=$(qpid qdrant-tq)
  echo "## pass $L ($2) $(date -Is): qdrant-pf pid $PF, qdrant-tq pid $TQ"
  snap $L-before
  $PY $D/tp_sample.py $P.dsample $DISKS & SP=$!
  perf stat -e task-clock,context-switches,cpu-migrations,page-faults,major-faults,minor-faults,cycles,instructions \
    -p $PF -o $P.stat-pf & S1=$!
  perf stat -e task-clock,context-switches,cpu-migrations,page-faults,major-faults,minor-faults,cycles,instructions \
    -p $TQ -o $P.stat-tq & S2=$!
  PIDS="$SP $S1 $S2"
  if [ "$2" = full ]; then
    perf_all $P
    PIDS="$PIDS $R1 $R2 $R3"
  fi
  sleep 3
  if ! py $D/tp_bench.py $L $P.queries.jsonl; then
    kill -INT $PIDS; wait; fail "bench $L"
  fi
  sleep 1
  kill -INT $PIDS
  wait
  snap $L-after
  [ "$2" = full ] && export_perf $L
  echo "pass $L done $(date -Is)"
}

{
  cd "$D" || exit 1
  echo "## TP $(date -Is)"
  echo "scripts: $(sha256sum tp_run.sh tp_bench.py tp_sample.py | cut -c1-16 | tr '\n' ' ')"
  echo "binary qdrant-tq $(docker exec qdrant-tq sha256sum /qdrant/qdrant | cut -c1-16)," \
       "qdrant-pf $(docker exec qdrant-pf sha256sum /qdrant/qdrant | cut -c1-16)"
  DISKS=$(zpool status -LP wdtest nvtest | awk '$1 ~ /^\/dev\//{sub("/dev/","",$1); print $1}' \
          | sed -E 's/p?[0-9]+$//' | sort -u | tr '\n' ' ')
  DEVF=""
  for d in $DISKS; do DEVF="${DEVF:+$DEVF || }dev == $(devt $d)"; done
  CGPF=$(cg qdrant-pf); CGTQ=$(cg qdrant-tq)
  echo "disks: $DISKS; block filter: $DEVF"
  echo "cgroups: $CGPF $CGTQ"
  echo "kernel $(uname -r); $(perf version)"
  echo "cpuidle disable (state: CPUs disabled):"
  grep -H . /sys/devices/system/cpu/cpu[0-9]*/cpuidle/state[0-9]*/disable \
    | sed -E 's|.*/(state[0-9]+)/disable:|\1 |' | sort | uniq -c
  echo "governor $(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor)," \
       "EPP $(cat /sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference)"
  free -g | sed -n 2p
  zfs get -H -o name,property,value recordsize,compression,primarycache,prefetch nvtest/qdrant-pf wdtest/qdrant-tq

  echo "## preflight"
  perf_all $OUT/pre -- sleep 1
  wait $R1 && wait $R2 && wait $R3 || fail "perf preflight"
  perf stat -e task-clock,major-faults -p $(qpid qdrant-pf) -o $OUT/pre.stat -- sleep 1 || fail "perf stat preflight"
  ls -la $OUT/pre.*
  rm -f $OUT/pre.*
  echo "preflight ok"

  echo "## cold-light"
  restart_cold || fail "restart_cold 1"
  pass cold-light light
  echo "## cold-full"
  restart_cold || fail "restart_cold 2"
  pass cold-full full
  echo "## warm-full"
  pass warm-full full
  echo "## warm-light"
  pass warm-light light
  du -sh $OUT
  echo "## end rc=0 $(date -Is)"
} >> "$LOG" 2>&1
chown -R $U "$OUT"
