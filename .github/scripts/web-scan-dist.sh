#!/usr/bin/env bash
# Fail if the web/ build holds map data or a private network detail.
# The repository, its releases and its Actions logs are public. Real hosts belong
# only in git-ignored env files (web/.env.local). From roman's skymap-scan-dist.sh.
# Prints the file and line only, never the match.
set -euo pipefail
dir="${1:?usage: web-scan-dist.sh <build dir>}"
fail=0

# 1. No map data: the map publish set goes to map/<generation>/ by the operator,
#    never inside the app build (site/).
first_bin="$(find "$dir" -name '*.bin' -print -quit)"
if [ -d "$dir/map" ] || [ -n "$first_bin" ]; then
  find "$dir" \( -path "$dir/map" -o -name '*.bin' \) -print | head -20
  echo "::error::$dir holds map data (map/ or *.bin). The release is the app only."
  fail=1
else
  echo "No map data in $dir."
fi

# 2. No RFC 1918 address.
pattern='(^|[^0-9.])(10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|192\.168\.[0-9]{1,3}\.[0-9]{1,3}|172\.(1[6-9]|2[0-9]|3[01])\.[0-9]{1,3}\.[0-9]{1,3})([^0-9.]|$)'
hits="$(grep -rIEn "$pattern" "$dir" | cut -d: -f1,2 || true)"
if [ -n "$hits" ]; then
  echo "$hits"
  echo "::error::Private network address in $dir (files and lines above)."
  fail=1
else
  echo "No private network addresses in $dir."
fi

# 3. No internal host names, host paths or dev-only settings.
names='vector-store|huge-dumb|big-dumb|/tank/|/srv/pdf-rag|/host/|SEARCH_API_PROXY'
hits="$(grep -rIEn "$names" "$dir" | cut -d: -f1,2 || true)"
if [ -n "$hits" ]; then
  echo "$hits"
  echo "::error::Internal host name, host path or dev-only setting in $dir (files and lines above)."
  fail=1
else
  echo "No internal host names in $dir."
fi

exit "$fail"
