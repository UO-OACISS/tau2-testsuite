/*
 * io_mem_check_cpp.cpp — Deterministic C++ heap new[]/delete[] tracking test.
 *
 * Verifies TAU's -memory wrapper accurately intercepts C++ operator new[] and
 * operator delete[] (which delegate to malloc/free in libstdc++/libc++) with
 * exact allocation/free sizes and zero false-positive leak reports.
 */

#include <cstdio>
#include <cstddef>

#if defined(__GNUC__) && !defined(PDT_PARSER)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

static volatile unsigned long g_cpp_sink = 0;
void *volatile g_cpp_escape = NULL;

static NOINLINE int test_known_cpp_new_delete(void) {
    volatile size_t sz = 163840UL;
    unsigned char *buf = new unsigned char[sz];
    g_cpp_escape = static_cast<void *>(buf);
    unsigned long sum = 0;
    for (size_t i = 0; i < sz; i += 64) {
        buf[i] = static_cast<unsigned char>((i * 19UL + 3UL) & 0xFFUL);
        sum += buf[i];
    }
    g_cpp_sink += sum;
    delete[] buf;
    g_cpp_escape = NULL;
    return 0;
}

int main(void) {
    int rc = test_known_cpp_new_delete();
    if (rc != 0) {
        return rc;
    }
    std::printf("IO_MEM_CHECK_CPP_OK sink=%lu\n", (unsigned long)g_cpp_sink);
    std::fflush(stdout);
    return 0;
}
