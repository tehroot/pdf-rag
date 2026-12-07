#!/bin/sh
# T2 part 2 after the power cut of 2026-12-02 about 21:40 (during step 6b).
# G1 and step 6a are done. The 6b PATCH ("Disabled" on pooled_rows) was
# saved in the collection config before the cut, so 6b is resumed with
# no new PATCH. Then 7a, 7b and the baseline check, as in t2_part2.sh.
#
#   sudo systemd-run --unit=tq-t2c --collect sh /home/<user>/tq-t2/t2_part2_resume.sh
#
# Also: memory.swap.max = 0 on qdrant-tq (the user decided on 2026-12-02
# to keep swap at 0; production got the same limit by hand). The state
# lines log swap-out pages and free memory per NUMA node, to find why
# swap still occurred with vm.swappiness = 1.
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
OUT=$D/results-2026-12-02
CG=/sys/fs/cgroup/system.slice

state() {
  echo "## state: $1"; date -Is
  free -g | sed -n 2,3p
  for n in /sys/devices/system/node/node[0-9]*; do
    printf "%s free %s GB  " "${n##*/}" "$(awk '/MemFree/{printf "%.0f", $4/1048576}' $n/meminfo)"; done; echo
  echo "pswpout $(awk '/^pswpout/{print $2}' /proc/vmstat)"
  zfs list -H -o name,used,avail tank/qdrant-tq
  echo "production qdrant $(grep VmSwap /proc/$(pgrep -o -x qdrant)/status)"
}
run() {
  runuser -u $U -- $PY -W ignore "$@"
  rc=$?
  if [ $rc -ne 0 ]; then echo "STEP FAILED rc=$rc: $*"; state failed; echo "## end rc=$rc"; exit $rc; fi
}

{
  cd "$D" || exit 1
  echo "## start qdrant-tq"
  docker start qdrant-tq
  ID=$(docker inspect -f '{{.Id}}' qdrant-tq)
  echo 0 > $CG/docker-$ID.scope/memory.swap.max
  echo "qdrant-tq memory.swap.max $(cat $CG/docker-$ID.scope/memory.swap.max)"
  PROD=$(docker inspect -f '{{.Id}}' pdf-rag-qdrant)
  echo "production memory.swap.max $(cat $CG/docker-$PROD.scope/memory.swap.max)"
  t0=$(date +%s)
  until curl -sf -m 5 127.0.0.1:6343/readyz >/dev/null; do sleep 5; done
  echo "qdrant-tq ready after $(( $(date +%s) - t0 )) s"
  state before
  echo "## step 6b (resume): pooled_rows back to int8";   run t2_patch.py resume 6b-back-int8 pooled_rows
  state after-6b
  echo "## step 7a: original query_encoding scalar8bits"; run t2_patch.py 7a-qenc-8bit original '{"binary": {"always_ram": true, "query_encoding": "scalar8bits"}}'
  state after-7a
  echo "## step 7b: original back to the baseline text";  run t2_patch.py 7b-back-baseline original '{"binary": {"always_ram": true}}'
  state end
  echo "## baseline check";                              run t2_patch.py baseline-check
  echo "## end rc=0"
} > "$OUT/t2c.log" 2>&1
chown -R $U "$OUT"
