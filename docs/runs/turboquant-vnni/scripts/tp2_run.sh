#!/bin/sh
# TP2: the storage levers 1, 2 and 3 of tp-levers.md on one segment
# (tq50k_pooled on qdrant-pf, the split query Xp of TF/TP). Root, in a
# systemd unit, one phase at a time:
#
#   sudo systemd-run --unit=tq-tp2-zfs  --collect sh /home/<user>/tq-t2/tp2_run.sh zfs
#   sudo systemd-run --unit=tq-tp2-zfsrs --collect sh /home/<user>/tq-t2/tp2_run.sh zfs-rs
#   sudo systemd-run --unit=tq-tp2-ext4 --collect sh /home/<user>/tq-t2/tp2_run.sh ext4
#   sudo systemd-run --unit=tq-tp2-xfs  --collect sh /home/<user>/tq-t2/tp2_run.sh xfs
#   sudo systemd-run --unit=tq-tp2-prof --collect sh /home/<user>/tq-t2/tp2_run.sh profile ADVICE RA_KB
#
# Phase zfs (no data is lost): two new datasets on nvtest with a copy of
# the qdrant-pf storage, recordsize 64K and 32K (lever 2). Variants:
#   z-r128-random   /nvtest/qdrant-pf  random      ZFS read-ahead 0 (today; same-day baseline)
#   z-r128-normal   /nvtest/qdrant-pf  normal      ZFS bdi read_ahead_kb 128 (lever 1 alone)
#   z-r64-random    /nvtest/pf-r64     random      0 (lever 2)
#   z-r32-random    /nvtest/pf-r32     random      0 (lever 2)
# Phase ext4 (DESTROYS the pool nvtest; lever 3 + 1): copy of the qdrant-pf
# storage to the root disk, sha256 of each file; zpool destroy nvtest;
# ext4 on the same partition; copy back; sha256 check. xfsprogs is not
# installed; mkfs.ext4 is. Variants (read_ahead_kb of the NVMe; advice
# random except the control):
#   e-ra0  e-ra40  e-ra64  e-ra128  e-ra128-normal
# Why the window and not the advice: Qdrant reads the f32 rows through a
# second, read-only mapping of each chunk file with a fixed
# Advice::Sequential (universal_io/mmap/mod.rs:141-151, as_bytes::<P>
# with P::IS_SEQUENTIAL; smaps of the run: the resident pages are in the
# `sr` mapping). The global advice goes only to the other mapping. So
# the window decides the read size; e-ra128-normal is the control that
# the global advice has no effect. A row = 40 KiB, page-aligned:
# ra 40 = exactly one row from the faulting page forward.
# Each variant, 2 rounds (round 2 in reverse order): a cold restart, one
# cold pass, one warm pass. A pass = tp_bench.py (50 queries, 1 client),
# perf stat per Qdrant process, the diskstats sampler, snapshots before
# and after (diskstats, vmstat, arcstats, page-cache residency of the
# pooled vector files with fincore).
# Phase xfs (after ext4; replaces the ext4 test file system): mkfs.xfs
# (xfsprogs 6.13.0, installed 2026-12-07 with the user's approval;
# defaults: crc, reflink) on the same partition, copy from the stage copy,
# sha256 check. Variants x-ra0, x-ra40, x-ra64, x-ra128 (advice random).
# Phase profile: one cold-full and one warm-full pass of one ext4
# variant with the perf recordings of tp_run.sh, for tp_analyze.py.
#
# Cold restart: stop both containers; export + import wdtest; on ZFS
# export + import nvtest (then the read-ahead of the new nvtest bdis), on
# ext4 umount + mount (this drops the page cache of the file system; the
# read-ahead of the NVMe is set before the mount); new qdrant-pf
# container with QDRANT__STORAGE__MMAP_ADVICE (the advice is read only
# at start); check of the advice in /proc/PID/smaps (VmFlags rr = random,
# sr = sequential, none = normal).
# Only reads tq50k and tq50k_pooled. tank and production Qdrant get no
# request and no I/O. Host settings: only read_ahead_kb of the test NVMe
# and of the nvtest bdis (back to 128 / ZFS default at the end).
set -u
U=<user>
D=/home/$U/tq-t2
PY=/srv/pdf-corpus/ingest/tq/.venv/bin/python
R=$D/results-2026-12-07
TAG=qdrant/qdrant:v1.19.2
DEV=nvme-ADATA_LEGEND_840_2L422LAE14UP
PART=/dev/disk/by-id/$DEV-part1
NV=$(basename "$(readlink -f /dev/disk/by-id/$DEV)")
MNT=/pftest
STAGE=/var/tmp/tp2-stage-pf
PHASE=${1:-}
case "$PHASE" in
  zfs|ext4|xfs) OUT=$R/tp2; LOG=$OUT/tp2.log ;;
  zfs-rs)   OUT=$R/tp2/rs; LOG=$OUT/tp2.log ;;   # own folder: tp_bench appends to LABEL.queries.jsonl
  profile)  FS=$(blkid -o value -s TYPE "/dev/disk/by-id/nvme-ADATA_LEGEND_840_2L422LAE14UP-part1")
            if [ "$FS" = ext4 ]; then OUT=$R/tp2/prof; else OUT=$R/tp2/prof-$FS; fi
            LOG=$OUT/tp.log ;;
  *) echo "usage: tp2_run.sh zfs | zfs-rs | ext4 | xfs | profile ADVICE RA_KB"; exit 2 ;;
esac
mkdir -p "$OUT"
chown $U "$R" "$R/tp2" "$OUT"

fail() { echo "STEP FAILED: $*"; echo "## end rc=1 $(date -Is)"; chown -R $U "$OUT"; exit 1; }
py() { runuser -u $U -- $PY -W ignore "$@"; }
qpid() { docker top "$1" -eo pid,comm | awk '$2=="qdrant"{print $1}'; }
cg() { echo "system.slice/docker-$(docker inspect -f '{{.Id}}' "$1").scope"; }
devt() { awk -F: '{print $1*1048576+$2}' /sys/block/$1/dev; }
green() {   # $1 = port, $2 = collection
  until curl -s 127.0.0.1:$1/collections/$2 | grep -q '"status":"green"'; do sleep 5; done
}
sums() {    # $1 = dir: sha256 and size of each file, relative paths, sorted
  (cd "$1" && find . -type f -print0 | sort -z | xargs -0 sha256sum)
}

pf_start() {   # $1 = storage dir, $2 = advice; the flags of tf_setup.sh + the advice
  docker run -d --name qdrant-pf --restart no \
    -p 127.0.0.1:6353:6333 -p 127.0.0.1:6354:6334 \
    -v "$1":/qdrant/storage \
    --ulimit nofile=65536:65536 \
    -e QDRANT__TELEMETRY_DISABLED=true \
    -e QDRANT__STORAGE__MMAP_ADVICE="$2" \
    "$TAG" >/dev/null
}

advice_check() {   # VmFlags of the mappings of the pooled f32 chunk files
  awk '/^[0-9a-f]+-[0-9a-f]+ /{m=($6 ~ /vectors\/chunk_[0-9]+\.mmap$/)}
       m && /^VmFlags:/{n++; if(/ rr/)r++; if(/ sr/)s++}
       END{printf "advice check: %d chunk mappings, rr %d, sr %d\n", n, r+0, s+0}' /proc/$1/smaps
}

cold() {   # $1 = zfs|ext4, $2 = storage dir, $3 = advice, $4 = read_ahead_kb
  CUR=$2
  docker stop qdrant-tq >/dev/null || return 1
  docker rm -f qdrant-pf >/dev/null 2>&1
  zpool export wdtest || return 1
  zpool import -d /dev/disk/by-id wdtest || return 1
  if [ "$1" = zfs ]; then
    zpool export nvtest || return 1
    ls /sys/class/bdi > $OUT/.bdi0
    zpool import -d /dev/disk/by-id nvtest || return 1
    RA=""
    for b in $(ls /sys/class/bdi | grep -vxF -f $OUT/.bdi0); do
      echo "$4" > /sys/class/bdi/$b/read_ahead_kb || return 1
      RA="$RA $b=$(cat /sys/class/bdi/$b/read_ahead_kb)"
    done
  else
    if mountpoint -q $MNT; then umount $MNT || return 1; fi
    echo "$4" > /sys/block/$NV/queue/read_ahead_kb || return 1
    mount -o noatime "$PART" $MNT || return 1
    RA=" $NV=$(cat /sys/block/$NV/queue/read_ahead_kb)"
  fi
  docker start qdrant-tq >/dev/null || return 1
  pf_start "$2" "$3" || return 1
  for c in qdrant-tq qdrant-pf; do
    echo 0 > /sys/fs/cgroup/$(cg $c)/memory.swap.max
  done
  until curl -sf -m 5 127.0.0.1:6343/readyz >/dev/null && curl -sf -m 5 127.0.0.1:6353/readyz >/dev/null; do sleep 2; done
  green 6343 tq50k
  green 6353 tq50k_pooled
  echo "restarted cold $(date -Is): $1 $2 advice $3, read_ahead_kb:$RA," \
       "$(awk '$1=="size"{printf "ARC size %.1f GB", $3/1e9}' /proc/spl/kstat/zfs/arcstats)"
  advice_check "$(qpid qdrant-pf)"
}

snap() {   # $1 = file prefix
  S=$OUT/$1
  cat /proc/diskstats > $S.diskstats
  cat /proc/vmstat > $S.vmstat
  cat /proc/spl/kstat/zfs/arcstats > $S.arcstats
  find "$CUR/collections/tq50k_pooled" -path '*vector_storage-pooled_*/vectors/chunk_*.mmap' -print0 \
    | xargs -0 fincore -bn -o RES | awk '{s+=$1} END{print s+0}' > $S.fincore
}

pass() {   # $1 = label
  L=$1; P=$OUT/$L
  PF=$(qpid qdrant-pf); TQ=$(qpid qdrant-tq)
  echo "## pass $L $(date -Is): qdrant-pf pid $PF, qdrant-tq pid $TQ"
  snap $L.before
  $PY $D/tp_sample.py $P.dsample $DISKS & SP=$!
  perf stat -e task-clock,context-switches,page-faults,major-faults,minor-faults -p $PF -o $P.stat-pf & S1=$!
  perf stat -e task-clock,context-switches,page-faults,major-faults,minor-faults -p $TQ -o $P.stat-tq & S2=$!
  PIDS="$SP $S1 $S2"
  if [ "${2:-light}" = full ]; then
    perf_all $P
    PIDS="$PIDS $R1 $R2 $R3"
  fi
  sleep 2
  if ! py $D/tp_bench.py $L $P.queries.jsonl; then
    kill -INT $PIDS; wait; fail "bench $L"
  fi
  sleep 1
  kill -INT $PIDS
  wait
  snap $L.after
  echo "pass $L done $(date -Is), page cache of the f32 vector files" \
       "$(cat $OUT/$L.before.fincore) -> $(cat $OUT/$L.after.fincore) bytes"
}

perf_all() {   # as tp_run.sh
  P=$1; shift
  perf record -q -a -k CLOCK_MONOTONIC -o $P.trace.data \
    -e sched:sched_switch -e sched:sched_wakeup -e sched:sched_wakeup_new \
    -e block:block_rq_issue --filter "$DEVF" \
    -e block:block_rq_complete --filter "$DEVF" "$@" & R1=$!
  perf record -q -a -k CLOCK_MONOTONIC -g -o $P.block.data \
    -e sched:sched_switch,sched:sched_switch -G "$CGPF,$CGTQ" "$@" & R2=$!
  perf record -q -a -k CLOCK_MONOTONIC -g -F 499 -o $P.cpu.data "$@" & R3=$!
}

export_perf() {   # as tp_export.sh, while the containers run
  P=$OUT/$1
  perf script -f -i $P.trace.data -F comm,pid,tid,cpu,time,event,trace --ns 2>$P.trace.err | gzip > $P.trace.txt.gz
  perf script -f -i $P.cpu.data -F comm,pid,tid,cpu,time,ip,sym,dso --ns 2>$P.cpu.err | gzip > $P.cpu.txt.gz
  perf report -f -i $P.cpu.data --stdio --no-children --sort comm,dso,sym -g none --percent-limit 0.2 > $P.cpu-report.txt 2>/dev/null
  perf report -f -i $P.cpu.data --stdio --no-children --sort comm,dso,sym -g none --percent-limit 0.2 \
    --pid "$(qpid qdrant-pf),$(qpid qdrant-tq)" > $P.cpu-report-qdrant.txt 2>/dev/null
  perf sched -f timehist -i $P.trace.data -s > $P.timehist-summary.txt 2>/dev/null
}

variant() {   # $1 = fs, $2 = label, $3 = dir, $4 = advice, $5 = ra, $6 = round
  echo "## variant $2 round $6"
  cold "$1" "$3" "$4" "$5" || fail "cold $2 r$6"
  pass "$2-c$6"
  pass "$2-w$6"
}

phase_zfs() {
  docker inspect -f 'qdrant-pf before: image {{.Image}}, env {{.Config.Env}}, binds {{.HostConfig.Binds}}' qdrant-pf
  docker image inspect -f "image $TAG {{.Id}}" $TAG
  docker stop qdrant-pf >/dev/null
  sums /nvtest/qdrant-pf > $OUT/src.sha256
  for rs in 64 32; do
    ds=nvtest/pf-r$rs
    if ! zfs list -H $ds >/dev/null 2>&1; then
      zfs create -o quota=100G -o recordsize=${rs}K $ds || fail "create $ds"
      # tar, not cp: cp (coreutils 9.7) uses copy_file_range, and ZFS 2.3
      # then clones the blocks (zfs_bclone_enabled=1): the copy keeps the
      # 128K records of the source. The first zfs run of 2026-12-07 had
      # this defect (bclonesaved 9.68G); its r64/r32 results are invalid.
      (cd /nvtest/qdrant-pf && tar -cf - .) | (cd /nvtest/pf-r$rs && tar -xpf -) || fail "copy to $ds"
      sums /nvtest/pf-r$rs | cmp -s - $OUT/src.sha256 || fail "sha256 of $ds differs"
      echo "$ds: copy ok ($(wc -l < $OUT/src.sha256) files)"
    else
      echo "$ds exists: copy made before"
    fi
    echo "$ds: $(zfs get -H -o value recordsize,used $ds | tr '\n' ' ')"
  done
  BC=$(zpool get -Hp -o value bclonesaved nvtest)
  echo "nvtest bclonesaved $BC"
  [ "$BC" = 0 ] || fail "block clones on nvtest: the copies share the 128K records"
  case "$PHASE" in
    zfs-rs) VARS="1 3 4"; VARS2="4 3 1" ;;
    *) VARS="1 2 3 4"; VARS2="4 3 2 1" ;;
  esac
  for rnd in 1 2; do
    if [ $rnd = 1 ]; then ORDER=$VARS; else ORDER=$VARS2; fi
    for i in $ORDER; do
      case $i in
        1) variant zfs z-r128-random /nvtest/qdrant-pf random 0 $rnd ;;
        2) variant zfs z-r128-normal /nvtest/qdrant-pf normal 128 $rnd ;;
        3) variant zfs z-r64-random /nvtest/pf-r64 random 0 $rnd ;;
        4) variant zfs z-r32-random /nvtest/pf-r32 random 0 $rnd ;;
      esac
    done
  done
  # back to the TF state: qdrant-pf on /nvtest/qdrant-pf, random, ZFS read-ahead 0
  cold zfs /nvtest/qdrant-pf random 0 || fail "restore TF state"
}

phase_ext4() {
  docker inspect -f 'qdrant-pf before: image {{.Image}}, env {{.Config.Env}}, binds {{.HostConfig.Binds}}' qdrant-pf
  if zpool list -H nvtest >/dev/null 2>&1; then
    docker stop qdrant-pf >/dev/null
    docker rm qdrant-pf >/dev/null
    sums /nvtest/qdrant-pf > $OUT/src.sha256
    rm -rf $STAGE
    mkdir -p $STAGE
    cp -a /nvtest/qdrant-pf/. $STAGE/ || fail "copy to $STAGE"
    sync
    sums $STAGE | cmp -s - $OUT/src.sha256 || fail "sha256 of $STAGE differs"
    echo "stage copy ok: $(wc -l < $OUT/src.sha256) files, $(du -sh $STAGE | cut -f1) in $STAGE"
    zpool destroy nvtest || fail "zpool destroy nvtest"
    echo "pool nvtest destroyed $(date -Is)"
    wipefs -a "$PART" || fail "wipefs"
    mkfs.ext4 -q -F -L pftest -T largefile -m 0 -E lazy_itable_init=0,lazy_journal_init=0 "$PART" || fail "mkfs.ext4"
    mkdir -p $MNT
    mount -o noatime "$PART" $MNT || fail "mount"
    mkdir $MNT/qdrant-pf
    cp -a $STAGE/. $MNT/qdrant-pf/ || fail "copy to $MNT"
    sync
    sums $MNT/qdrant-pf | cmp -s - $OUT/src.sha256 || fail "sha256 on ext4 differs"
    echo "ext4 copy ok $(date -Is): $(df -h $MNT | tail -1)"
  else
    echo "nvtest does not exist: ext4 setup done before"
    mountpoint -q $MNT || mount -o noatime "$PART" $MNT || fail "mount"
    sums $MNT/qdrant-pf | cmp -s - $OUT/src.sha256 || echo "NOTE: ext4 files differ from src.sha256 (Qdrant wrote at start)"
  fi
  tune2fs -l "$PART" | grep -E 'Filesystem features|Block size|Inode count'
  for rnd in 1 2; do
    if [ $rnd = 1 ]; then ORDER="1 2 3 4 5"; else ORDER="5 4 3 2 1"; fi
    for i in $ORDER; do
      case $i in
        1) variant ext4 e-ra0 $MNT/qdrant-pf random 0 $rnd ;;
        2) variant ext4 e-ra40 $MNT/qdrant-pf random 40 $rnd ;;
        3) variant ext4 e-ra64 $MNT/qdrant-pf random 64 $rnd ;;
        4) variant ext4 e-ra128 $MNT/qdrant-pf random 128 $rnd ;;
        5) variant ext4 e-ra128-normal $MNT/qdrant-pf normal 128 $rnd ;;
      esac
    done
  done
  # left running: ext4, random (the Qdrant default), read-ahead 128 (the kernel default)
  cold ext4 $MNT/qdrant-pf random 128 || fail "final restart"
}

phase_xfs() {
  docker inspect -f 'qdrant-pf before: image {{.Image}}, env {{.Config.Env}}, binds {{.HostConfig.Binds}}' qdrant-pf
  docker rm -f qdrant-pf >/dev/null 2>&1
  if [ "$(blkid -o value -s TYPE "$PART")" != xfs ]; then
    sums $STAGE | cmp -s - $OUT/src.sha256 || fail "stage copy differs from src.sha256"
    echo "stage copy ok: $(wc -l < $OUT/src.sha256) files"
    if mountpoint -q $MNT; then umount $MNT || fail "umount"; fi
    wipefs -a "$PART" || fail "wipefs"
    mkfs.xfs -q -f -L pftest "$PART" || fail "mkfs.xfs"
    mount -o noatime "$PART" $MNT || fail "mount"
    mkdir $MNT/qdrant-pf
    cp -a $STAGE/. $MNT/qdrant-pf/ || fail "copy to $MNT"
    sync
    sums $MNT/qdrant-pf | cmp -s - $OUT/src.sha256 || fail "sha256 on xfs differs"
    echo "xfs copy ok $(date -Is): $(df -h $MNT | tail -1)"
  else
    echo "xfs exists: setup done before"
    mountpoint -q $MNT || mount -o noatime "$PART" $MNT || fail "mount"
  fi
  xfs_info $MNT | head -4
  for rnd in 1 2; do
    if [ $rnd = 1 ]; then ORDER="1 2 3 4"; else ORDER="4 3 2 1"; fi
    for i in $ORDER; do
      case $i in
        1) variant xfs x-ra0 $MNT/qdrant-pf random 0 $rnd ;;
        2) variant xfs x-ra40 $MNT/qdrant-pf random 40 $rnd ;;
        3) variant xfs x-ra64 $MNT/qdrant-pf random 64 $rnd ;;
        4) variant xfs x-ra128 $MNT/qdrant-pf random 128 $rnd ;;
      esac
    done
  done
  # left running: xfs, random, read-ahead 64
  cold xfs $MNT/qdrant-pf random 64 || fail "final restart"
}

phase_profile() {   # $1 = advice, $2 = ra
  DEVF=""
  for d in $DISKS; do DEVF="${DEVF:+$DEVF || }dev == $(devt $d)"; done
  echo "disks: $DISKS; block filter: $DEVF"
  CGPF=$(cg qdrant-pf); CGTQ=$(cg qdrant-tq)   # for the preflight; set again after cold (new container)
  perf_all $OUT/pre -- sleep 1
  wait $R1 && wait $R2 && wait $R3 || fail "perf preflight"
  rm -f $OUT/pre.*
  cold "$FS" $MNT/qdrant-pf "$1" "$2" || fail "cold profile"
  CGPF=$(cg qdrant-pf); CGTQ=$(cg qdrant-tq)
  for L in cold-full warm-full; do
    pass $L full
    export_perf $L
  done
}

{
  cd "$D" || exit 1
  echo "## TP2 $PHASE ${2:-} ${3:-} $(date -Is)"
  echo "scripts: $(sha256sum tp2_run.sh tp_bench.py tp_sample.py | cut -c1-16 | tr '\n' ' ')"
  DISKS="$NV $(zpool status -LP wdtest | awk '$1 ~ /^\/dev\//{sub("/dev/","",$1); print $1}' \
          | sed -E 's/[0-9]+$//' | sort -u | tr '\n' ' ')"
  echo "nvme dev: $NV ($(devt $NV)); hdd devs: ${DISKS#$NV }"
  echo "kernel $(uname -r); fault_around_bytes $(cat /sys/kernel/debug/fault_around_bytes 2>/dev/null || echo ?)," \
       "max_sectors_kb $(cat /sys/block/$NV/queue/max_sectors_kb)"
  free -g | sed -n 2p
  case "$PHASE" in
    zfs) phase_zfs ;;
    zfs-rs)   # repeat of lever 2 with real 64K/32K records: new copies
      docker stop qdrant-pf >/dev/null
      for rs in 64 32; do zfs destroy nvtest/pf-r$rs || fail "destroy nvtest/pf-r$rs"; done
      phase_zfs ;;
    ext4) phase_ext4 ;;
    xfs) phase_xfs ;;
    profile) phase_profile "$2" "$3" ;;
  esac
  echo "## end rc=0 $(date -Is)"
} >> "$LOG" 2>&1
chown -R $U "$OUT"
