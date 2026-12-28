/*
 * teardown_stress.c — Detached/unjoined worker teardown race stress test.
 *
 * Exercises TAU's process-wide teardown (Tau_destructor_trigger /
 * Tau_profile_exit_all_threads / TauMetaData / TauMmapMemMgr / PAPI) while
 * detached worker threads continuously execute instrumented functions,
 * POSIX I/O, heap allocations, and TAU_METADATA() updates as main() exits
 * without joining them.
 *
 * Strictly C89-compatible so PDT cparse instruments every function cleanly.
 */

#include <TAU.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#if (defined(__GNUC__) || defined(__clang__)) && !defined(PDT_PARSER)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

#define NUM_DETACHED_WORKERS 6

static pthread_barrier_t g_start_barrier;
static volatile unsigned long g_sink = 0;

static NOINLINE unsigned long teardown_leaf_work(unsigned long seed) {
    unsigned long i;
    unsigned long acc = seed + 7UL;
    for (i = 0; i < 4000UL; i++) {
        acc = (acc * 3UL) ^ (i + 11UL);
    }
    g_sink += acc;
    return acc;
}

static NOINLINE unsigned long teardown_outer_work(int wid, int iter) {
    unsigned long acc = 0;
    acc += teardown_leaf_work((unsigned long)(wid * 131 + iter));
    acc += teardown_leaf_work((unsigned long)(wid * 257 + iter + 1));
    return acc;
}

static void *detached_worker_fn(void *arg) {
    int wid = *(int *)arg;
    int iter = 0;
    int fd;
    char fname[128];
    char io_buf[256];
    char tname[64];
    char mkey[64];
    char mval[32];
    char *heap_buf;
    size_t sz;
    ssize_t n;

    snprintf(fname, sizeof(fname), ".teardown_stress_t%d_%ld.tmp",
             wid, (long)getpid());
    fd = open(fname, O_CREAT | O_RDWR | O_TRUNC, 0600);
    if (fd >= 0) {
        /* Unlink immediately so no stray files remain when main() exits
         * without joining this detached worker. */
        unlink(fname);
    }

    memset(io_buf, (int)('A' + (wid % 26)), sizeof(io_buf));
    pthread_barrier_wait(&g_start_barrier);

    /* Run continuously until process exit tears down the runtime. */
    for (;;) {
        snprintf(tname, sizeof(tname), "detached_dyn_t%d_%d", wid, iter & 7);
        TAU_START(tname);
        teardown_outer_work(wid, iter);

        sz = 1024 + (size_t)((iter * 193 + wid * 73) % 8192);
        heap_buf = (char *)malloc(sz);
        if (heap_buf != NULL) {
            heap_buf[0] = (char)iter;
            heap_buf = (char *)realloc(heap_buf, sz + 512);
            if (heap_buf != NULL) {
                heap_buf[sz] = (char)wid;
                free(heap_buf);
            }
        }

        if (fd >= 0 && (iter & 3) == 0) {
            lseek(fd, 0, SEEK_SET);
            n = write(fd, io_buf, sizeof(io_buf));
            (void)n;
            lseek(fd, 0, SEEK_SET);
            n = read(fd, io_buf, sizeof(io_buf));
            (void)n;
        }

        if ((iter & 7) == 0) {
            snprintf(mkey, sizeof(mkey), "teardown_meta_w%d_s%d", wid, (iter >> 3) & 3);
            snprintf(mval, sizeof(mval), "iter_%d", iter);
            TAU_METADATA(mkey, mval);
        }

        TAU_STOP(tname);
        iter++;
    }
    return NULL;
}

int main(void) {
    pthread_attr_t attr;
    pthread_t th;
    static int worker_ids[NUM_DETACHED_WORKERS];
    int i;
    unsigned long main_acc = 0;

    TAU_PROFILE_SET_NODE(0);
    pthread_barrier_init(&g_start_barrier, NULL, NUM_DETACHED_WORKERS + 1);
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);

    for (i = 0; i < NUM_DETACHED_WORKERS; i++) {
        worker_ids[i] = i;
        if (pthread_create(&th, &attr, detached_worker_fn, &worker_ids[i]) != 0) {
            perror("pthread_create detached worker");
            return 1;
        }
    }
    pthread_attr_destroy(&attr);

    /* Ensure all detached workers are active in their hot loop. */
    pthread_barrier_wait(&g_start_barrier);

    TAU_METADATA("teardown_main_phase", "active");
    for (i = 0; i < 40; i++) {
        main_acc += teardown_outer_work(99, i);
        if ((i & 3) == 0) {
            usleep(3000);
        }
    }
    TAU_METADATA("teardown_main_phase", "exiting");

    printf("TEARDOWN_STRESS_OK acc=%lu\n", main_acc);
    fflush(stdout);

    /* Intentionally return from main() while detached workers are still running. */
    return 0;
}
