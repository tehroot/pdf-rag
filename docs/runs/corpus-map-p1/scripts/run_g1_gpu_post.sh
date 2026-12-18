#!/bin/sh
# P1: labels + report for the GPU run of g1 (cluster + layout ran on big-dumb), then the
# CPU vs GPU comparison. On the C240, after map-g1-cpu ends (never two heavy jobs at once):
#   sudo systemd-run --unit=map-g1-gpu-post --collect --uid=<user> --gid=<user> \
#     -p MemoryMax=32G -p MemorySwapMax=0 sh /home/<user>/map-work/run_g1_gpu_post.sh
# No Qdrant access. Writes only under /tank/map/work/g1.
set -eu
W=/tank/map/work/g1
H=$(dirname "$(readlink -f "$0")")   # the work folder: this script is copied into it
M=$H/mapbuild/.venv/bin/mapbuild
exec >>$W/run_g1_gpu_post.log 2>&1
export OMP_NUM_THREADS=48 OPENBLAS_NUM_THREADS=48
step() { echo "=== $(date -Is) $*"; }

step "wait for map-g1-cpu"
while systemctl is-active -q map-g1-cpu; do sleep 60; done
test -f $W/cpu/build_report.json || { echo "CPU run has no report: stop"; exit 1; }
test -f $W/chunks/manifest.json || { echo "chunk export not done: stop"; exit 1; }

step "labels (gpu run)"
$M labels --export $W/export --run $W/gpu --chunks $W/chunks
step "report (gpu run)"
$M report --export $W/export --run $W/gpu
cat $W/gpu/build_report.md
step "compare cpu vs gpu"
$M compare $W/cpu $W/gpu --out $W/compare
step "done"
