/*
 * mpi_pthread_check.c — Deterministic MPI + pthread thread-count & daemon
 * suppression test (plus MPI-4 multi-threaded MPI_Session_init when supported).
 *
 * Each MPI rank spawns exactly K = 2 user pthreads that perform compute,
 * POSIX I/O, and heap allocations (and, under MPI-4 with MPI_THREAD_MULTIPLE,
 * concurrently invoke MPI_Session_init / MPI_Session_finalize to exercise
 * nestable/atomic Tau_disable_pthread_tracking()).
 *
 * Under tau_exec -io -memory, every rank MUST emit exactly K + 1 = 3 thread
 * profiles (main + 2 user workers) — no spurious OpenMPI/MPICH/PMIx/UCX
 * progress or async daemon thread profiles.
 *
 * Strictly C89-compatible so PDT cparse instruments every function cleanly.
 */

#include <mpi.h>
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

#define NUM_USER_WORKERS 2

struct worker_arg {
    int rank;
    int wid;
    int can_mt_mpi;
};

static pthread_barrier_t g_worker_barrier;
static volatile unsigned long g_sink = 0;

static NOINLINE unsigned long mpi_pthread_worker_work(int rank, int wid) {
    unsigned long i;
    unsigned long acc = (unsigned long)(rank * 37 + wid * 17 + 1);
    for (i = 0; i < 40000UL; i++) {
        acc = (acc * 5UL) ^ (i + 19UL);
    }
    g_sink += acc;
    return acc;
}

static void *worker_fn(void *arg) {
    struct worker_arg *wa = (struct worker_arg *)arg;
    char fname[128];
    char payload[512];
    char *heap_buf;
    int fd;
    ssize_t n;

    mpi_pthread_worker_work(wa->rank, wa->wid);

    /* Exercise -memory and -io wrappers on user worker threads. */
    heap_buf = (char *)malloc(8192);
    if (heap_buf != NULL) {
        memset(heap_buf, (int)(wa->rank + wa->wid), 8192);
        free(heap_buf);
    }

    snprintf(fname, sizeof(fname), ".mpi_pthread_r%d_w%d_%ld.tmp",
             wa->rank, wa->wid, (long)getpid());
    memset(payload, 'M', sizeof(payload));
    fd = open(fname, O_CREAT | O_RDWR | O_TRUNC, 0600);
    if (fd >= 0) {
        n = write(fd, payload, sizeof(payload));
        (void)n;
        lseek(fd, 0, SEEK_SET);
        n = read(fd, payload, sizeof(payload));
        (void)n;
        close(fd);
        unlink(fname);
    }

    pthread_barrier_wait(&g_worker_barrier);

#if defined(MPI_VERSION) && (MPI_VERSION >= 4)
    /* Exercise concurrent/nested Tau_disable_pthread_tracking() inside
     * PMPI_Session_init when the MPI implementation supports MPI-4 +
     * MPI_THREAD_MULTIPLE. */
    if (wa->can_mt_mpi) {
        MPI_Session sess = MPI_SESSION_NULL;
        int npsets = 0;
        int rc = MPI_Session_init(MPI_INFO_NULL, MPI_ERRORS_RETURN, &sess);
        if (rc == MPI_SUCCESS && sess != MPI_SESSION_NULL) {
            MPI_Session_get_num_psets(sess, MPI_INFO_NULL, &npsets);
            g_sink += (unsigned long)npsets;
            MPI_Session_finalize(&sess);
        }
    }
#endif

    return NULL;
}

int main(int argc, char **argv) {
    int provided = MPI_THREAD_SINGLE;
    int rank = 0;
    int size = 1;
    int local_val, global_sum, expected_sum;
    pthread_t workers[NUM_USER_WORKERS];
    struct worker_arg wargs[NUM_USER_WORKERS];
    int i;

    MPI_Init_thread(&argc, &argv, MPI_THREAD_MULTIPLE, &provided);
    MPI_Comm_rank(MPI_COMM_WORLD, &rank);
    MPI_Comm_size(MPI_COMM_WORLD, &size);

    /* Trigger MPI communication before spawning user threads so runtime
     * progress/PMIx/UCX daemon threads are fully spun up. */
    local_val = rank + 1;
    global_sum = 0;
    MPI_Allreduce(&local_val, &global_sum, 1, MPI_INT, MPI_SUM, MPI_COMM_WORLD);
    MPI_Barrier(MPI_COMM_WORLD);

    expected_sum = (size * (size + 1)) / 2;
    if (global_sum != expected_sum) {
        fprintf(stderr, "rank %d: initial Allreduce mismatch %d != %d\n",
                rank, global_sum, expected_sum);
        MPI_Abort(MPI_COMM_WORLD, 1);
    }

    pthread_barrier_init(&g_worker_barrier, NULL, NUM_USER_WORKERS);
    for (i = 0; i < NUM_USER_WORKERS; i++) {
        wargs[i].rank = rank;
        wargs[i].wid = i;
        wargs[i].can_mt_mpi = (provided == MPI_THREAD_MULTIPLE) ? 1 : 0;
        if (pthread_create(&workers[i], NULL, worker_fn, &wargs[i]) != 0) {
            perror("pthread_create");
            MPI_Abort(MPI_COMM_WORLD, 2);
        }
    }

    for (i = 0; i < NUM_USER_WORKERS; i++) {
        pthread_join(workers[i], NULL);
    }
    pthread_barrier_destroy(&g_worker_barrier);

    /* Second collective after user worker threads exit. */
    global_sum = 0;
    MPI_Allreduce(&local_val, &global_sum, 1, MPI_INT, MPI_SUM, MPI_COMM_WORLD);
    MPI_Barrier(MPI_COMM_WORLD);
    if (global_sum != expected_sum) {
        fprintf(stderr, "rank %d: final Allreduce mismatch %d != %d\n",
                rank, global_sum, expected_sum);
        MPI_Abort(MPI_COMM_WORLD, 3);
    }

    MPI_Finalize();

    if (rank == 0) {
        printf("MPI_PTHREAD_CHECK_OK ranks=%d workers=%d provided=%d\n",
               size, NUM_USER_WORKERS, provided);
        fflush(stdout);
    }
    return 0;
}
