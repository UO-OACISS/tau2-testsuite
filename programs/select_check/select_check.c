/*
 * select_check.c — Deterministic selective instrumentation correctness test.
 *
 * Calls distinct NOINLINE functions with exact known call counts:
 *   - sel_included_func()     : 7 calls (MUST be present, Calls == 7)
 *   - sel_excluded_func()     : 5 calls (in both INCLUDE and EXCLUDE -> MUST be absent)
 *   - sel_wildcard_hidden_1() : 3 calls (matches sel_wildcard_# -> MUST be absent)
 *   - sel_wildcard_hidden_2() : 3 calls (matches sel_wildcard_# -> MUST be absent)
 *   - sel_unlisted_func()     : 4 calls (omitted from INCLUDE -> absent under INCLUDE)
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

static NOINLINE unsigned long sel_included_func(unsigned long x) {
    unsigned long i;
    unsigned long acc = x + 1UL;
    for (i = 0; i < 10000UL; i++) {
        acc = (acc * 3UL) ^ (i + 7UL);
    }
    g_sink += acc;
    return acc;
}

static NOINLINE unsigned long sel_excluded_func(unsigned long x) {
    unsigned long i;
    unsigned long acc = x + 2UL;
    for (i = 0; i < 10000UL; i++) {
        acc = (acc * 5UL) ^ (i + 11UL);
    }
    g_sink += acc;
    return acc;
}

static NOINLINE unsigned long sel_wildcard_hidden_1(unsigned long x) {
    unsigned long i;
    unsigned long acc = x + 3UL;
    for (i = 0; i < 10000UL; i++) {
        acc = (acc * 7UL) ^ (i + 13UL);
    }
    g_sink += acc;
    return acc;
}

static NOINLINE unsigned long sel_wildcard_hidden_2(unsigned long x) {
    unsigned long i;
    unsigned long acc = x + 4UL;
    for (i = 0; i < 10000UL; i++) {
        acc = (acc * 11UL) ^ (i + 17UL);
    }
    g_sink += acc;
    return acc;
}

static NOINLINE unsigned long sel_unlisted_func(unsigned long x) {
    unsigned long i;
    unsigned long acc = x + 5UL;
    for (i = 0; i < 10000UL; i++) {
        acc = (acc * 13UL) ^ (i + 19UL);
    }
    g_sink += acc;
    return acc;
}

int main(void) {
    int i;
    unsigned long total = 0;

    for (i = 0; i < 7; i++) {
        total += sel_included_func((unsigned long)i);
    }
    for (i = 0; i < 5; i++) {
        total += sel_excluded_func((unsigned long)i);
    }
    for (i = 0; i < 3; i++) {
        total += sel_wildcard_hidden_1((unsigned long)i);
        total += sel_wildcard_hidden_2((unsigned long)i);
    }
    for (i = 0; i < 4; i++) {
        total += sel_unlisted_func((unsigned long)i);
    }

    printf("SELECT_CHECK_OK total=%lu\n", total);
    fflush(stdout);
    return 0;
}
