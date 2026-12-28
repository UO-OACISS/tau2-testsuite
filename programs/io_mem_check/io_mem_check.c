/*
 * io_mem_check.c — Deterministic I/O and memory tracking correctness test.
 *
 * Performs exact, known POSIX I/O and heap memory operations inside distinct
 * non-inlined functions so TAU's -io and -memory wrappers record verifiable
 * per-file I/O byte counts/calls and per-function Heap Allocate / Heap Free /
 * MEMORY LEAK! user events.
 *
 * Also validates functional semantics of wrapped allocators in-process:
 *   - POSIX write/read byte integrity (4 writes: 4096, 8192, 4096, 8192 = 24576 B;
 *     2 reads: 6144, 18432 = 24576 B)
 *   - malloc(131072) + free
 *   - calloc(256, 512) zero-initialization + calloc overflow -> NULL/ENOMEM + free
 *   - malloc(65536) -> realloc(196608) data preservation + free
 *   - posix_memalign invalid alignment -> EINVAL; valid 4096-aligned 98304 B + free
 *   - Optional (--leak): intentional unfreed malloc(77777) for leak detection
 *
 * Kept strictly C89-compatible so PDT cparse instruments every function cleanly.
 */

#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200112L
#endif

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#ifdef USE_PTHREADS
#include <pthread.h>
#define NUM_THREADS 4
#endif

#if defined(__GNUC__) && !defined(PDT_PARSER)
#define NOINLINE __attribute__((noinline))
#else
#define NOINLINE
#endif

#define IO_WRITE_1 4096
#define IO_WRITE_2 8192
#define IO_WRITE_3 4096
#define IO_WRITE_4 8192
#define IO_TOTAL_BYTES (IO_WRITE_1 + IO_WRITE_2 + IO_WRITE_3 + IO_WRITE_4)
#define IO_READ_1 6144
#define IO_READ_2 18432

#define STDIO_WRITE_1 3072
#define STDIO_WRITE_2 9216
#define STDIO_TOTAL_BYTES (STDIO_WRITE_1 + STDIO_WRITE_2)
#define STDIO_READ_1  5120
#define STDIO_READ_2  7168

#define MALLOC_SZ   131072
#define CALLOC_CNT  256
#define CALLOC_ESZ  512
#define CALLOC_SZ   (CALLOC_CNT * CALLOC_ESZ)
#define REALLOC_SZ1 65536
#define REALLOC_SZ2 196608
#define ALIGN_BOUND 4096
#define ALIGN_SZ    98304
#define LEAK_SZ     77777

static volatile unsigned long g_sink = 0;
static void *volatile g_leaked_ptr = NULL;
static volatile unsigned long g_exit_handler_calls = 0;

static void noop_atexit_handler(void) {
    g_exit_handler_calls++;
}

#if defined(__GLIBC__) && !defined(PDT_PARSER)
extern int on_exit(void (*func)(int, void *), void *arg);
static void noop_on_exit_handler(int status, void *arg) {
    (void)status;
    (void)arg;
    g_exit_handler_calls++;
}
#endif

/* Register >32 exit handlers before the first user allocation so glibc's
 * __new_exitfn() must grow its 32-entry exit_function_list via calloc()
 * while holding __exit_funcs_lock.  Verifies both deadlock freedom and
 * zero false-positive leak reports on libc's internal exit chunks. */
static NOINLINE int test_exit_handler_registration(void) {
    int i;

    for (i = 0; i < 40; i++) {
        if (atexit(noop_atexit_handler) != 0) {
            fprintf(stderr, "atexit registration %d failed\n", i);
            return 55;
        }
#if defined(__GLIBC__) && !defined(PDT_PARSER)
        if (on_exit(noop_on_exit_handler, NULL) != 0) {
            fprintf(stderr, "on_exit registration %d failed\n", i);
            return 56;
        }
#endif
    }
    return 0;
}

/* Route allocator calls through external-linkage volatile function pointers so
 * aggressive optimizers (LLVM icx/amdclang, NVHPC nvc) cannot devirtualize
 * them or dead-allocation-eliminate calls like calloc(overflow) or malloc+free
 * pairs.  External linkage is required because nvc -O2 ignores volatile on
 * static function pointers that are not modified in the translation unit. */
typedef void *(*malloc_fn_t)(size_t);
typedef void *(*calloc_fn_t)(size_t, size_t);
typedef void *(*realloc_fn_t)(void *, size_t);
typedef int (*posix_memalign_fn_t)(void **, size_t, size_t);
typedef void (*free_fn_t)(void *);

malloc_fn_t volatile g_malloc_fn = malloc;
calloc_fn_t volatile g_calloc_fn = calloc;
realloc_fn_t volatile g_realloc_fn = realloc;
posix_memalign_fn_t volatile g_memalign_fn = posix_memalign;
free_fn_t volatile g_free_fn = free;

static unsigned char pattern_byte(size_t offset) {
    return (unsigned char)(((offset * 131u) + 17u) & 0xFFu);
}

static NOINLINE int test_known_posix_io(const char *path) {
    unsigned char wbuf[IO_TOTAL_BYTES];
    unsigned char rbuf[IO_TOTAL_BYTES];
    size_t write_sizes[4];
    size_t read_sizes[2];
    size_t offset;
    size_t i;
    int fd;
    ssize_t n;

    write_sizes[0] = IO_WRITE_1;
    write_sizes[1] = IO_WRITE_2;
    write_sizes[2] = IO_WRITE_3;
    write_sizes[3] = IO_WRITE_4;
    read_sizes[0] = IO_READ_1;
    read_sizes[1] = IO_READ_2;

    for (i = 0; i < IO_TOTAL_BYTES; i++) {
        wbuf[i] = pattern_byte(i);
        rbuf[i] = 0;
    }

    fd = open(path, O_CREAT | O_WRONLY | O_TRUNC, 0600);
    if (fd < 0) {
        perror("open for write");
        return 1;
    }
    offset = 0;
    for (i = 0; i < 4; i++) {
        n = write(fd, wbuf + offset, write_sizes[i]);
        if (n != (ssize_t)write_sizes[i]) {
            fprintf(stderr, "write %lu returned %ld (expected %lu)\n",
                    (unsigned long)i, (long)n, (unsigned long)write_sizes[i]);
            close(fd);
            unlink(path);
            return 2;
        }
        offset += write_sizes[i];
    }
    if (close(fd) != 0) {
        perror("close after write");
        unlink(path);
        return 3;
    }

    fd = open(path, O_RDONLY);
    if (fd < 0) {
        perror("open for read");
        unlink(path);
        return 4;
    }
    offset = 0;
    for (i = 0; i < 2; i++) {
        n = read(fd, rbuf + offset, read_sizes[i]);
        if (n != (ssize_t)read_sizes[i]) {
            fprintf(stderr, "read %lu returned %ld (expected %lu)\n",
                    (unsigned long)i, (long)n, (unsigned long)read_sizes[i]);
            close(fd);
            unlink(path);
            return 5;
        }
        offset += read_sizes[i];
    }
    if (close(fd) != 0) {
        perror("close after read");
        unlink(path);
        return 6;
    }
    unlink(path);

    for (i = 0; i < IO_TOTAL_BYTES; i++) {
        if (rbuf[i] != wbuf[i]) {
            fprintf(stderr, "I/O data mismatch at byte %lu\n", (unsigned long)i);
            return 7;
        }
    }
    g_sink += (unsigned long)rbuf[IO_TOTAL_BYTES - 1];
    return 0;
}

static NOINLINE int test_known_malloc_free(void) {
    volatile size_t sz = MALLOC_SZ;
    unsigned char *p;
    size_t i;
    unsigned long sum = 0;

    p = (unsigned char *)g_malloc_fn(sz);
    if (!p) {
        fprintf(stderr, "malloc(%lu) failed\n", (unsigned long)sz);
        return 10;
    }
    for (i = 0; i < sz; i += 64) {
        p[i] = (unsigned char)(i & 0xFFu);
    }
    for (i = 0; i < sz; i += 64) {
        sum += p[i];
    }
    g_sink += sum;
    g_free_fn(p);
    return 0;
}

static NOINLINE int test_known_calloc_free(void) {
    volatile size_t ovf_cnt = ((size_t)-1 / 2u) + 2u;
    volatile size_t ovf_sz = 4u;
    volatile size_t cnt = CALLOC_CNT;
    volatile size_t esz = CALLOC_ESZ;
    void *ovf_p;
    unsigned char *p;
    size_t i;
    size_t total;
    unsigned long sum = 0;

    errno = 0;
    ovf_p = g_calloc_fn(ovf_cnt, ovf_sz);
    if (ovf_p != NULL) {
        fprintf(stderr, "calloc overflow unexpectedly succeeded\n");
        g_free_fn(ovf_p);
        return 20;
    }
    if (errno != ENOMEM) {
        fprintf(stderr, "calloc overflow set errno=%d (expected ENOMEM=%d)\n",
                errno, ENOMEM);
        return 21;
    }

    p = (unsigned char *)g_calloc_fn(cnt, esz);
    if (!p) {
        fprintf(stderr, "calloc(%lu, %lu) failed\n",
                (unsigned long)cnt, (unsigned long)esz);
        return 22;
    }
    total = cnt * esz;
    for (i = 0; i < total; i++) {
        if (p[i] != 0) {
            fprintf(stderr, "calloc byte %lu not zero (got %u)\n",
                    (unsigned long)i, (unsigned int)p[i]);
            g_free_fn(p);
            return 23;
        }
    }
    p[0] = 0x5Au;
    p[total - 1] = 0xA5u;
    sum = (unsigned long)p[0] + (unsigned long)p[total - 1];
    g_sink += sum;
    g_free_fn(p);
    return 0;
}

static NOINLINE int test_known_realloc_free(void) {
    volatile size_t sz1 = REALLOC_SZ1;
    volatile size_t sz2 = REALLOC_SZ2;
    unsigned char *p;
    unsigned char *p2;
    size_t i;
    unsigned long sum = 0;

    p = (unsigned char *)g_malloc_fn(sz1);
    if (!p) {
        fprintf(stderr, "realloc test initial malloc failed\n");
        return 30;
    }
    for (i = 0; i < sz1; i++) {
        p[i] = (unsigned char)(((i * 37u) + 11u) & 0xFFu);
    }

    p2 = (unsigned char *)g_realloc_fn(p, sz2);
    if (!p2) {
        fprintf(stderr, "realloc(%lu -> %lu) failed\n",
                (unsigned long)sz1, (unsigned long)sz2);
        g_free_fn(p);
        return 31;
    }
    for (i = 0; i < sz1; i++) {
        if (p2[i] != (unsigned char)(((i * 37u) + 11u) & 0xFFu)) {
            fprintf(stderr, "realloc corrupted byte %lu\n", (unsigned long)i);
            g_free_fn(p2);
            return 32;
        }
    }
    p2[sz2 - 1] = 0x3Cu;
    sum = (unsigned long)p2[0] + (unsigned long)p2[sz2 - 1];
    g_sink += sum;
    g_free_fn(p2);
    return 0;
}

static NOINLINE int test_known_memalign_free(void) {
    volatile size_t bad_align = 3u;
    volatile size_t good_align = ALIGN_BOUND;
    volatile size_t sz = ALIGN_SZ;
    void *p = (void *)0x1;
    int rc;
    unsigned char *bytes;
    size_t i;
    unsigned long sum = 0;

    rc = g_memalign_fn(&p, bad_align, 4096u);
    if (rc != EINVAL) {
        fprintf(stderr, "posix_memalign(bad_align=3) returned %d (expected EINVAL=%d)\n",
                rc, EINVAL);
        return 40;
    }

    p = NULL;
    rc = g_memalign_fn(&p, good_align, sz);
    if (rc != 0 || p == NULL) {
        fprintf(stderr, "posix_memalign(%lu, %lu) failed (rc=%d)\n",
                (unsigned long)good_align, (unsigned long)sz, rc);
        return 41;
    }
    if ((((size_t)p) & (good_align - 1u)) != 0u) {
        fprintf(stderr, "posix_memalign pointer %p not %lu-byte aligned\n",
                p, (unsigned long)good_align);
        g_free_fn(p);
        return 42;
    }
    bytes = (unsigned char *)p;
    for (i = 0; i < sz; i += 64) {
        bytes[i] = (unsigned char)((i >> 6) & 0xFFu);
        sum += bytes[i];
    }
    g_sink += sum;
    g_free_fn(p);
    return 0;
}

static NOINLINE int test_known_intentional_leak(void) {
    volatile size_t sz = LEAK_SZ;
    unsigned char *p;

    p = (unsigned char *)g_malloc_fn(sz);
    if (!p) {
        fprintf(stderr, "intentional leak malloc(%lu) failed\n", (unsigned long)sz);
        return 50;
    }
    p[0] = 0xDEu;
    p[sz - 1] = 0xADu;
    g_sink += (unsigned long)p[0] + (unsigned long)p[sz - 1];
    g_leaked_ptr = (void *)p;
    return 0;
}

static NOINLINE int test_known_stdio_io(const char *path) {
    unsigned char wbuf[STDIO_TOTAL_BYTES];
    unsigned char rbuf[STDIO_TOTAL_BYTES];
    FILE *fp;
    size_t i;
    size_t n1, n2;

    for (i = 0; i < STDIO_TOTAL_BYTES; i++) {
        wbuf[i] = pattern_byte(i + 53u);
        rbuf[i] = 0;
    }

    fp = fopen(path, "wb");
    if (!fp) {
        perror("fopen for write");
        return 70;
    }
    n1 = fwrite(wbuf, 1, STDIO_WRITE_1, fp);
    n2 = fwrite(wbuf + STDIO_WRITE_1, 1, STDIO_WRITE_2, fp);
    if (n1 != STDIO_WRITE_1 || n2 != STDIO_WRITE_2) {
        fprintf(stderr, "fwrite returned (%lu, %lu)\n",
                (unsigned long)n1, (unsigned long)n2);
        fclose(fp);
        unlink(path);
        return 71;
    }
    if (fclose(fp) != 0) {
        perror("fclose after write");
        unlink(path);
        return 72;
    }

    fp = fopen(path, "rb");
    if (!fp) {
        perror("fopen for read");
        unlink(path);
        return 73;
    }
    n1 = fread(rbuf, 1, STDIO_READ_1, fp);
    n2 = fread(rbuf + STDIO_READ_1, 1, STDIO_READ_2, fp);
    if (n1 != STDIO_READ_1 || n2 != STDIO_READ_2) {
        fprintf(stderr, "fread returned (%lu, %lu)\n",
                (unsigned long)n1, (unsigned long)n2);
        fclose(fp);
        unlink(path);
        return 74;
    }
    if (fclose(fp) != 0) {
        perror("fclose after read");
        unlink(path);
        return 75;
    }
    unlink(path);

    for (i = 0; i < STDIO_TOTAL_BYTES; i++) {
        if (rbuf[i] != wbuf[i]) {
            fprintf(stderr, "stdio data mismatch at byte %lu\n", (unsigned long)i);
            return 76;
        }
    }
    g_sink += (unsigned long)rbuf[STDIO_TOTAL_BYTES - 1];
    return 0;
}

static int run_worker_checks(const char *io_path, const char *stdio_path) {
    int rc;

    rc = test_known_posix_io(io_path);
    if (rc != 0) return rc;
    rc = test_known_stdio_io(stdio_path);
    if (rc != 0) return rc;
    rc = test_known_malloc_free();
    if (rc != 0) return rc;
    rc = test_known_calloc_free();
    if (rc != 0) return rc;
    rc = test_known_realloc_free();
    if (rc != 0) return rc;
    rc = test_known_memalign_free();
    if (rc != 0) return rc;
    return 0;
}

#ifdef USE_PTHREADS
typedef struct {
    int tid;
    pthread_barrier_t *barrier;
    int rc;
} worker_arg_t;

static void *worker_entry(void *arg) {
    worker_arg_t *wa = (worker_arg_t *)arg;
    char path[64];
    char spath[64];

    snprintf(path, sizeof(path), ".io_mem_check_t%d.bin", wa->tid);
    snprintf(spath, sizeof(spath), ".io_mem_check_stdio_t%d.bin", wa->tid);
    /* Synchronize all threads so they race into first I/O & memory init. */
    pthread_barrier_wait(wa->barrier);
    wa->rc = run_worker_checks(path, spath);
    return NULL;
}
#endif

int main(int argc, char **argv) {
    int do_leak = 0;
    int i;
    int rc = 0;
#ifdef USE_PTHREADS
    pthread_t threads[NUM_THREADS];
    worker_arg_t args[NUM_THREADS];
    pthread_barrier_t barrier;
#endif

    for (i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--leak") == 0) {
            do_leak = 1;
        }
    }

    rc = test_exit_handler_registration();
    if (rc != 0) {
        return rc;
    }

#ifdef USE_PTHREADS
    if (pthread_barrier_init(&barrier, NULL, NUM_THREADS) != 0) {
        perror("pthread_barrier_init");
        return 60;
    }
    for (i = 0; i < NUM_THREADS; i++) {
        args[i].tid = i;
        args[i].barrier = &barrier;
        args[i].rc = -1;
        if (pthread_create(&threads[i], NULL, worker_entry, &args[i]) != 0) {
            perror("pthread_create");
            return 61;
        }
    }
    for (i = 0; i < NUM_THREADS; i++) {
        pthread_join(threads[i], NULL);
        if (args[i].rc != 0 && rc == 0) {
            rc = args[i].rc;
        }
    }
    pthread_barrier_destroy(&barrier);
#else
    rc = run_worker_checks(".io_mem_check_serial.bin", ".io_mem_check_stdio_serial.bin");
#endif

    if (rc != 0) {
        return rc;
    }

    if (do_leak) {
        rc = test_known_intentional_leak();
        if (rc != 0) {
            return rc;
        }
    }

    printf("IO_MEM_CHECK_OK\n");
    fflush(stdout);
    return 0;
}
