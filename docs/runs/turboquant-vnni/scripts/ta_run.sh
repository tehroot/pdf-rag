#!/bin/sh
# TA: test of MaxSim option A (maxsim-option-a.md) on tq50k (qdrant-tq, pool wdtest).
#
#   sudo systemd-run --unit=tq-ta --collect sh /home/<user>/tq-t2/ta_run.sh
#
# Three Qdrant binaries, put into the qdrant-tq container with `docker cp`
# while it is stopped (the container keeps its volumes, ports and limits):
#   official  the binary of the image qdrant/qdrant:v1.19.2 (saved first)
#   stock     v1.19.2 built here from source (ta_build.sh), no change
#   opta      v1.19.2 built the same way, with the option A patch
# stock against opta isolates the patch; official against stock checks the
# local build.
#
# Part 1: original -> TurboQuant bits2, always_ram true (the O3 config of T4).
#   Measure official, stock, opta, stock, opta (the repeats show the noise).
# Part 2: original -> binary, always_ram true (the production config).
#   Measure official, stock, opta (option A changes only the loop order here:
#   binary has no batch score_points in 1.19.2).
# End: official binary back in the container, baseline check.
#
# A measurement = t4_bench.py LABEL nors (K3 warm quality with scores, K3 at
# 1/8/16 clients, K2 at 1/8/16 clients) + perf stat and perf record under
# 8-client K3 load. ta_compare.py then checks that the K3 and K2 results
# (ids and scores) are equal between the binaries.
#
# Only qdrant-tq and pool wdtest change. Production Qdrant gets no request.
set -u
U=<user>
D=/home/$U/tq-t2
B=/home/$U/tq-build/bin
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-04
LOG=$OUT/ta.log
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
use_bin() {   # $1 = official | stock | opta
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
  echo "## TA $(date -Is)"
  for b in stock opta; do [ -x $B/qdrant-$b ] || fail "missing $B/qdrant-$b"; done
  if [ ! -x $B/qdrant-official ]; then
    docker cp qdrant-tq:/qdrant/qdrant $B/qdrant-official || fail "save official binary"
  fi
  sha256sum $B/qdrant-*
  state start

  echo "## part 1: TurboQuant bits2, always_ram true"
  use_bin official || fail "use_bin official"
  py t2_patch.py TA-bits2 original '{"turbo": {"bits": "bits2", "always_ram": true}}' || fail patch
  settle
  measure official TA2-official
  measure stock    TA2-stock
  measure opta     TA2-opta
  measure stock    TA2-stock-r
  measure opta     TA2-opta-r

  echo "## part 2: binary, always_ram true"
  use_bin official || fail "use_bin official"
  py t2_patch.py TA-back original '{"binary": {"always_ram": true}}' || fail patch
  settle
  measure official TA1-official
  measure stock    TA1-stock
  measure opta     TA1-opta

  echo "## end: official binary, baseline check"
  use_bin official || fail "use_bin official"
  py t2_patch.py baseline-check || fail baseline-check
  py ta_compare.py || echo "ta_compare.py: differences found (see above)"
  state end
  echo "## end rc=0"
} >> "$LOG" 2>&1
chown -R $U "$OUT" $D/t4_*.json*
