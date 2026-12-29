/*
 * main.c — Driver for shlib_bfd_check.
 *
 * Calls functions in both a DT_NEEDED shared library (libshlib_linked.so) and
 * a runtime dlopen()-loaded shared library (libshlib_dlopen.so) with exact
 * known call counts:
 *   - shlib_alpha_work()  : 5 calls
 *   - shlib_beta_work()   : 7 calls
 *   - shlib_dlopen_work() : 3 calls
 *
 * Under CompInstTauBuild, exercises TauBfd ELF VMA / textOffset resolution
 * across dynamically mapped shared libraries and runtime dlopen() refreshes.
 *
 * Strictly C89-compatible so PDT cparse instruments every function cleanly.
 */

#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>

extern unsigned long shlib_alpha_work(unsigned long seed);
extern unsigned long shlib_beta_work(unsigned long seed);

typedef unsigned long (*dlopen_work_fn)(unsigned long);

int main(void) {
    int i;
    unsigned long total = 0;
    void *handle;
    dlopen_work_fn fn;

    for (i = 0; i < 5; i++) {
        total += shlib_alpha_work((unsigned long)i);
    }
    for (i = 0; i < 7; i++) {
        total += shlib_beta_work((unsigned long)i);
    }

    handle = dlopen("./libshlib_dlopen.so", RTLD_NOW);
    if (handle == NULL) {
        fprintf(stderr, "dlopen failed: %s\n", dlerror());
        return 1;
    }
    fn = (dlopen_work_fn)dlsym(handle, "shlib_dlopen_work");
    if (fn == NULL) {
        fprintf(stderr, "dlsym failed: %s\n", dlerror());
        dlclose(handle);
        return 2;
    }
    for (i = 0; i < 3; i++) {
        total += fn((unsigned long)i);
    }
    dlclose(handle);

    printf("SHLIB_BFD_CHECK_OK total=%lu\n", total);
    fflush(stdout);
    return 0;
}
