/*
 * lifecycle_mem_check.cpp — Broad C++/glibc memory-wrapper & exit() lifecycle check.
 *
 * Exercises four regression classes under tau_exec -io -memory + TAU_TRACK_MEMORY_LEAKS=1
 * on -pthread builds:
 *   1. >32 atexit() + on_exit() registrations + function-local C++ static destructor
 *      (forces glibc __new_exitfn() calloc() under __exit_funcs_lock; must neither
 *      deadlock nor report false-positive MEMORY LEAK! for glibc's exit_function_list).
 *   2. C++11 thread_local objects with non-trivial constructors/destructors across 4
 *      pthreads (forces glibc __cxa_thread_atexit_impl() dtor_list calloc(); must not
 *      report false-positive MEMORY LEAK! while still accurately tracking the user's
 *      32768-byte new[]/delete[] inside each worker thread).
 *   3. Nested suppression stability across interleaved POSIX I/O and heap allocations.
 *   4. Un-flushed stdout write immediately followed by std::exit(0) on a -pthread build
 *      (verifies TauWrapSyscalls exit() flushes open stdio streams before _exit()).
 */

#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <pthread.h>
#include <unistd.h>

#if (defined(__GNUC__) || defined(__clang__)) && !defined(PDT_PARSER) && !defined(__EDG__)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

#if defined(PDT_PARSER) || defined(__EDG__) || (defined(__cplusplus) && (__cplusplus < 201103L))
#define TLS_STORAGE
#else
#define TLS_STORAGE thread_local
#endif

static volatile unsigned long g_lc_sink = 0;
static volatile int g_atexit_ran = 0;
void *volatile g_lc_escape = NULL;
static char g_stdout_buf[4096];

static void dummy_atexit_handler(void) {
    g_atexit_ran = g_atexit_ran + 1;
}

#if defined(__GLIBC__) && !defined(PDT_PARSER) && !defined(__EDG__)
static void dummy_on_exit_handler(int status, void *arg) {
    (void)status;
    (void)arg;
    g_atexit_ran = g_atexit_ran + 1;
}
#endif

struct StaticExitGuard {
    unsigned long tag;
    StaticExitGuard() : tag(0x5AUL) {
        g_lc_sink += tag;
    }
    ~StaticExitGuard() {
        g_atexit_ran = g_atexit_ran + 1;
    }
};

struct TlsBufferHolder {
    unsigned char *data;
    size_t size;

    TlsBufferHolder() : data(NULL), size(32768UL) {
        data = new unsigned char[size];
        g_lc_escape = static_cast<void *>(data);
        for (size_t i = 0; i < size; i += 64) {
            data[i] = static_cast<unsigned char>((i * 7UL + 5UL) & 0xFFUL);
        }
    }

    ~TlsBufferHolder() {
        if (data != NULL) {
            g_lc_sink += data[0];
            delete[] data;
            data = NULL;
        }
    }
};

static NOINLINE unsigned long tls_worker_body(int wid) {
    /* First access on each pthread constructs TlsBufferHolder (32768 B new[])
     * and registers its destructor via glibc __cxa_thread_atexit_impl(). */
    static TLS_STORAGE TlsBufferHolder tls_holder;
    unsigned long sum = 0;
    for (size_t i = 0; i < tls_holder.size; i += 64) {
        sum += tls_holder.data[i];
    }
    g_lc_sink += sum + static_cast<unsigned long>(wid);

    /* Interleave POSIX I/O to exercise -io + -memory suppression nesting. */
    char fname[128];
    snprintf(fname, sizeof(fname), ".lifecycle_mem_w%d_%ld.tmp",
             wid, static_cast<long>(getpid()));
    int fd = open(fname, O_CREAT | O_RDWR | O_TRUNC, 0600);
    if (fd >= 0) {
        unsigned char io_buf[256];
        memset(io_buf, wid + 1, sizeof(io_buf));
        ssize_t n = write(fd, io_buf, sizeof(io_buf));
        (void)n;
        close(fd);
        unlink(fname);
    }
    return sum;
}

static void *worker_thread_fn(void *arg) {
    int wid = *static_cast<int *>(arg);
    tls_worker_body(wid);
    return NULL;
}

static NOINLINE void register_many_exit_handlers(void) {
    /* Register >32 handlers so glibc __new_exitfn() must calloc() an extra
     * exit_function_list chunk while holding __exit_funcs_lock. */
    for (int i = 0; i < 48; i++) {
        atexit(dummy_atexit_handler);
    }
#if defined(__GLIBC__) && !defined(PDT_PARSER) && !defined(__EDG__)
    for (int i = 0; i < 8; i++) {
        on_exit(dummy_on_exit_handler, NULL);
    }
#endif
    static StaticExitGuard static_guard;
    g_lc_sink += static_guard.tag;
}

int main(void) {
    const int kWorkers = 4;
    pthread_t workers[4];
    int worker_ids[4];

    /* Use a caller-owned fully buffered stdout buffer so glibc does not
     * allocate an unfreed 4096-byte stdio buffer inside printf(), while still
     * guaranteeing stdout is buffered and requires fflush() inside exit(). */
    setvbuf(stdout, g_stdout_buf, _IOFBF, sizeof(g_stdout_buf));

    register_many_exit_handlers();

    for (int i = 0; i < kWorkers; i++) {
        worker_ids[i] = i;
        if (pthread_create(&workers[i], NULL, worker_thread_fn, &worker_ids[i]) != 0) {
            perror("pthread_create");
            return 1;
        }
    }
    for (int i = 0; i < kWorkers; i++) {
        pthread_join(workers[i], NULL);
    }

    /* Deliberately DO NOT call fflush(stdout) before exit(0): verifies
     * TauWrapSyscalls exit() flushes buffered stdio streams before _exit(). */
    printf("LIFECYCLE_MEM_CHECK_OK sink=%lu\n",
           static_cast<unsigned long>(g_lc_sink));
    exit(0);
}
