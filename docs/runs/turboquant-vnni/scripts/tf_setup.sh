#!/bin/sh
# TF step 1 (root, by hand, short): the NVMe test pool and the second
# Qdrant instance for the pooled vectors.
#
#   sudo sh /home/<user>/tq-t2/tf_setup.sh
#
# Changes to the host:
#   - the ADATA LEGEND 840 2L422LAE14UP (an L2ARC device of tank, empty
#     since T4b) leaves tank. No data of tank changes; tank keeps 2 cache
#     devices.
#   - new single-disk pool nvtest on that device (ashift 12, lz4, atime
#     off: the same properties as wdtest/qdrant-tq). No redundancy: it
#     holds only a copy for the test.
#   - new dataset nvtest/qdrant-pf (quota 100G, recordsize 128K as
#     wdtest/qdrant-tq, so that only the medium differs).
#   - new container qdrant-pf: the same image and settings as qdrant-tq,
#     REST 127.0.0.1:6353, gRPC 127.0.0.1:6354, storage /nvtest/qdrant-pf.
# Production (pdf-rag-qdrant, tank/qdrant) gets no request and no I/O.
# The script stops at the first error and does nothing twice.
set -eu
DEV=nvme-ADATA_LEGEND_840_2L422LAE14UP
PART=/dev/disk/by-id/$DEV-part1
TAG=qdrant/qdrant:v1.19.2

echo "## TF setup $(date -Is)"

# --- 1. SMART of the device (T4b: 0 media errors, 80 % spare)
smartctl -H -A /dev/disk/by-id/$DEV | grep -E 'overall|Media and Data|Available Spare:|Data Units Written|Power On Hours'

# --- 2. remove it from tank (a cache device: only L2ARC content is lost)
if zpool list -v -H tank | grep -q "$DEV-part1"; then
  zpool remove tank "$DEV-part1"
  echo "removed from tank $(date -Is)"
fi
zpool list -v -H tank | grep -A4 '^cache' | tr -s ' \t' ' '

# --- 3. the pool and the dataset
if zpool list -H nvtest >/dev/null 2>&1; then
  echo "pool nvtest exists"
else
  zpool create -n nvtest "$PART"        # dry run; stops the script on a label conflict
  zpool create -o ashift=12 -O compression=lz4 -O atime=off -O xattr=on -m /nvtest nvtest "$PART"
  echo "pool nvtest made $(date -Is)"
fi
zfs list -H nvtest/qdrant-pf >/dev/null 2>&1 || zfs create -o quota=100G -o recordsize=128K nvtest/qdrant-pf
zpool status -LP nvtest | grep /dev/
zfs get -H -o name,property,value,source recordsize,compression,atime,xattr,primarycache,quota nvtest/qdrant-pf

# --- 4. the container (the same flags as qdrant-tq, t2_setup.sh)
if docker inspect qdrant-pf >/dev/null 2>&1; then
  echo "container qdrant-pf exists: $(docker inspect -f '{{.State.Status}}' qdrant-pf)"
else
  docker run -d --name qdrant-pf --restart no \
    -p 127.0.0.1:6353:6333 -p 127.0.0.1:6354:6334 \
    -v /nvtest/qdrant-pf:/qdrant/storage \
    --ulimit nofile=65536:65536 \
    -e QDRANT__TELEMETRY_DISABLED=true \
    "$TAG"
fi
echo 0 > /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' qdrant-pf).scope/memory.swap.max

# --- 5. same image and binary as qdrant-tq?
echo "image qdrant-tq $(docker inspect -f '{{.Image}}' qdrant-tq)"
echo "image qdrant-pf $(docker inspect -f '{{.Image}}' qdrant-pf)"
i=0
until curl -sf 127.0.0.1:6353/readyz >/dev/null; do
  i=$((i+1)); [ $i -gt 60 ] && { echo "qdrant-pf not ready after 60 s"; exit 1; }
  sleep 1
done
echo "binary qdrant-tq $(docker exec qdrant-tq sha256sum /qdrant/qdrant | cut -c1-16)"
echo "binary qdrant-pf $(docker exec qdrant-pf sha256sum /qdrant/qdrant | cut -c1-16)"
curl -s 127.0.0.1:6353/; echo
echo "## TF setup done $(date -Is)"
