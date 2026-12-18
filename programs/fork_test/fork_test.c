/*
 * fork_test.c — Verifies TAU profiling + PAPI re-initialization across fork().
 * Serial-only (never run under MPI).
 */

#include <TAU.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

static volatile double g_sink = 0.0;

static void compute_work(const char *label, int iters) {
    int i;
    double acc = 0.0;
    TAU_START(label);
    for (i = 0; i < iters; i++) {
        acc += (double)i * 0.125;
    }
    g_sink += acc;
    TAU_STOP(label);
}

int main(int argc, char **argv) {
    pid_t pid;
    int status = 0;

    TAU_PROFILE_INIT(argc, argv);
    TAU_PROFILE_SET_NODE(0);

    compute_work("pre_fork_work", 100000);

    pid = fork();
    if (pid < 0) {
        perror("fork");
        return 1;
    }
    if (pid == 0) {
        TAU_REGISTER_FORK(1, TAU_EXCLUDE_PARENT_DATA);
        compute_work("child_work", 150000);
        _exit(0);
    }

    compute_work("parent_work", 150000);
    if (waitpid(pid, &status, 0) < 0 || !WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        fprintf(stderr, "child process failed (status=%d)\n", status);
        return 2;
    }

    printf("FORK_TEST_OK\n");
    fflush(stdout);
    return 0;
}
