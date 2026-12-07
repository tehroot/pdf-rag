#!/bin/sh
# TP: text exports of the perf data of the full passes (root, by hand,
# after tq-tp ends, while qdrant-pf and qdrant-tq still run with the
# processes of the full passes, so that perf finds the Qdrant symbols).
#
#   sudo sh /home/<user>/tq-t2/tp_export.sh
#
# Needed because tp_run.sh (sha f82e9d3806d0df20) has a defect: snap()
# overwrites the variable P of pass(), so the pass files are named
# <label>-before.* and export_perf() found no data. -f: the run chowns the
# data files to <user>, and perf refuses them without it. Only reads the perf
# data files; writes the text exports next to them.
set -eu
OUT=/home/<user>/tq-t2/results-2026-12-07/tp
qpid() { docker top "$1" -eo pid,comm | awk '$2=="qdrant"{print $1}'; }
PIDS="$(qpid qdrant-pf),$(qpid qdrant-tq)"
echo "## TP export $(date -Is), Qdrant pids $PIDS"
for L in cold-full warm-full; do
  I=$OUT/$L-before
  O=$OUT/$L
  perf script -f -i $I.trace.data -F comm,pid,tid,cpu,time,event,trace --ns 2>$O.trace.err | gzip > $O.trace.txt.gz
  perf script -f -i $I.block.data -F comm,pid,tid,time,event,trace,ip,sym --ns 2>$O.block.err | gzip > $O.block.txt.gz
  perf script -f -i $I.cpu.data -F comm,pid,tid,cpu,time,ip,sym,dso --ns 2>$O.cpu.err | gzip > $O.cpu.txt.gz
  perf report -f -i $I.cpu.data --stdio --no-children --sort comm,dso,sym -g none --percent-limit 0.2 > $O.cpu-report.txt 2>/dev/null
  perf report -f -i $I.cpu.data --stdio --no-children --sort comm,dso,sym -g none --percent-limit 0.2 \
    --pid "$PIDS" > $O.cpu-report-qdrant.txt 2>/dev/null
  perf sched -f timehist -i $I.trace.data -s > $O.timehist-summary.txt 2>/dev/null
  perf sched -f timehist -i $I.trace.data -p "$PIDS" 2>/dev/null | gzip > $O.timehist.txt.gz
  ls -la $O.*
done
chown -R <user> $OUT
echo "## TP export done $(date -Is)"
