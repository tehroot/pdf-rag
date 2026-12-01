#!/bin/sh
# T1: TurboQuant kernel benchmark at dim 320 on vector-store.
#
# Runs as root (turbostat needs root) in a transient systemd unit, so the
# run does not depend on the ssh session:
#
#   sudo systemd-run --unit=tq-t1 --collect sh /home/<user>/tq-t1/t1_run.sh
#
# The benchmark processes run as <user> (runuser). Changes to the
# host: writes /home/<user>/tq-t1/results-<date>/ only. Qdrant and
# its data are not touched. The 48-core part loads every physical core
# for about 5 minutes, so production Qdrant search is slower during it.
set -u
U=<user>
B=/home/$U/tq-t1/qdrant/target/release/deps/turbo_simd-a4e6f8bbe42e7330
OUT=/home/$U/tq-t1/results-$(date +%F)
mkdir -p "$OUT" && chown $U "$OUT"
# --bench: without it, a criterion binary runs each benchmark once as a test.
CRIT="--bench --warm-up-time 2 --measurement-time 5 --noplot"

# One benchmark process as the user, pinned to one CPU.
#   $1 CPU, $2 pool KB (empty = default 64 MB), $3 criterion home, $4.. args
bench() {
  cpu=$1; pool=$2; home=$3; shift 3
  runuser -u $U -- env TURBO_SIMD_DIMS=320 CRITERION_HOME="$home" \
    ${pool:+TURBO_SIMD_POOL_KB=$pool} taskset -c "$cpu" "$B" $CRIT "$@"
}

{
  echo "## host state at start"
  date -Is; uptime
  docker ps --format '{{.Names}} {{.Status}}'

  # --- Part 1: one core (CPU 2, socket 0), all 49 benchmarks at dim 320.
  # Pass a: default pool (64 MB, shuffled) = every call misses cache (DRAM).
  # Pass b: 16 KB pool = fits L1d (32 KB) = kernel compute only.
  #         The scan groups need >= 512 vectors, so pass b skips them.
  # Pass c: 512 KB pool = fits L2 (1 MB), scan groups only.
  echo "## part 1a: 1 core, cold (64 MB pool)"
  bench 2 "" "$OUT/crit-1a" '/320$'
  echo "## part 1b: 1 core, hot L1 (16 KB pool), no scan groups"
  bench 2 16 "$OUT/crit-1b" '^query(4|2|1)bit_(dotprod_cold|score_cold|wide_dotprod_cold|vs_bq).*/320$'
  echo "## part 1c: 1 core, hot L2 (512 KB pool), scan groups"
  bench 2 512 "$OUT/crit-1c" '_dotprod_scan/.*/320$'

  # --- Part 2: N processes, one per physical core, all run the same
  # kernel at the same time. 24 = socket 0 (CPUs 0-23); 48 = both sockets
  # (CPUs 0-47). turbostat gives the clock and power over each run.
  for pool in "" 16; do
    for n in 24 48; do
      for k in query4bit_dotprod_cold/avx2/320 query4bit_dotprod_cold/avx512_vnni/320 \
               query2bit_dotprod_cold/avx2/320 query2bit_dotprod_cold/avx512_vnni/320 \
               query4bit_score_cold/avx2/320 query4bit_score_cold/avx512_vnni/320; do
        tag="n$n-pool${pool:-64M}-$(echo "$k" | tr / _)"
        echo "## part 2: $tag"
        turbostat --quiet --Summary --show Busy%,Bzy_MHz,Avg_MHz,PkgWatt sh -c "
          i=0; while [ \$i -lt $n ]; do
            runuser -u $U -- env TURBO_SIMD_DIMS=320 CRITERION_HOME=$OUT/crit-2/$tag/\$i \
              ${pool:+TURBO_SIMD_POOL_KB=$pool} taskset -c \$i $B $CRIT --exact $k \
              > $OUT/p2-$tag-\$i.txt 2>&1 &
            i=\$((i+1))
          done; wait" 2>&1
        # criterion line: "time:   [low unit mid unit high unit]" -> "mid unit"
        grep -h 'time:' "$OUT"/p2-"$tag"-*.txt \
          | sed -E 's/.*time: +\[[^ ]+ [^ ]+ ([^ ]+) ([^ ]+).*/\1 \2/' | sort -n \
          | awk '{a[NR]=$1; u=$2} END {print "per-process mid time (" u "): min", a[1], "median", a[int((NR+1)/2)], "max", a[NR], "n", NR}'
      done
    done
  done
  echo "## end"; date -Is
} > "$OUT/t1.log" 2>&1
chown -R $U "$OUT"
