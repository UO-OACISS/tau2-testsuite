/*
 * ebs_stress.c — Deterministic EBS / PAPI / Allocator / IO deadlock stress test.
 * Written in C89-compatible style so PDT cparse (edg44) parses it cleanly.
 */

#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#ifdef EBS_STRESS_MPI
#include <mpi.h>
#endif

#ifdef EBS_STRESS_OMP
#include <omp.h>
#else
#include <pthread.h>
#endif

#if (defined(__GNUC__) || defined(__clang__)) && !defined(PDT_PARSER)
#define ATOMIC_LOAD(p)      __atomic_load_n((p), __ATOMIC_ACQUIRE)
#define ATOMIC_STORE(p, v)  __atomic_store_n((p), (v), __ATOMIC_RELEASE)
#else
#define ATOMIC_LOAD(p)      (*(volatile int *)(p))
#define ATOMIC_STORE(p, v)  (*(volatile int *)(p) = (v))
#endif

static volatile int stop_flag = 0;
static int g_rank = 0;

static void do_scratch_io(int tid, size_t iter) {
    char fname[128];
    int fd;
    char buf[256];
    ssize_t n;

    snprintf(fname, sizeof(fname), ".ebs_stress_io_r%d_t%d_%lu.tmp",
             g_rank, tid, (unsigned long)(iter & 3));
    fd = open(fname, O_CREAT | O_WRONLY | O_TRUNC, 0600);
    if (fd >= 0) {
        memset(buf, (int)('A' + (iter % 26)), sizeof(buf));
        n = write(fd, buf, sizeof(buf));
        (void)n;
        close(fd);
        unlink(fname);
    }
}

static void hammer_step(void **ptrs, size_t idx, int tid) {
    size_t slot = idx & 63;
    size_t sz = 2048 + ((idx * 1031) % 65536);

    switch (idx & 3) {
        case 0:
            free(ptrs[slot]);
            ptrs[slot] = malloc(sz);
            break;
        case 1:
            ptrs[slot] = realloc(ptrs[slot], sz);
            break;
        case 2:
            free(ptrs[slot]);
            ptrs[slot] = calloc(1, sz);
            break;
        default:
            free(ptrs[slot]);
            ptrs[slot] = malloc(sz);
            break;
    }

    if (ptrs[slot] != NULL) {
        ((volatile char *)ptrs[slot])[0] = (char)idx;
        ((volatile char *)ptrs[slot])[sz - 1] = (char)(idx ^ 0x5A);
    }

    if ((idx & 511) == 0) {
        do_scratch_io(tid, idx >> 9);
    }
}

#ifndef EBS_STRESS_OMP

static void *alloc_hammer(void *arg) {
    int tid = *(int *)arg;
    void *ptrs[64];
    size_t idx = 0;
    int i;

    memset(ptrs, 0, sizeof(ptrs));
    while (!ATOMIC_LOAD(&stop_flag)) {
        hammer_step(ptrs, idx, tid);
        idx++;
    }

    for (i = 0; i < 64; i++) {
        free(ptrs[i]);
    }
    return NULL;
}

static void *worker_thread(void *arg) {
    int seed = *(int *)arg;
    volatile double acc = 0.0;
    int i;
    void *p;

    for (i = 0; i < 50000; i++) {
        acc += (double)(i + seed) * 0.5;
    }
    p = malloc(4096 + (size_t)((seed * 97) % 16384));
    if (p) {
        ((volatile char *)p)[0] = (char)acc;
        free(p);
    }
    return NULL;
}

#else /* EBS_STRESS_OMP */

static double omp_wave_work(int wave, int nthreads) {
    double total = 0.0;
    #pragma omp parallel num_threads(nthreads) reduction(+:total)
    {
        int tid = omp_get_thread_num();
        void *ptrs[64];
        double local = 0.0;
        size_t idx;
        int k, i;

        memset(ptrs, 0, sizeof(ptrs));
        for (idx = 0; idx < 400; idx++) {
            hammer_step(ptrs, idx + (size_t)(wave * 31 + tid * 7), tid);
            for (k = 0; k < 200; k++) {
                local += (double)(k + tid) * 0.25;
            }
        }
        for (i = 0; i < 64; i++) {
            free(ptrs[i]);
        }
        total += local;
    }
    return total;
}

#endif /* EBS_STRESS_OMP */

static int parse_waves(int argc, char **argv, int default_waves) {
    int waves = default_waves;
    int i, parsed;

    for (i = 1; i + 1 < argc; i++) {
        if (strcmp(argv[i], "--waves") == 0) {
            parsed = atoi(argv[i + 1]);
            if (parsed > 0 && parsed <= 128) {
                waves = parsed;
            }
        }
    }
    return waves;
}

int main(int argc, char **argv) {
#ifdef EBS_STRESS_MPI
    int provided = 0;
#endif
    int waves;
#ifdef EBS_STRESS_OMP
    static const int thread_counts[3] = {2, 4, 8};
    volatile double sink = 0.0;
    int w, nt;
#else
    enum { NUM_HAMMERS = 4, WAVE_WIDTH = 4 };
    pthread_t hammers[NUM_HAMMERS];
    int hammer_ids[NUM_HAMMERS];
    pthread_t workers[WAVE_WIDTH];
    int seeds[WAVE_WIDTH];
    int i, iter, j;
#endif

#ifdef EBS_STRESS_MPI
    MPI_Init_thread(&argc, &argv, MPI_THREAD_MULTIPLE, &provided);
    MPI_Comm_rank(MPI_COMM_WORLD, &g_rank);
#endif

    waves = parse_waves(argc, argv, 20);

#ifdef EBS_STRESS_OMP
    for (w = 0; w < waves; w++) {
        nt = thread_counts[w % 3];
        sink += omp_wave_work(w, nt);
    }
    (void)sink;
#else
    for (i = 0; i < NUM_HAMMERS; i++) {
        hammer_ids[i] = i;
        if (pthread_create(&hammers[i], NULL, alloc_hammer, &hammer_ids[i]) != 0) {
            perror("pthread_create hammer");
            return 1;
        }
    }

    for (iter = 0; iter < waves; iter++) {
        for (j = 0; j < WAVE_WIDTH; j++) {
            seeds[j] = iter * WAVE_WIDTH + j;
            if (pthread_create(&workers[j], NULL, worker_thread, &seeds[j]) != 0) {
                perror("pthread_create worker");
                ATOMIC_STORE(&stop_flag, 1);
                return 1;
            }
        }
        for (j = 0; j < WAVE_WIDTH; j++) {
            pthread_join(workers[j], NULL);
        }
#ifdef EBS_STRESS_MPI
        if ((iter + 1) % 5 == 0) {
            MPI_Barrier(MPI_COMM_WORLD);
        }
#endif
    }

    ATOMIC_STORE(&stop_flag, 1);
    for (i = 0; i < NUM_HAMMERS; i++) {
        pthread_join(hammers[i], NULL);
    }
#endif /* EBS_STRESS_OMP */

#ifdef EBS_STRESS_MPI
    MPI_Barrier(MPI_COMM_WORLD);
    MPI_Finalize();
#endif

    if (g_rank == 0) {
        printf("STRESS_TEST_OK\n");
        fflush(stdout);
    }
    return 0;
}
