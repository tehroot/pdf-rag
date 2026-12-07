#!/bin/sh
# Move the test instance qdrant-tq from tank to a new pool on two unused
# WD 2 TB disks (user decision 2026-12-03: tank mirror-0 runs on one disk
# until the replacement arrives; keep the T3 rebuild I/O off tank).
#
#   sudo systemd-run --unit=tq-move --collect sh /home/<user>/tq-t2/t3_move_wd.sh
#
# Checked before (2026-12-03): sdg and sdh blank (wipefs, blkid, no
# partitions, no LVM, no ZFS labels), SMART clean, 512-byte sectors.
# tank/qdrant-tq: recordsize 128K, lz4, atime off (the same as production).
# The old dataset tank/qdrant-tq is kept until the user says to destroy it.
set -eu
OUT=/home/<user>/tq-t2/results-2026-12-02/move-wd.log
WD1=/dev/disk/by-id/ata-WDC_WD2000FYYZ-01UL1B2_WD-WCC1P1217358     # sdg
WD2=/dev/disk/by-id/ata-WDC_WD2000FYYZ-01UL1B2_WD-WCC1P1236126     # sdh
IMG=qdrant/qdrant:v1.19.2   # sha256:b7b0444c…, the production image
exec >> "$OUT" 2>&1
echo "## start $(date -Is)"

# 1. qdrant-tq must be stopped (it is since 13:16).
[ "$(docker inspect -f '{{.State.Running}}' qdrant-tq)" = false ]

# 2. The pool: one mirror, 4 KiB blocks, the same dataset properties as tank.
zpool create -o ashift=12 -O compression=lz4 -O atime=off -O xattr=on \
  -m /wdtest wdtest mirror "$WD1" "$WD2"
zpool status wdtest

# 3. Copy the dataset: one sequential read from tank.
zfs snapshot tank/qdrant-tq@move-2026-12-03
t0=$(date +%s)
zfs send -p tank/qdrant-tq@move-2026-12-03 | zfs recv -u wdtest/qdrant-tq
echo "send/recv $(( $(date +%s) - t0 )) s"
zfs set mountpoint=/wdtest/qdrant-tq wdtest/qdrant-tq
# (setting the mountpoint mounts it; a later `zfs mount` fails: removed 2026-12-03)
zfs list -o name,used,refer,recordsize,compression,quota tank/qdrant-tq wdtest/qdrant-tq
# Both trees must hold the same files with the same sizes.
a=$(cd /tank/qdrant-tq && find . -type f -printf '%s %p\n' | sort | md5sum)
b=$(cd /wdtest/qdrant-tq && find . -type f -printf '%s %p\n' | sort | md5sum)
echo "file list tank $a"; echo "file list wd   $b"; [ "$a" = "$b" ]

# 4. The container again, with only the storage path changed.
docker rm qdrant-tq
docker run -d --name qdrant-tq --restart no \
  -p 127.0.0.1:6343:6333 -p 127.0.0.1:6344:6334 \
  -v /wdtest/qdrant-tq:/qdrant/storage \
  --ulimit nofile=65536:65536 \
  -e QDRANT__TELEMETRY_DISABLED=true \
  "$IMG"
ID=$(docker inspect -f '{{.Id}}' qdrant-tq)
echo 0 > /sys/fs/cgroup/system.slice/docker-$ID.scope/memory.swap.max
until curl -sf -m 5 127.0.0.1:6343/readyz >/dev/null; do sleep 5; done
echo "qdrant-tq ready $(date -Is)"

# 5. Checks: exact count, status (grey needs a trigger), config = baseline.
curl -s -X POST -H Content-Type:application/json 127.0.0.1:6343/collections/tq50k/points/count -d '{"exact":true}'; echo
curl -s 127.0.0.1:6343/collections/tq50k | python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; print(r["status"], r["optimizer_status"], r["segments_count"], r["indexed_vectors_count"])'
cd /home/<user>/tq-t2 && runuser -u <user> -- /srv/pdf-corpus/ingest/tq/.venv/bin/python -W ignore t2_patch.py baseline-check
echo "## end ok $(date -Is)"
