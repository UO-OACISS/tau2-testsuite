/*
 * shlib_dlopen.c — dlopen()-loaded shared library for shlib_bfd_check.
 *
 * Strictly C89-compatible so PDT cparse instruments every function cleanly.
 */

#if (defined(__GNUC__) || defined(__clang__)) && !defined(PDT_PARSER)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

static volatile unsigned long g_dlopen_sink = 0;

NOINLINE unsigned long shlib_dlopen_work(unsigned long seed) {
    unsigned long i;
    unsigned long acc = seed + 71UL;
    for (i = 0; i < 50000UL; i++) {
        acc = (acc * 11UL) ^ (i + 37UL);
    }
    g_dlopen_sink += acc;
    return acc;
}
