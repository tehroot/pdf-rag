#!/bin/sh
# TF step 4 (root, by hand): remove the test instance and give the ADATA
# back to tank as a cache device.
#
#   sudo sh /home/<user>/tq-t2/tf_restore.sh
#
# Deletes: container qdrant-pf and pool nvtest with its data (only the
# test copy tq50k_pooled; tq50k on qdrant-tq keeps all its vectors).
# The ADATA goes back to tank as an empty L2ARC device (it fills again
# from normal reads). Runs only after the user has the results and does
# not need the pool for a follow-up test.
set -eu
DEV=nvme-ADATA_LEGEND_840_2L422LAE14UP
echo "## TF restore $(date -Is)"
if docker inspect qdrant-pf >/dev/null 2>&1; then
  docker stop qdrant-pf >/dev/null
  docker rm qdrant-pf >/dev/null
  echo "container qdrant-pf removed"
fi
if zpool list -H nvtest >/dev/null 2>&1; then
  zpool destroy nvtest
  echo "pool nvtest destroyed"
fi
zpool add -n tank cache "$DEV-part1"     # dry run: shows the new layout
zpool add tank cache "$DEV-part1"
zpool list -v -H tank | grep -A4 '^cache' | tr -s ' \t' ' '
echo "## TF restore done $(date -Is)"
