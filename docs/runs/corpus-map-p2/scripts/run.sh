#!/bin/sh
# P2 LAN test run (corpus map P2 gate). Runs inside ONE temporary root systemd unit:
#   systemd-run --unit=p2-search-lan --collect -p MemoryMax=4G sh /home/<user>/p2-lan/run.sh
# Root only because the page PNGs in /tank/page-images are root 0600.
# server-search binds 127.0.0.1:8085 only, heap 2 GB, Qdrant READ ONLY (search, query, retrieve).
# No change to the running containers. The client is one process, sequential, as the owner of the work folder (RUN_AS).
set -u
D=$(dirname "$(readlink -f "$0")")   # the work folder: this script is copied into it
RUN_AS=${RUN_AS:-$(stat -c %U "$D")}
env QDRANT_URL=http://127.0.0.1:6333 QDRANT_API_KEY=' ' EMBED_API_KEY=' ' OPEN_WEBUI_API_KEY=' ' \
    EMBED_BASE_URL=http://127.0.0.1:8081/v1 EMBED_MODEL=bge-small-en-v1.5 \
    COLPALI_SIDECAR_URL=http://127.0.0.1:8090 INGEST_PAGE_STORE_ROOT=/tank/page-images \
    SEARCH_BIND=127.0.0.1 SEARCH_PORT=8085 SEARCH_MAP_ROOT=$D/map \
    SEARCH_INDEX_GENERATION=lan-test-2026-12-15 SEARCH_SLOTS=1 SEARCH_PAGE_SLOTS=1 \
    SEARCH_OVERLAY_SCALE_MIN=0.0 SEARCH_OVERLAY_SCALE_MAX=1.2 \
    SEARCH_QUEUE_PATH=$D/empty-queue \
    /usr/lib/jvm/java-21-openjdk-amd64/bin/java -Xmx2g -jar $D/app/quarkus-run.jar \
    > $D/out/server.log 2>&1 &
PID=$!
runuser -u "$RUN_AS" -- python3 $D/bench.py > $D/out/bench.log 2>&1
echo "bench exit $?" >> $D/out/bench.log
kill $PID
wait $PID
echo done > $D/out/DONE
