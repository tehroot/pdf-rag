// T1: VPDPBUSD and VFMADD throughput with no register copies.
//
// T0 found 0.79 VPDPBUSD per cycle with `peak vnni512`. Its loop (gcc 14
// -O3) has about two zmm register copies for each VPDPBUSD; the FMA loop
// has none. This test writes the loop in inline asm, so the loop holds
// only the measured instruction, the counter and the branch.
//
// Each kernel: N independent zmm accumulators, each updated once per
// iteration. One thread. Pin it with taskset.
//
// The FMA kernel runs at 2 per cycle on this CPU (T0, turbostat). Both
// kernels are 512-bit "heavy" instructions, so they run at the same
// clock. Thus  VPDPBUSD per cycle = 2 x (VPDPBUSD rate / FMA rate).
//
//   gcc -O2 -mavx512f -mavx512vnni -o vpdpbusd_asm vpdpbusd_asm.c
//   taskset -c 2 ./vpdpbusd_asm
#include <stdio.h>
#include <time.h>

#define IT 200000000L

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

// One instruction on accumulator zmm<i>; inputs in zmm30, zmm31.
#define X(op, i) op " %%zmm31, %%zmm30, %%zmm" #i "\n\t"
#define X8(op)  X(op, 0) X(op, 1) X(op, 2) X(op, 3) X(op, 4) X(op, 5) X(op, 6) X(op, 7)
#define X16(op) X8(op) X(op, 8) X(op, 9) X(op, 10) X(op, 11) X(op, 12) X(op, 13) X(op, 14) X(op, 15)

// All registers start at zero. Integer results do not depend on the
// values; for FMA, 0 x 0 + 0 stays 0, so no denormal or NaN can occur.
#define Z(i) "vpxord %%zmm" #i ", %%zmm" #i ", %%zmm" #i "\n\t"
#define ZERO_ALL Z(0) Z(1) Z(2) Z(3) Z(4) Z(5) Z(6) Z(7) Z(8) Z(9) Z(10) Z(11) \
    Z(12) Z(13) Z(14) Z(15) Z(30) Z(31)
#define CLOBBER "zmm0", "zmm1", "zmm2", "zmm3", "zmm4", "zmm5", "zmm6", "zmm7", "zmm8", \
    "zmm9", "zmm10", "zmm11", "zmm12", "zmm13", "zmm14", "zmm15", "zmm30", "zmm31", "cc"

#define KERNEL(NAME, BODY, N)                                                   \
    static void NAME(void) {                                                    \
        long n = IT;                                                            \
        double t = now();                                                       \
        __asm__ volatile(                                                       \
            ZERO_ALL                                                            \
            "1:\n\t" BODY "dec %0\n\tjnz 1b\n\t"                                \
            : "+r"(n) : : CLOBBER);                                             \
        t = now() - t;                                                          \
        printf("%-28s %6.3f G instr/s\n", #NAME, (double)IT * (N) / t / 1e9);   \
    }

KERNEL(fma512_acc16, X16("vfmadd231ps"), 16)
KERNEL(vpdpbusd512_acc16, X16("vpdpbusd"), 16)
KERNEL(vpdpbusd512_acc8, X8("vpdpbusd"), 8)

int main(void) {
    // Warm-up: the first AVX-512 code runs at a lower rate until the
    // core changes its clock license.
    fma512_acc16();
    fma512_acc16();
    vpdpbusd512_acc16();
    vpdpbusd512_acc8();
    fma512_acc16();
    return 0;
}
