#!/bin/sh
# M7 relationships for g1 on big-dumb, RTX A4500 (nvidia-smi index 1, PCI 41:00.0).
#   sudo systemd-run --unit=map-g1-m7 --collect --uid=markcardish --gid=markcardish \
#     -p MemoryMax=48G -p MemorySwapMax=0 sh /srv/map-gpu/run_m7_gpu.sh
# Inputs: the g1 export (/srv/map-gpu/g1/export, sha256-checked copy of the C240 export) and a
# copy of the published g1 folder (/srv/map-gpu/g1/pub: meta.json, pages/, docs.bin,
# lookup.bin). No Qdrant access. Output only in /srv/map-gpu/g1/m7.
set -eu
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1
G=/srv/map-gpu/g1
M=/srv/map-gpu/faiss-venv/bin/mapbuild
exec >>$G/run_m7_gpu.log 2>&1
step() { echo "=== $(date -Is) $*"; }
step "edges (2 passes, exact, FAISS GPU)"
$M edges --export $G/export --gen-dir $G/pub --out $G/m7
step "topic-graph"
$M topic-graph --gen-dir $G/pub --out $G/m7
step "doc-graph"
$M doc-graph --gen-dir $G/pub --out $G/m7
step "m7-report"
$M m7-report --gen-dir $G/pub --out $G/m7
step "done"
