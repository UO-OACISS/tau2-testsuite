/*
 * overhead_bench.c — Self-normalizing TAU measurement overhead microbenchmark.
 * Written in C89-compatible style for maximum compiler portability.
 */

#include <TAU.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

#ifdef OVERHEAD_PTHREAD
#include <pthread.h>
#endif

#if defined(__GNUC__) || defined(__clang__)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

static volatile double g_sink = 0.0;

static double thread_cpu_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts);
    return (double)ts.tv_sec * 1e9 + (double)ts.tv_nsec;
}

static int cmp_double(const void *a, const void *b) {
    double da = *(const double *)a;
    double db = *(const double *)b;
    return (da > db) - (da < db);
}

static double median(double *vals, int n) {
    qsort(vals, (size_t)n, sizeof(double), cmp_double);
    if (n % 2 == 1) {
        return vals[n / 2];
    }
    return 0.5 * (vals[n / 2 - 1] + vals[n / 2]);
}

static NOINLINE double work_plain_leaf(int i) {
    double v = (double)(i & 1023) * 1.0001;
    v = v * 0.9999 + 1.0;
    return v;
}

static NOINLINE double work_plain_outer(int i) {
    return work_plain_leaf(i);
}

static NOINLINE double work_tau_leaf(int i) {
    double v;
    TAU_PROFILE_TIMER(leaf_t, "overhead_bench_leaf", "double (int)", TAU_USER);
    TAU_PROFILE_START(leaf_t);
    v = (double)(i & 1023) * 1.0001;
    v = v * 0.9999 + 1.0;
    TAU_PROFILE_STOP(leaf_t);
    return v;
}

static NOINLINE double work_tau_outer(int i) {
    double v;
    TAU_PROFILE_TIMER(outer_t, "overhead_bench_outer", "double (int)", TAU_USER);
    TAU_PROFILE_START(outer_t);
    v = work_tau_leaf(i);
    TAU_PROFILE_STOP(outer_t);
    return v;
}

static double bench_plain_once(int iters) {
    double acc = 0.0;
    double t0, t1;
    int i;
    t0 = thread_cpu_ns();
    for (i = 0; i < iters; i++) {
        acc += work_plain_outer(i);
    }
    t1 = thread_cpu_ns();
    g_sink += acc;
    return (t1 - t0) / (double)(2 * iters);
}

static double bench_tau_once(int iters) {
    double acc = 0.0;
    double t0, t1;
    int i;
    t0 = thread_cpu_ns();
    for (i = 0; i < iters; i++) {
        acc += work_tau_outer(i);
    }
    t1 = thread_cpu_ns();
    g_sink += acc;
    return (t1 - t0) / (double)(2 * iters);
}

#ifdef OVERHEAD_PTHREAD
typedef struct {
    int iters;
    pthread_barrier_t *barrier;
    double ns_per_call;
} mt_arg_t;

static void *mt_worker(void *raw) {
    mt_arg_t *arg = (mt_arg_t *)raw;
    g_sink += work_tau_outer(0);
    pthread_barrier_wait(arg->barrier);
    arg->ns_per_call = bench_tau_once(arg->iters);
    return NULL;
}
#endif

int main(int argc, char **argv) {
    const char *mode = "flat";
    int iters = 200000;
    int trials = 5;
    int i, t, v;
    double plain_samples[15];
    double tau_samples[15];
    double base_ns, inst_ns, overhead_ns;
    double overhead_4t_ns = -1.0;
    double scaling_4t = -1.0;
    struct rusage ru;
    long max_rss_kb = 0;

    for (i = 1; i + 1 < argc; i++) {
        if (strcmp(argv[i], "--mode") == 0) {
            mode = argv[i + 1];
        } else if (strcmp(argv[i], "--iters") == 0) {
            v = atoi(argv[i + 1]);
            if (v >= 1000 && v <= 5000000) {
                iters = v;
            }
        } else if (strcmp(argv[i], "--trials") == 0) {
            v = atoi(argv[i + 1]);
            if (v >= 1 && v <= 15) {
                trials = v;
            }
        }
    }

    TAU_PROFILE_INIT(argc, argv);
    TAU_PROFILE_SET_NODE(0);

    (void)bench_plain_once(1000);
    (void)bench_tau_once(1000);

    for (t = 0; t < trials; t++) {
        plain_samples[t] = bench_plain_once(iters);
        tau_samples[t] = bench_tau_once(iters);
    }

    base_ns = median(plain_samples, trials);
    inst_ns = median(tau_samples, trials);
    overhead_ns = inst_ns - base_ns;
    if (overhead_ns < 0.0) {
        overhead_ns = 0.0;
    }

#ifdef OVERHEAD_PTHREAD
    {
        enum { NTHREADS = 4 };
        pthread_barrier_t barrier;
        pthread_t threads[NTHREADS];
        mt_arg_t args[NTHREADS];
        double mt_vals[NTHREADS];
        double inst_4t_ns, denom;
        int mt_iters = iters / 2;

        if (mt_iters < 2000) {
            mt_iters = 2000;
        }
        pthread_barrier_init(&barrier, NULL, NTHREADS);
        for (i = 0; i < NTHREADS; i++) {
            args[i].iters = mt_iters;
            args[i].barrier = &barrier;
            args[i].ns_per_call = 0.0;
            pthread_create(&threads[i], NULL, mt_worker, &args[i]);
        }
        for (i = 0; i < NTHREADS; i++) {
            pthread_join(threads[i], NULL);
            mt_vals[i] = args[i].ns_per_call;
        }
        pthread_barrier_destroy(&barrier);

        inst_4t_ns = median(mt_vals, NTHREADS);
        overhead_4t_ns = inst_4t_ns - base_ns;
        if (overhead_4t_ns < 0.0) {
            overhead_4t_ns = 0.0;
        }
        denom = (overhead_ns > 5.0) ? overhead_ns : 5.0;
        scaling_4t = overhead_4t_ns / denom;
    }
#endif

    if (getrusage(RUSAGE_SELF, &ru) == 0) {
        max_rss_kb = ru.ru_maxrss;
    }

    printf("Overhead Bench [%s]: base=%.2f ns/call, inst=%.2f ns/call, "
           "overhead=%.2f ns/call, 4t_overhead=%.2f ns/call, scaling_4t=%.2fx, "
           "max_rss=%ld KB\n",
           mode, base_ns, inst_ns, overhead_ns, overhead_4t_ns, scaling_4t,
           max_rss_kb);
    printf("TAU_OVERHEAD_SAMPLE={\"mode\":\"%s\",\"base_ns\":%.3f,"
           "\"inst_ns\":%.3f,\"overhead_ns\":%.3f,\"overhead_4t_ns\":%.3f,"
           "\"scaling_4t\":%.3f,\"max_rss_kb\":%ld}\n",
           mode, base_ns, inst_ns, overhead_ns, overhead_4t_ns, scaling_4t,
           max_rss_kb);
    fflush(stdout);
    return 0;
}
