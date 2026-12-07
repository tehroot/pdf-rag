#!/bin/sh
# T2 step 1, root part: the ZFS dataset and the container of the test
# instance qdrant-tq. Short; run it directly, not in a systemd unit:
#
#   sudo sh /home/<user>/tq-t2/t2_setup.sh
#
# Changes to the host:
#   - new dataset tank/qdrant-tq (quota 250G; all other properties are
#     inherited from tank, as for tank/qdrant: lz4, recordsize 128K, atime off)
#   - new container qdrant-tq from the production image, REST and gRPC on
#     127.0.0.1 only (6343, 6344), restart policy "no"
# Production (pdf-rag-qdrant, tank/qdrant) is not touched.
# The script stops at the first error and does nothing twice.
set -eu
DS=tank/qdrant-tq
TAG=qdrant/qdrant:v1.19.2

# --- 1. dataset
if zfs list -H "$DS" >/dev/null 2>&1; then
  echo "dataset $DS exists"
else
  zfs create -o quota=250G "$DS"
  echo "dataset $DS made"
fi
zfs get -H -o name,property,value,source \
  compression,recordsize,atime,quota,primarycache,secondarycache,mountpoint "$DS"

# --- 2. container
if docker inspect qdrant-tq >/dev/null 2>&1; then
  echo "container qdrant-tq exists: $(docker inspect -f '{{.State.Status}}' qdrant-tq)"
else
  # Same image, same nofile limit as production (docker-compose.yml).
  # Telemetry off: the LAB denies it anyway (changelog 2026-10-24).
  docker run -d --name qdrant-tq --restart no \
    -p 127.0.0.1:6343:6333 -p 127.0.0.1:6344:6334 \
    -v /tank/qdrant-tq:/qdrant/storage \
    --ulimit nofile=65536:65536 \
    -e QDRANT__TELEMETRY_DISABLED=true \
    "$TAG"
fi

# --- 3. same image as production?
P=$(docker inspect -f '{{.Image}}' pdf-rag-qdrant)
T=$(docker inspect -f '{{.Image}}' qdrant-tq)
echo "image production $P"
echo "image qdrant-tq  $T"
[ "$P" = "$T" ] || { echo "IMAGE MISMATCH"; exit 1; }

# --- 4. wait until it answers (an empty instance starts in seconds)
i=0
until curl -sf 127.0.0.1:6343/readyz >/dev/null; do
  i=$((i+1)); [ $i -gt 60 ] && { echo "qdrant-tq not ready after 60 s"; exit 1; }
  sleep 1
done
curl -s 127.0.0.1:6343/; echo
echo "qdrant-tq ready"
