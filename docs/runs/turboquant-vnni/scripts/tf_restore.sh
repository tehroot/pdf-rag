#!/bin/sh
# TF step 4 (root, by hand): remove the test instance and give the ADATA
# back to tank as a cache device.
#
#   sudo sh /home/<user>/tq-t2/tf_restore.sh
#
# Deletes: container qdrant-pf and pool nvtest with its data (only the
# test copy tq50k_pooled; tq50k on qdrant-tq keeps all its vectors).
# After TP2 the partition holds ext4 or XFS at /pftest instead of nvtest: the
# script unmounts it and removes the file system signature. /var/tmp/tp2-stage-pf
# (a copy of the test data) stays; remove it by hand when not needed.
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
# after TP2: the partition holds ext4 or XFS (/pftest), not the pool nvtest
if mountpoint -q /pftest; then
  umount /pftest
  echo "/pftest unmounted"
fi
if blkid -o value -s TYPE "/dev/disk/by-id/$DEV-part1" 2>/dev/null | grep -qE "^(ext4|xfs)$"; then
  wipefs -a "/dev/disk/by-id/$DEV-part1"
  echo "ext4 or XFS signature removed from $DEV-part1"
fi
echo 128 > /sys/block/$(basename "$(readlink -f /dev/disk/by-id/$DEV)")/queue/read_ahead_kb
zpool add -n tank cache "$DEV-part1"     # dry run: shows the new layout
zpool add tank cache "$DEV-part1"
zpool list -v -H tank | grep -A4 '^cache' | tr -s ' \t' ' '
echo "## TF restore done $(date -Is)"
