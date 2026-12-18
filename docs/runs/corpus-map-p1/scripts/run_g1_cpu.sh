#!/bin/sh
# P1: chunk export + CPU build of g1 on the C240. Run as one systemd unit:
#   sudo systemd-run --unit=map-g1-cpu --collect --uid=<user> --gid=<user> \
#     -p MemoryMax=32G -p MemorySwapMax=0 sh /home/<user>/map-work/run_g1_cpu.sh
# Qdrant: READ ONLY (scroll + count in the export steps). Writes only under /tank/map/work/g1.
# The build does not write /tank/map/current.
set -eu
W=/tank/map/work/g1
H=$(dirname "$(readlink -f "$0")")   # the work folder: this script is copied into it
M=$H/mapbuild/.venv/bin/mapbuild
LOG=$W/run_g1_cpu.log
exec >>"$LOG" 2>&1
export OMP_NUM_THREADS=48 NUMBA_NUM_THREADS=48 OPENBLAS_NUM_THREADS=48
step() { echo "=== $(date -Is) $*"; }

step "wait for map-export-pages"
while systemctl is-active -q map-export-pages; do sleep 60; done
test -f $W/export/manifest.json || { echo "page export has no manifest: stop"; exit 1; }

step "chunk export test (2048)"
rm -rf $W/chunks-test
$M export-chunks --out $W/chunks-test --limit 2048
n=$(wc -l < $W/chunks-test/chunks.jsonl)
[ "$n" -eq 2048 ] || { echo "chunk test: $n lines, expected 2048: stop"; exit 1; }
head -c 400 $W/chunks-test/chunks.jsonl; echo

step "chunk export full"
$M export-chunks --out $W/chunks

step "load check"
uptime

step "cluster (cpu)"
$M cluster --export $W/export --run $W/cpu --backend cpu --threads 48
step "layout (cpu)"
$M layout --export $W/export --run $W/cpu --backend cpu --threads 48 2>&1 | grep -v 'Epochs completed'
step "labels"
$M labels --export $W/export --run $W/cpu --chunks $W/chunks
step "report"
$M report --export $W/export --run $W/cpu
cat $W/cpu/build_report.md
step "done"
