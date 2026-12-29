/*
 * llvm_min_inst_check.c — Deterministic verification of explicit
 * TAU_COMPILER_MIN_INSTRUCTION_COUNT overrides for TAU's LLVM pass plugin
 * (TAU_Profiling.so):
 *   - llvm_tiny_leaf()    : ~5 IR instructions, no loop (7 calls)
 *   - llvm_compact_loop() : ~25 IR instructions, contains a loop (5 calls)
 *   - llvm_large_func()   : >120 IR instructions (3 calls)
 *
 * Compiled with TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 -> all 3 instrumented.
 * Compiled with TAU_COMPILER_MIN_INSTRUCTION_COUNT=100 -> only llvm_large_func
 * instrumented (verifying explicit override supersedes the default loop bypass).
 */

#include <stdio.h>

#if defined(__GNUC__) && !defined(PDT_PARSER)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

static volatile unsigned long g_sink = 0;

static NOINLINE unsigned long llvm_tiny_leaf(unsigned long x) {
    unsigned long v = x + 1UL;
    g_sink += v;
    return v;
}

static NOINLINE unsigned long llvm_compact_loop(unsigned long n) {
    unsigned long i;
    unsigned long acc = 1UL;
    for (i = 0; i < n; i++) {
        acc = (acc * 3UL) ^ (i + 7UL);
    }
    g_sink += acc;
    return acc;
}

/* Volatile chain guarantees >120 LLVM IR instructions even before/after -O2. */
static NOINLINE unsigned long llvm_large_func(unsigned long x) {
    volatile unsigned long a = x + 1UL;
    volatile unsigned long b = x + 2UL;
    unsigned long r = 0UL;

    r += (a * 3UL) ^ (b + 1UL);  a = r + 1UL;
    r += (a * 5UL) ^ (b + 2UL);  b = r + 2UL;
    r += (a * 7UL) ^ (b + 3UL);  a = r + 3UL;
    r += (a * 11UL) ^ (b + 4UL); b = r + 4UL;
    r += (a * 13UL) ^ (b + 5UL); a = r + 5UL;
    r += (a * 17UL) ^ (b + 6UL); b = r + 6UL;
    r += (a * 19UL) ^ (b + 7UL); a = r + 7UL;
    r += (a * 23UL) ^ (b + 8UL); b = r + 8UL;
    r += (a * 29UL) ^ (b + 9UL); a = r + 9UL;
    r += (a * 31UL) ^ (b + 10UL); b = r + 10UL;
    r += (a * 37UL) ^ (b + 11UL); a = r + 11UL;
    r += (a * 41UL) ^ (b + 12UL); b = r + 12UL;
    r += (a * 43UL) ^ (b + 13UL); a = r + 13UL;
    r += (a * 47UL) ^ (b + 14UL); b = r + 14UL;
    r += (a * 53UL) ^ (b + 15UL); a = r + 15UL;
    r += (a * 59UL) ^ (b + 16UL); b = r + 16UL;
    r += (a * 61UL) ^ (b + 17UL); a = r + 17UL;
    r += (a * 67UL) ^ (b + 18UL); b = r + 18UL;
    r += (a * 71UL) ^ (b + 19UL); a = r + 19UL;
    r += (a * 73UL) ^ (b + 20UL); b = r + 20UL;

    g_sink += r;
    return r;
}

int main(void) {
    unsigned long i;
    unsigned long total = 0UL;

    for (i = 0; i < 7UL; i++) {
        total += llvm_tiny_leaf(i);
    }
    for (i = 0; i < 5UL; i++) {
        total += llvm_compact_loop(1000UL + i);
    }
    for (i = 0; i < 3UL; i++) {
        total += llvm_large_func(i + 1UL);
    }

    printf("LLVM_MIN_INST_CHECK_OK total=%lu sink=%lu\n",
           total, (unsigned long)g_sink);
    fflush(stdout);
    return 0;
}
