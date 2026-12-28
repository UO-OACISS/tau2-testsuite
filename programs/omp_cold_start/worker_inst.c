/*
 * worker_inst.c — TAU-instrumented OpenMP worker unit for omp_cold_start.
 *
 * Strictly C89-compatible so PDT cparse instruments every function cleanly.
 */

#include <TAU.h>
#include <stdio.h>

#if (defined(__GNUC__) || defined(__clang__)) && !defined(PDT_PARSER)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

static volatile unsigned long g_omp_sink = 0;

NOINLINE unsigned long omp_cold_leaf_work(int tid, int iter) {
    unsigned long i;
    unsigned long acc = (unsigned long)(tid * 41 + iter * 13 + 7);
    for (i = 0; i < 60000UL; i++) {
        acc = (acc * 3UL) ^ (i + 17UL);
    }
    return acc;
}

NOINLINE unsigned long omp_cold_worker(int tid) {
    int i;
    unsigned long total = 0;
    for (i = 0; i < 5; i++) {
        total += omp_cold_leaf_work(tid, i);
    }
    #pragma omp critical
    {
        g_omp_sink += total;
    }
    return total;
}

NOINLINE void omp_cold_finalize(int nthreads, unsigned long checksum) {
    TAU_PROFILE_SET_NODE(0);
    printf("OMP_COLD_START_OK threads=%d checksum=%lu\n", nthreads, checksum);
    fflush(stdout);
}
