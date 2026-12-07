#!/bin/sh
set -eu
exec >> /home/<user>/tq-t2/results-2026-12-02/move-wd.log 2>&1
IMG=qdrant/qdrant:v1.19.2
echo "## resume after the mount error $(date -Is)"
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
