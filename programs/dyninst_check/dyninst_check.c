/*
 * dyninst_check.c — Deterministic binary-rewriting (tau_run / TauHooks.cpp) test.
 *
 * Compiled WITHOUT TAU source or compiler instrumentation, then binary-rewritten
 * by tau_run -o dyninst_check.inst ./dyninst_check.
 *
 * Known exact function call counts verified in profile.0.0.0:
 *   - dyninst_leaf_work()   : 14 calls (7 per dyninst_outer_work * 2)
 *   - dyninst_outer_work()  :  2 calls
 *   - dyninst_helper_work() :  3 calls
 *   - main()                :  1 call
 */

#include <stdio.h>

#if defined(__GNUC__) || defined(__clang__)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

static volatile unsigned long g_dyn_sink = 0;

NOINLINE unsigned long dyninst_leaf_work(unsigned long seed) {
    unsigned long i;
    unsigned long acc = seed + 17UL;
    for (i = 0; i < 60000UL; i++) {
        acc = (acc * 5UL) ^ (i + 13UL);
    }
    g_dyn_sink += acc;
    return acc;
}

NOINLINE unsigned long dyninst_outer_work(int count, unsigned long base) {
    int i;
    unsigned long total = 0;
    for (i = 0; i < count; i++) {
        total += dyninst_leaf_work(base + (unsigned long)i);
    }
    return total;
}

NOINLINE unsigned long dyninst_helper_work(unsigned long seed) {
    unsigned long i;
    unsigned long acc = seed + 31UL;
    for (i = 0; i < 40000UL; i++) {
        acc = (acc * 7UL) ^ (i + 29UL);
    }
    g_dyn_sink += acc;
    return acc;
}

int main(void) {
    int i;
    unsigned long sum = 0;

    sum += dyninst_outer_work(7, 10UL);
    sum += dyninst_outer_work(7, 100UL);
    for (i = 0; i < 3; i++) {
        sum += dyninst_helper_work((unsigned long)i);
    }

    printf("DYNINST_CHECK_OK sum=%lu\n", sum);
    fflush(stdout);
    return 0;
}
