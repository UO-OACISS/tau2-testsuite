/*
 * throttle_check.c — Deterministic TAU runtime throttling correctness test.
 *
 * Designed to run under throttleEnv (TAU_THROTTLE=1, TAU_THROTTLE_NUMCALLS=100,
 * TAU_THROTTLE_PERCALL=1000):
 *   - throttle_hot_tiny()         : trivial leaf called 250,000 times (<1 us/call)
 *                                   -> MUST trigger [THROTTLED] with Calls < 250000.
 *   - throttle_unthrottled_work() : heavier function called 5 times (<100 calls)
 *                                   -> MUST NOT be throttled and MUST have Calls == 5.
 *
 * Strictly C89-compatible so PDT cparse instruments every function cleanly.
 */

#include <stdio.h>

#if defined(__GNUC__) && !defined(PDT_PARSER)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

static volatile unsigned long g_sink = 0;

static NOINLINE unsigned long throttle_hot_tiny(unsigned long x) {
    return (x ^ 0x5A5AUL) + 1UL;
}

static NOINLINE unsigned long throttle_unthrottled_work(unsigned long seed) {
    volatile unsigned long n = 2000000UL;
    unsigned long i;
    unsigned long acc = seed + 1UL;

    for (i = 0; i < n; i++) {
        acc = (acc + 3UL) ^ (i & 15UL);
    }
    g_sink += acc;
    return acc;
}

int main(void) {
    unsigned long i;
    unsigned long sum = 0;

    for (i = 0; i < 250000UL; i++) {
        sum += throttle_hot_tiny(i);
    }
    for (i = 0; i < 5UL; i++) {
        sum += throttle_unthrottled_work(i);
    }
    g_sink += sum;

    printf("THROTTLE_CHECK_OK sum=%lu\n", (unsigned long)g_sink);
    fflush(stdout);
    return 0;
}
