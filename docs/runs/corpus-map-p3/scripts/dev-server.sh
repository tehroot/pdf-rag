#!/bin/sh
# HISTORICAL (2026-12-16): replaced by the pdf-rag-server-search container (docker-compose.public.yml, docs/runs/split-query/README.md part 5b). Do not start this unit again: the service owns 127.0.0.1:8085.
# P3 dev work block: server-search for web/ dev, on the C240. ONE temporary root unit:
#   sudo systemd-run --unit=p3-search-dev --collect -p MemoryMax=4G \
#       -p EnvironmentFile=-/root/p3-search-ro.env sh /home/<user>/p3-dev/dev-server.sh
# EnvironmentFile (P5 5a, after S5): SEARCH_QDRANT_API_KEY = the READ-ONLY Qdrant key, which
# server-search reads before QDRANT_API_KEY. The leading "-" makes the file optional, so the
# same command works before S5 (no key) and after it; without it, a restart after S5 gets 401.
#   sudo systemctl stop p3-search-dev        (at the end of each work block)
# Root only because the page PNGs in /tank/page-images are root 0600 (deployment requirement, P2 run doc).
# Bind 127.0.0.1:8085 only, heap 2 GB, Qdrant READ ONLY. No change to the running containers.
# The Mac reaches it through an ssh tunnel (web/README.md).
# Map: a PRIVATE map root $D/map (symlink g1 -> /tank/map/g1 + its own current file);
# /tank/map/current is the operator's step and is never written here.
D=$(dirname "$(readlink -f "$0")")   # the work folder: this script is copied into it
exec env QDRANT_URL=http://127.0.0.1:6333 QDRANT_API_KEY=' ' EMBED_API_KEY=' ' OPEN_WEBUI_API_KEY=' ' \
    EMBED_BASE_URL=http://127.0.0.1:8081/v1 EMBED_MODEL=bge-small-en-v1.5 \
    COLPALI_SIDECAR_URL=http://127.0.0.1:8090 INGEST_PAGE_STORE_ROOT=/tank/page-images \
    SEARCH_BIND=127.0.0.1 SEARCH_PORT=8085 SEARCH_MAP_ROOT=$D/map \
    SEARCH_INDEX_GENERATION=dev-2026-12-15 SEARCH_SLOTS=1 SEARCH_PAGE_SLOTS=2 \
    SEARCH_QUEUE_PATH=$D/empty-queue \
    /usr/lib/jvm/java-21-openjdk-amd64/bin/java -Xmx2g -jar $D/app/quarkus-run.jar
