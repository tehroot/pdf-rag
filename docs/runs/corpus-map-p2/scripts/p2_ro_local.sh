#!/bin/bash
# P2 gate (a): the read-only-key test against a THROWAWAY LOCAL Qdrant on the Mac.
# Never production. Random keys, 127.0.0.1 only, container + its volume removed at exit.
set -u
# REPO: the repo checkout; default = the checkout that holds this script.
REPO=${REPO:-$(cd "$(dirname "$0")/../../../.." && pwd)}
NAME=p2-ro-qdrant
PORT=16333
ADMIN=$(openssl rand -hex 16)
READ=$(openssl rand -hex 16)

docker volume ls -q | sort > /tmp/claude-501/p2-vol-before.txt
docker run -d --name "$NAME" -p 127.0.0.1:$PORT:6333 \
  -e QDRANT__SERVICE__API_KEY="$ADMIN" \
  -e QDRANT__SERVICE__READ_ONLY_API_KEY="$READ" \
  qdrant/qdrant:v1.19.2 > /dev/null || exit 1
trap 'docker rm -f -v "$NAME" > /dev/null; echo "cleanup: container $NAME and its anonymous volume removed"' EXIT

curl -sf --retry 60 --retry-all-errors --retry-delay 1 -H "api-key: $READ" \
  "http://127.0.0.1:$PORT/collections" > /dev/null || { echo "qdrant did not start"; exit 1; }
echo "qdrant $(curl -s -H "api-key: $READ" http://127.0.0.1:$PORT/ | sed 's/.*"version":"\([^"]*\)".*/\1/') is up"

cd "$REPO" && P2_RO_QDRANT_URL=http://127.0.0.1:$PORT P2_RO_ADMIN_KEY="$ADMIN" P2_RO_READ_KEY="$READ" \
  mvn -q -pl server-search -am test -Dtest=ReadOnlyQdrantIT -Dsurefire.failIfNoSpecifiedTests=false \
  2>&1 | grep -E '\[ERROR\]|expected|Expecting' | head -30
grep -h 'Tests run' server-search/target/surefire-reports/*ReadOnlyQdrantIT.txt
