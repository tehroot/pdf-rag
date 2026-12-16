#!/bin/sh
# qdrant-warm: keep the text search files of production Qdrant in the page cache.
#
# The HNSW walk of the text search reads the f32 vectors and the graph of dtic_archive
# from mmap files on tank. Big IO jobs push them out of the page cache; a new query then
# costs 124-700 ms instead of 10-30 ms (docs/runs/split-query/README.md, part 5b, text
# side). This script measures how much of those files is resident (fincore) and, below a
# threshold, touches every page through mmap (idle IO priority) so the pages come back.
# Qdrant's mmap uses the same page cache pages. (A plain read() does not work on ZFS.)
#
# Usage: qdrant-warm            check; warm when below the threshold
#        qdrant-warm --check    check only (no read)
# Config: /etc/default/qdrant-warm (optional), see qdrant-warm.env.example.
# Log: journalctl -t qdrant-warm
set -eu
MODE=${1:-}
CONF=${QDRANT_WARM_CONF:-/etc/default/qdrant-warm}
[ -f "$CONF" ] && . "$CONF"
ROOT=${QDRANT_WARM_ROOT:-/tank/qdrant/collections}
COLLECTIONS=${QDRANT_WARM_COLLECTIONS:-dtic_archive}
THRESHOLD=${QDRANT_WARM_THRESHOLD:-98}

# The files of the HNSW walk: the vectors (chunked or flat mmap layout) and the graph links.
# Globbed on every run: an optimizer round replaces segment directories.
files=""
for c in $COLLECTIONS; do
  for f in "$ROOT/$c"/*/segments/*/vector_storage/vectors/chunk_*.mmap \
           "$ROOT/$c"/*/segments/*/vector_storage/matrix.dat \
           "$ROOT/$c"/*/segments/*/vector_index/links_compressed.bin; do
    [ -f "$f" ] && files="$files $f"
  done
done
if [ -z "$files" ]; then
  logger -t qdrant-warm "no files under $ROOT for: $COLLECTIONS"
  exit 0
fi

# Resident percent, resident bytes, total bytes.
resident() {
  # shellcheck disable=SC2086
  # A file that an optimizer round removed after the glob only drops out of the sum.
  fincore -b -n -o RES,SIZE $files 2>/dev/null | awk '{r += $1; s += $2}
    END { if (s > 0) printf "%.1f %d %d\n", 100 * r / s, r, s; else print "100.0 0 0" }'
}

set -- $(resident)
before=$1 res=$2 size=$3
if awk -v p="$before" -v t="$THRESHOLD" 'BEGIN { exit !(p >= t) }'; then
  logger -t qdrant-warm "ok resident=${before}% (${res} of ${size} bytes, threshold ${THRESHOLD}%)"
  exit 0
fi
if [ "$MODE" = "--check" ]; then
  logger -t qdrant-warm "low resident=${before}% (${res} of ${size} bytes); check only, no read"
  exit 0
fi

t0=$(date +%s)
# Touch every page through mmap. On ZFS a read() is served from the ARC and does NOT fill
# the Linux page cache; only mmap access does, and that is how Qdrant reads these files
# (first test on the C240, 2026-12-16: cat left the residency at 91.9 %).
# shellcheck disable=SC2086
ionice -c3 nice -n 19 python3 -c '
import mmap, os, sys
page = mmap.PAGESIZE
for path in sys.argv[1:]:
    # An optimizer round can remove or replace a segment file after the glob: skip it.
    try:
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            if size == 0:
                continue
            with mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ) as m:
                m.madvise(mmap.MADV_WILLNEED)
                total = 0
                for off in range(0, size, page):
                    total += m[off]
    except (FileNotFoundError, ValueError, OSError):
        continue
' $files
set -- $(resident)
logger -t qdrant-warm "warmed resident=${before}% -> ${1}% in $(( $(date +%s) - t0 )) s (${size} bytes)"
