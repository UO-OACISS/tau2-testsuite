/*
 * mpi_modern.c — Exercises MPI-3 (and MPI-4 when available) features in TAU.
 * Written in C89-compatible style so PDT cparse (edg44) parses it cleanly.
 */

#include <mpi.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    int rank = 0, size = 1;
    MPI_Comm dup_comm = MPI_COMM_NULL;
    MPI_Comm shm_comm = MPI_COMM_NULL;
    int bcast_val, local_val, global_sum, expected_sum;
    MPI_Request reqs[3];
    int *win_buf = NULL;
    MPI_Win win = MPI_WIN_NULL;
    int next, prev, put_val, got_val;

    MPI_Init(&argc, &argv);
    MPI_Comm_rank(MPI_COMM_WORLD, &rank);
    MPI_Comm_size(MPI_COMM_WORLD, &size);

    /* 1. Communicator dup + shared-memory split */
    MPI_Comm_dup(MPI_COMM_WORLD, &dup_comm);
    MPI_Comm_split_type(MPI_COMM_WORLD, MPI_COMM_TYPE_SHARED, rank,
                        MPI_INFO_NULL, &shm_comm);

    /* 2. MPI-3 non-blocking collectives */
    bcast_val = (rank == 0) ? 7 : 0;
    local_val = rank + 1;
    global_sum = 0;
    MPI_Ibcast(&bcast_val, 1, MPI_INT, 0, dup_comm, &reqs[0]);
    MPI_Iallreduce(&local_val, &global_sum, 1, MPI_INT, MPI_SUM, dup_comm, &reqs[1]);
    MPI_Ibarrier(shm_comm, &reqs[2]);
    MPI_Waitall(3, reqs, MPI_STATUSES_IGNORE);

    expected_sum = (size * (size + 1)) / 2;
    if (bcast_val != 7 || global_sum != expected_sum) {
        fprintf(stderr, "rank %d: NBC mismatch bcast=%d sum=%d (expected %d)\n",
                rank, bcast_val, global_sum, expected_sum);
        MPI_Abort(MPI_COMM_WORLD, 1);
    }

    /* 3. MPI-3 one-sided RMA (Win_allocate + Put + Get) */
    MPI_Win_allocate((MPI_Aint)(2 * sizeof(int)), (int)sizeof(int),
                     MPI_INFO_NULL, MPI_COMM_WORLD, &win_buf, &win);
    win_buf[0] = rank * 10;
    win_buf[1] = 0;

    next = (rank + 1) % size;
    prev = (rank + size - 1) % size;
    put_val = rank + 100;
    got_val = -1;

    MPI_Win_fence(0, win);
    MPI_Put(&put_val, 1, MPI_INT, next, 1, 1, MPI_INT, win);
    MPI_Get(&got_val, 1, MPI_INT, prev, 0, 1, MPI_INT, win);
    MPI_Win_fence(0, win);

    if (win_buf[1] != prev + 100 || got_val != prev * 10) {
        fprintf(stderr, "rank %d: RMA mismatch win_buf[1]=%d got=%d\n",
                rank, win_buf[1], got_val);
        MPI_Abort(MPI_COMM_WORLD, 2);
    }
    MPI_Win_free(&win);

    /* 4. MPI-4 large-count routines when compiled against MPI-4+ */
#if defined(MPI_VERSION) && (MPI_VERSION >= 4)
    {
        long long lval = (long long)(rank + 1);
        long long lsum = 0;
        MPI_Count cnt = 1;
        MPI_Allreduce_c(&lval, &lsum, cnt, MPI_LONG_LONG, MPI_SUM, dup_comm);
        MPI_Bcast_c(&lsum, cnt, MPI_LONG_LONG, 0, dup_comm);
        if (lsum != (long long)expected_sum) {
            fprintf(stderr, "rank %d: MPI-4 Allreduce_c mismatch %lld\n", rank, lsum);
            MPI_Abort(MPI_COMM_WORLD, 3);
        }
    }
#endif

    MPI_Comm_free(&shm_comm);
    MPI_Comm_free(&dup_comm);
    MPI_Barrier(MPI_COMM_WORLD);
    MPI_Finalize();

    if (rank == 0) {
        printf("MPI_MODERN_OK\n");
        fflush(stdout);
    }
    return 0;
}
