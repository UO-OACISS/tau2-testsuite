/*
 * main_uninst.c — Intentionally UNINSTRUMENTED OpenMP driver for omp_cold_start.
 *
 * Compiled with the raw C compiler (not tau_cc.sh) so TAU has NOT been
 * initialized on thread 0 before the #pragma omp parallel region begins.
 * All OMP_NUM_THREADS threads synchronize at #pragma omp barrier and enter
 * TAU-instrumented omp_cold_worker() concurrently to exercise
 * OpenMPLayer::RegisterThread() slot-0 / reentry startup races.
 */

#include <omp.h>
#include <stdio.h>

extern unsigned long omp_cold_worker(int tid);
extern void omp_cold_finalize(int nthreads, unsigned long checksum);

int main(void) {
    int nthreads = 0;
    unsigned long checksum = 0;

    #pragma omp parallel reduction(+:checksum)
    {
        int tid = omp_get_thread_num();
        #pragma omp single
        {
            nthreads = omp_get_num_threads();
        }
        #pragma omp barrier
        /* First entry into TAU occurs concurrently here across all threads. */
        checksum += omp_cold_worker(tid);
    }

    omp_cold_finalize(nthreads, checksum);
    return 0;
}
