#!/bin/sh
# T1 second run (2026-11-03), after the main run ended:
#  1. the weighted symmetric kernels (added by t1_turbo_simd_320.patch),
#  2. the inline-asm VPDPBUSD test (vpdpbusd_asm.c),
#  3. the clock of one core under each kind of code.
# All on CPU 2, one process. turbostat reads the clock of CPU 2 only.
#
#   sudo sh /home/<user>/tq-t1/t1_extra.sh
#
# Changes to the host: writes ~/tq-t1/results-<date>/t1_extra.log and
# compiles ~/tq-t1/vpdpbusd_asm. Qdrant is not touched.
set -u
U=<user>
D=/home/$U/tq-t1
B=$D/qdrant/target/release/deps/turbo_simd-a4e6f8bbe42e7330
OUT=$D/results-$(date +%F)
CRIT="--bench --warm-up-time 2 --measurement-time 5 --noplot"
TS="turbostat --quiet --cpu 2 --show CPU,Busy%,Bzy_MHz"
# A variable, not a shell function: turbostat starts its argument as a program.
AS="runuser -u $U -- env"
{
  echo "## weighted symmetric kernels, cold (64 MB pool)"
  $TS $AS TURBO_SIMD_DIMS=320 CRITERION_HOME=$OUT/crit-3a taskset -c 2 $B $CRIT '_score_weighted_cold/' 2>&1
  echo "## weighted symmetric kernels, hot (16 KB pool)"
  $TS $AS TURBO_SIMD_DIMS=320 TURBO_SIMD_POOL_KB=16 CRITERION_HOME=$OUT/crit-3b taskset -c 2 $B $CRIT '_score_weighted_cold/' 2>&1

  echo "## clock of one core: 4-bit VNNI kernel, hot"
  $TS $AS TURBO_SIMD_DIMS=320 TURBO_SIMD_POOL_KB=16 CRITERION_HOME=$OUT/crit-3c taskset -c 2 $B $CRIT --exact query4bit_dotprod_cold/avx512_vnni/320 2>&1
  echo "## clock of one core: 4-bit AVX2 kernel, hot"
  $TS $AS TURBO_SIMD_DIMS=320 TURBO_SIMD_POOL_KB=16 CRITERION_HOME=$OUT/crit-3c taskset -c 2 $B $CRIT --exact query4bit_dotprod_cold/avx2/320 2>&1
  echo "## clock of one core: scalar integer loop (no vector code), 5 s"
  $TS $AS taskset -c 2 timeout 5 sh -c 'while :; do :; done' 2>&1

  echo "## inline-asm VPDPBUSD test"
  runuser -u $U -- gcc -O2 -mavx512f -mavx512vnni -o $D/vpdpbusd_asm $D/vpdpbusd_asm.c
  objdump -d --no-show-raw-insn $D/vpdpbusd_asm | grep -m1 -B2 -A18 'vpdpbusd'
  $TS $AS taskset -c 2 $D/vpdpbusd_asm 2>&1
  echo "## inline-asm test, 48 copies (CPUs 0-47)"
  turbostat --quiet --Summary --show Busy%,Bzy_MHz,PkgWatt sh -c "
    i=0; while [ \$i -lt 48 ]; do runuser -u $U -- taskset -c \$i $D/vpdpbusd_asm > $OUT/asm48-\$i.txt & i=\$((i+1)); done; wait" 2>&1
  # Each process prints fma512_acc16 three times; keep the last line of
  # each kernel in each file (after the warm-up), then sum over processes.
  awk '{v[FILENAME " " $1] = $2}
       END {for (x in v) {split(x, p, " "); s[p[2]] += v[x]; n[p[2]]++}
            for (k in s) printf "%s: sum %.1f G instr/s over %d processes\n", k, s[k], n[k]}' \
    $OUT/asm48-*.txt
} > "$OUT/t1_extra.log" 2>&1
chown -R $U "$OUT"
echo done
