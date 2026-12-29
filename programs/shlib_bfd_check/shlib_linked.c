/*
 * shlib_linked.c — Dynamically linked shared library for shlib_bfd_check.
 *
 * Strictly C89-compatible so PDT cparse instruments every function cleanly.
 */

#if (defined(__GNUC__) || defined(__clang__)) && !defined(PDT_PARSER)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

static volatile unsigned long g_shlib_sink = 0;

NOINLINE unsigned long shlib_alpha_work(unsigned long seed) {
    unsigned long i;
    unsigned long acc = seed + 19UL;
    for (i = 0; i < 60000UL; i++) {
        acc = (acc * 5UL) ^ (i + 11UL);
    }
    g_shlib_sink += acc;
    return acc;
}

NOINLINE unsigned long shlib_beta_work(unsigned long seed) {
    unsigned long i;
    unsigned long acc = seed + 43UL;
    for (i = 0; i < 50000UL; i++) {
        acc = (acc * 7UL) ^ (i + 23UL);
    }
    g_shlib_sink += acc;
    return acc;
}
