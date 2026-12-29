/*
 * lock_stress.c — Non-EBS stochastic locking & concurrency stress test for TAU.
 * Written in C89-compatible style so PDT cparse (edg44) parses it cleanly.
 */

#include <TAU.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#ifdef LOCK_STRESS_OMP
#include <omp.h>
#else
#include <pthread.h>
#endif

#if (defined(__GNUC__) || defined(__clang__)) && !defined(PDT_PARSER)
#define NOINLINE __attribute__((noinline))
#define ATOMIC_LOAD(p)     __atomic_load_n((p), __ATOMIC_ACQUIRE)
#define ATOMIC_STORE(p, v) __atomic_store_n((p), (v), __ATOMIC_RELEASE)
#else
#define NOINLINE
#define ATOMIC_LOAD(p)     (*(volatile int *)(p))
#define ATOMIC_STORE(p, v) (*(volatile int *)(p) = (v))
#endif

static volatile double g_sink = 0.0;

static NOINLINE double fanout_body(int x, int tag) {
    double v = (double)(x + tag) * 1.0001;
    int i;
    for (i = 0; i < 64; i++) {
        v = v * 0.9999 + (double)i;
    }
    return v;
}

/* 16 plain (non-macro) functions so PDT tau_instrumentor and CompInst both work. */
static NOINLINE double fanout_fn_0(int x)  { return fanout_body(x, 0); }
static NOINLINE double fanout_fn_1(int x)  { return fanout_body(x, 1); }
static NOINLINE double fanout_fn_2(int x)  { return fanout_body(x, 2); }
static NOINLINE double fanout_fn_3(int x)  { return fanout_body(x, 3); }
static NOINLINE double fanout_fn_4(int x)  { return fanout_body(x, 4); }
static NOINLINE double fanout_fn_5(int x)  { return fanout_body(x, 5); }
static NOINLINE double fanout_fn_6(int x)  { return fanout_body(x, 6); }
static NOINLINE double fanout_fn_7(int x)  { return fanout_body(x, 7); }
static NOINLINE double fanout_fn_8(int x)  { return fanout_body(x, 8); }
static NOINLINE double fanout_fn_9(int x)  { return fanout_body(x, 9); }
static NOINLINE double fanout_fn_10(int x) { return fanout_body(x, 10); }
static NOINLINE double fanout_fn_11(int x) { return fanout_body(x, 11); }
static NOINLINE double fanout_fn_12(int x) { return fanout_body(x, 12); }
static NOINLINE double fanout_fn_13(int x) { return fanout_body(x, 13); }
static NOINLINE double fanout_fn_14(int x) { return fanout_body(x, 14); }
static NOINLINE double fanout_fn_15(int x) { return fanout_body(x, 15); }

typedef double (*fanout_fn_t)(int);
static fanout_fn_t g_fanout[16] = {
    fanout_fn_0,  fanout_fn_1,  fanout_fn_2,  fanout_fn_3,
    fanout_fn_4,  fanout_fn_5,  fanout_fn_6,  fanout_fn_7,
    fanout_fn_8,  fanout_fn_9,  fanout_fn_10, fanout_fn_11,
    fanout_fn_12, fanout_fn_13, fanout_fn_14, fanout_fn_15
};

static void do_mem_io_step(int tid, int iter) {
    size_t sz = 2048 + (size_t)(((tid * 997 + iter * 257) % 16384));
    char *buf = (char *)malloc(sz);
    char fname[96];
    int fd;
    ssize_t n;

    if (buf) {
        buf[0] = (char)iter;
        buf = (char *)realloc(buf, sz + 1024);
        if (buf) {
            buf[sz] = (char)tid;
            free(buf);
        }
    }
    if ((iter & 15) == 0) {
        snprintf(fname, sizeof(fname), ".lock_stress_io_t%d_%d.tmp", tid, iter & 3);
        fd = open(fname, O_CREAT | O_WRONLY | O_TRUNC, 0600);
        if (fd >= 0) {
            n = write(fd, fname, strlen(fname));
            (void)n;
            close(fd);
            unlink(fname);
        }
    }
}

static void exercise_dynamic_tau(int tid, int iters) {
    double acc = 0.0;
    int i;
    char tname[64];
    char mkey[64];
    char mval[32];
    TAU_REGISTER_CONTEXT_EVENT(ctx_ev, "lock_stress_ctx_bytes");

    for (i = 0; i < iters; i++) {
        snprintf(tname, sizeof(tname), "dyn_timer_t%d_b%d", tid % 4, i % 16);
        TAU_START(tname);
        acc += g_fanout[(i + tid * 5) & 15](i);
        TAU_TRIGGER_CONTEXT_EVENT(ctx_ev, (double)(1024 + (i % 64)));
        do_mem_io_step(tid, i);
        TAU_STOP(tname);

        if ((i & 31) == 0) {
            snprintf(mkey, sizeof(mkey), "lock_stress_meta_t%d_%d", tid % 4, (i >> 5) & 3);
            snprintf(mval, sizeof(mval), "%d", i);
            TAU_METADATA(mkey, mval);
        }
    }
    g_sink += acc;
}

#ifndef LOCK_STRESS_OMP

static pthread_barrier_t g_fanout_barrier;
static volatile int g_dump_stop = 0;

static void *worker_fn(void *arg) {
    int tid = *(int *)arg;
    double acc = 0.0;
    int i;

    pthread_barrier_wait(&g_fanout_barrier);
    for (i = 0; i < 16; i++) {
        acc += g_fanout[(i + tid * 7) & 15](tid + i);
    }
    g_sink += acc;

    exercise_dynamic_tau(tid, 160);
    return NULL;
}

static void *ephemeral_wave_fn(void *arg) {
    int id = *(int *)arg;
    char tname[64];

    snprintf(tname, sizeof(tname), "wave_timer_%d", id % 8);
    TAU_START(tname);
    g_sink += g_fanout[id & 15](id);
    do_mem_io_step(id, id);
    TAU_STOP(tname);
    return NULL;
}

static void *dumper_fn(void *arg) {
    int dumps = 0;
    (void)arg;
    while (!ATOMIC_LOAD(&g_dump_stop) && dumps < 4) {
        usleep(15000);
        TAU_DB_DUMP();
        dumps++;
    }
    return NULL;
}

#endif /* !LOCK_STRESS_OMP */

int main(int argc, char **argv) {
#ifdef LOCK_STRESS_OMP
    static const int counts[3] = {2, 4, 8};
    int w, nt;
#else
    /* 6 persistent workers + 18*4 = 72 ephemeral threads (78 total) crosses
     * power-of-2 per-thread table growth boundaries (16 -> 32 -> 64) while
     * sibling workers concurrently read timers, PAPI, metadata, and dumps. */
    enum { NUM_WORKERS = 6, NUM_WAVES = 18, WAVE_WIDTH = 4 };
    pthread_t workers[NUM_WORKERS];
    int worker_ids[NUM_WORKERS];
    pthread_t ew[WAVE_WIDTH];
    int eids[WAVE_WIDTH];
    pthread_t dumper;
    int i, w, j;
#endif
    (void)argc;
    (void)argv;
    TAU_PROFILE_SET_NODE(0);

#ifdef LOCK_STRESS_OMP
    for (w = 0; w < 12; w++) {
        nt = counts[w % 3];
        #pragma omp parallel num_threads(nt)
        {
            int tid = omp_get_thread_num();
            int t;
            exercise_dynamic_tau(tid, 40);
            #pragma omp single
            {
                for (t = 0; t < 16; t++) {
                    #pragma omp task firstprivate(t, w)
                    {
                        char task_name[64];
                        snprintf(task_name, sizeof(task_name), "omp_task_%d", t % 8);
                        TAU_START(task_name);
                        g_sink += g_fanout[(t + w) & 15](t);
                        do_mem_io_step(t, w);
                        TAU_STOP(task_name);
                    }
                }
                #pragma omp taskwait
            }
        }
    }
#else
    pthread_barrier_init(&g_fanout_barrier, NULL, NUM_WORKERS);

    if (pthread_create(&dumper, NULL, dumper_fn, NULL) != 0) {
        perror("pthread_create dumper");
        return 1;
    }

    for (i = 0; i < NUM_WORKERS; i++) {
        worker_ids[i] = i;
        if (pthread_create(&workers[i], NULL, worker_fn, &worker_ids[i]) != 0) {
            perror("pthread_create worker");
            return 1;
        }
    }

    for (w = 0; w < NUM_WAVES; w++) {
        for (j = 0; j < WAVE_WIDTH; j++) {
            eids[j] = w * WAVE_WIDTH + j;
            if (pthread_create(&ew[j], NULL, ephemeral_wave_fn, &eids[j]) != 0) {
                perror("pthread_create ephemeral");
                return 1;
            }
        }
        for (j = 0; j < WAVE_WIDTH; j++) {
            pthread_join(ew[j], NULL);
        }
    }

    for (i = 0; i < NUM_WORKERS; i++) {
        pthread_join(workers[i], NULL);
    }

    ATOMIC_STORE(&g_dump_stop, 1);
    pthread_join(dumper, NULL);
    pthread_barrier_destroy(&g_fanout_barrier);
#endif

    printf("LOCK_STRESS_OK\n");
    fflush(stdout);
    return 0;
}
