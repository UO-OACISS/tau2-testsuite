/*
 * papi_check.c — Deterministic PAPI hardware counter accuracy test.
 *
 * Uses scaling laws and differential micro-workloads inside NOINLINE,
 * volatile-guarded C89 kernels so verification is portable across Intel,
 * AMD, and ARM64 CPUs without fragile ISA-specific magic constants:
 *
 *   1. Linear scaling (PAPI_TOT_INS, PAPI_BR_INS):
 *      papi_work_1x (N=2,000,000) vs papi_work_4x (4*N) -> 4.0x ratio.
 *   2. Cache miss contrast (PAPI_L1_DCM, PAPI_L2_DCM):
 *      papi_cache_hot (4 KiB L1-resident) vs papi_cache_cold (32 MiB
 *      pseudo-random 64B-stride pointer chase, 524,288 hops) -> >=10x ratio.
 *   3. Branch misprediction contrast (PAPI_BR_MSP):
 *      papi_branch_predictable (monotonic) vs papi_branch_unpredictable
 *      (32-bit Galois LFSR with branch-enforcing volatile side-effects,
 *      K=1,000,000) -> >=0.25*K misses and >=10x predictable.
 *   4. Nested Incl/Excl conservation:
 *      papi_outer (1x self work + calls papi_inner doing 3x work) ->
 *      Incl(outer) == Excl(outer) + Incl(inner) and Incl(inner)/Excl(outer) ~ 3x.
 *   5. Double-precision FP scaling (optional PAPI_DP_OPS / PAPI_FP_OPS):
 *      papi_fp_1x (N_FP) vs papi_fp_4x (4*N_FP) -> 4.0x ratio.
 *   6. Per-thread isolation (USE_PTHREADS):
 *      4 threads synchronized via barrier; every thread runs 1x/4x work, and
 *      threads 0-1 run 1x in papi_thread_asym while threads 2-3 run 4x.
 *
 * Strictly C89-compatible so PDT cparse instruments every function cleanly.
 */

#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200112L
#endif

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef USE_PTHREADS
#include <pthread.h>
#define NUM_THREADS 4
#endif

#if defined(__GNUC__) && !defined(PDT_PARSER)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

#define WORK_1X_ITERS    2000000UL
#define WORK_3X_ITERS    (3UL * WORK_1X_ITERS)
#define WORK_4X_ITERS    (4UL * WORK_1X_ITERS)

#define FP_1X_ITERS      1000000UL
#define FP_4X_ITERS      (4UL * FP_1X_ITERS)

/* Cache buffers: 4 KiB hot (64 cache lines), 32 MiB cold (524,288 cache lines) */
#define CACHE_LINE_BYTES 64UL
#define CACHE_HOT_LINES  64UL
#define CACHE_COLD_LINES 524288UL
#define CACHE_HOPS       524288UL

/* Branch workload iterations */
#define BRANCH_ITERS     1000000UL

static volatile unsigned long g_work_scale = 1UL;
static volatile unsigned long g_sink_u = 0;
static volatile double g_sink_d = 0.0;
static volatile unsigned long g_branch_sink_a = 0;
static volatile unsigned long g_branch_sink_b = 0;

/* Shared read-only pointer-chasing tables (initialized once before timing) */
static uint32_t *g_hot_next = NULL;
static uint32_t *g_cold_next = NULL;

static int init_cache_tables(void) {
    size_t i;
    size_t stride_u32 = CACHE_LINE_BYTES / sizeof(uint32_t);
    uint32_t *perm = NULL;
    uint32_t rng = 0x12345678u;

    g_hot_next = (uint32_t *)calloc(CACHE_HOT_LINES * stride_u32, sizeof(uint32_t));
    g_cold_next = (uint32_t *)calloc(CACHE_COLD_LINES * stride_u32, sizeof(uint32_t));
    perm = (uint32_t *)malloc(CACHE_COLD_LINES * sizeof(uint32_t));
    if (!g_hot_next || !g_cold_next || !perm) {
        fprintf(stderr, "papi_check: failed to allocate cache tables\n");
        free(perm);
        return 1;
    }

    /* Hot table: simple cycle across 64 cache lines (4 KiB, fits easily in L1d) */
    for (i = 0; i < CACHE_HOT_LINES; i++) {
        g_hot_next[i * stride_u32] = (uint32_t)((i + 1UL) % CACHE_HOT_LINES);
    }

    /* Cold table: single random permutation cycle across 524,288 cache lines
     * (32 MiB) using Fisher-Yates so hardware stride prefetchers cannot predict
     * the next cache line. */
    for (i = 0; i < CACHE_COLD_LINES; i++) {
        perm[i] = (uint32_t)i;
    }
    for (i = CACHE_COLD_LINES - 1UL; i > 0UL; i--) {
        uint32_t j;
        uint32_t tmp;
        rng = rng * 1664525u + 1013904223u;
        j = rng % (uint32_t)(i + 1UL);
        tmp = perm[i];
        perm[i] = perm[j];
        perm[j] = tmp;
    }
    for (i = 0; i < CACHE_COLD_LINES - 1UL; i++) {
        g_cold_next[(size_t)perm[i] * stride_u32] = perm[i + 1UL];
    }
    g_cold_next[(size_t)perm[CACHE_COLD_LINES - 1UL] * stride_u32] = perm[0];

    free(perm);
    return 0;
}

/* Helper loop body kept identical across 1x/3x/4x so instruction/branch ratio
 * tracks the iteration count closely regardless of compiler optimization level. */
static NOINLINE unsigned long papi_work_1x(void) {
    volatile unsigned long n = WORK_1X_ITERS * g_work_scale;
    unsigned long i;
    unsigned long acc = 1UL;
    volatile unsigned long step = 3UL;

    for (i = 0; i < n; i++) {
        acc = (acc + step) ^ (i & 7UL);
    }
    g_sink_u += acc;
    return acc;
}

static NOINLINE unsigned long papi_work_4x(void) {
    volatile unsigned long n = WORK_4X_ITERS * g_work_scale;
    unsigned long i;
    unsigned long acc = 1UL;
    volatile unsigned long step = 3UL;

    for (i = 0; i < n; i++) {
        acc = (acc + step) ^ (i & 7UL);
    }
    g_sink_u += acc;
    return acc;
}

static NOINLINE unsigned long papi_inner(void) {
    volatile unsigned long n = WORK_3X_ITERS * g_work_scale;
    unsigned long i;
    unsigned long acc = 1UL;
    volatile unsigned long step = 3UL;

    for (i = 0; i < n; i++) {
        acc = (acc + step) ^ (i & 7UL);
    }
    g_sink_u += acc;
    return acc;
}

static NOINLINE unsigned long papi_outer(void) {
    volatile unsigned long n = WORK_1X_ITERS * g_work_scale;
    unsigned long i;
    unsigned long acc = 1UL;
    volatile unsigned long step = 3UL;
    unsigned long inner_res;

    for (i = 0; i < n; i++) {
        acc = (acc + step) ^ (i & 7UL);
    }
    inner_res = papi_inner();
    g_sink_u += acc + inner_res;
    return acc + inner_res;
}

static NOINLINE unsigned long papi_cache_hot(void) {
    const uint32_t *tbl = g_hot_next;
    size_t stride_u32 = CACHE_LINE_BYTES / sizeof(uint32_t);
    uint32_t idx = 0;
    unsigned long i;

    /* Warm up the 4 KiB table into L1d */
    for (i = 0; i < CACHE_HOT_LINES * 4UL; i++) {
        idx = tbl[(size_t)idx * stride_u32];
    }
    for (i = 0; i < CACHE_HOPS; i++) {
        idx = tbl[(size_t)idx * stride_u32];
    }
    g_sink_u += (unsigned long)idx;
    return (unsigned long)idx;
}

static NOINLINE unsigned long papi_cache_cold(void) {
    const uint32_t *tbl = g_cold_next;
    size_t stride_u32 = CACHE_LINE_BYTES / sizeof(uint32_t);
    uint32_t idx = 0;
    unsigned long i;

    for (i = 0; i < CACHE_HOPS; i++) {
        idx = tbl[(size_t)idx * stride_u32];
    }
    g_sink_u += (unsigned long)idx;
    return (unsigned long)idx;
}

/* Volatile stores in separate arms prevent GCC/Clang/NVHPC/ICX from lowering
 * the conditional into cmov/csel, guaranteeing a real hardware branch. */
static NOINLINE unsigned long papi_branch_predictable(void) {
    volatile unsigned long n = BRANCH_ITERS;
    unsigned long i;
    unsigned long acc = 0;

    for (i = 0; i < n; i++) {
        if (i < n) {
            g_branch_sink_a = acc + 1UL;
            acc += 3UL;
        } else {
            g_branch_sink_b = acc + 2UL;
            acc ^= 5UL;
        }
    }
    g_sink_u += acc;
    return acc;
}

static NOINLINE unsigned long papi_branch_unpredictable(void) {
    volatile unsigned long n = BRANCH_ITERS;
    unsigned long i;
    uint32_t lfsr = 0xACE1u;
    unsigned long acc = 0;

    for (i = 0; i < n; i++) {
        /* 32-bit maximal-length Galois LFSR (poly 0x80200003) */
        uint32_t bit = lfsr & 1u;
        lfsr >>= 1;
        if (bit) {
            lfsr ^= 0x80200003u;
            g_branch_sink_a = acc + (unsigned long)lfsr;
            acc += 3UL;
        } else {
            g_branch_sink_b = acc ^ (unsigned long)lfsr;
            acc += 7UL;
        }
    }
    g_sink_u += acc;
    return acc;
}

static NOINLINE double papi_fp_1x(void) {
    volatile unsigned long n = FP_1X_ITERS;
    unsigned long i;
    volatile double a = 1.0000001;
    volatile double b = 0.0000003;
    double acc = 1.0;

    for (i = 0; i < n; i++) {
        acc = acc * a + b;
        if (acc > 1e6) {
            acc = 1.0;
        }
    }
    g_sink_d += acc;
    return acc;
}

static NOINLINE double papi_fp_4x(void) {
    volatile unsigned long n = FP_4X_ITERS;
    unsigned long i;
    volatile double a = 1.0000001;
    volatile double b = 0.0000003;
    double acc = 1.0;

    for (i = 0; i < n; i++) {
        acc = acc * a + b;
        if (acc > 1e6) {
            acc = 1.0;
        }
    }
    g_sink_d += acc;
    return acc;
}

#ifdef USE_PTHREADS
static NOINLINE unsigned long papi_thread_asym(unsigned long iters) {
    volatile unsigned long n = iters;
    unsigned long i;
    unsigned long acc = 1UL;
    volatile unsigned long step = 3UL;

    for (i = 0; i < n; i++) {
        acc = (acc + step) ^ (i & 7UL);
    }
    g_sink_u += acc;
    return acc;
}

typedef struct {
    int tid;
    pthread_barrier_t *barrier;
    unsigned long res;
} worker_arg_t;

static void *worker_entry(void *arg) {
    worker_arg_t *wa = (worker_arg_t *)arg;
    unsigned long iters;
    unsigned long r = 0;

    /* Synchronize all 4 threads so they execute concurrently */
    pthread_barrier_wait(wa->barrier);
    r += papi_work_1x();
    r += papi_work_4x();
    iters = (wa->tid < 2) ? WORK_1X_ITERS : WORK_4X_ITERS;
    r += papi_thread_asym(iters);
    wa->res = r;
    return NULL;
}
#endif

int main(int argc, char **argv) {
    int rc = 0;
    int argi;
#ifdef USE_PTHREADS
    pthread_t threads[NUM_THREADS];
    worker_arg_t args[NUM_THREADS];
    pthread_barrier_t barrier;
    int i;
#endif

    for (argi = 1; argi < argc; argi++) {
        if (strcmp(argv[argi], "--multiplex") == 0) {
            g_work_scale = 50UL;
        }
    }

    rc = init_cache_tables();
    if (rc != 0) {
        return rc;
    }

#ifdef USE_PTHREADS
    if (pthread_barrier_init(&barrier, NULL, NUM_THREADS) != 0) {
        perror("pthread_barrier_init");
        return 2;
    }
    for (i = 0; i < NUM_THREADS; i++) {
        args[i].tid = i;
        args[i].barrier = &barrier;
        args[i].res = 0;
        if (pthread_create(&threads[i], NULL, worker_entry, &args[i]) != 0) {
            perror("pthread_create");
            return 3;
        }
    }
    for (i = 0; i < NUM_THREADS; i++) {
        pthread_join(threads[i], NULL);
    }
    pthread_barrier_destroy(&barrier);
#else
    papi_work_1x();
    papi_work_4x();
    papi_outer();
    papi_cache_hot();
    papi_cache_cold();
    papi_branch_predictable();
    papi_branch_unpredictable();
    papi_fp_1x();
    papi_fp_4x();
#endif

    free(g_hot_next);
    free(g_cold_next);

    printf("PAPI_CHECK_OK sink=%lu fp=%.3f\n",
           (unsigned long)g_sink_u, (double)g_sink_d);
    fflush(stdout);
    return 0;
}
