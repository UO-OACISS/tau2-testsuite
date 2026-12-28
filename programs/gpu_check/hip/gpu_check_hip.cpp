/*
 * gpu_check_hip.cpp — Deterministic ROCm / HIP / ROCTX accuracy test.
 *
 * Performs exact, known GPU operations across 2 HIP streams and validates
 * numerical results on the host:
 *   - Memcpy: 2x H2D (1 MiB + 3 MiB = 4 MiB), 1x D2D (2 MiB), 1x D2H (4 MiB)
 *   - Kernels: 5x gpu_kernel_short (32 iters/elem), 3x gpu_kernel_long (512 iters/elem)
 *   - ROCTX ranges: 2x roctxRangePush("GPU_CHECK_PHASE") / roctxRangePop()
 */

#include <hip/hip_runtime.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#ifdef ROCPROF_SDK
#include <rocprofiler-sdk-roctx/roctx.h>
#define GPU_CHECK_HAS_ROCTX 1
#elif defined(ROCPROF_LEGACY)
#include <roctracer/roctx.h>
#define GPU_CHECK_HAS_ROCTX 1
#endif

#define HIP_CHECK(call)                                                        \
    do {                                                                       \
        hipError_t err__ = (call);                                             \
        if (err__ != hipSuccess) {                                             \
            fprintf(stderr, "HIP error %s:%d: %s\n", __FILE__, __LINE__,       \
                    hipGetErrorString(err__));                                 \
            return 1;                                                          \
        }                                                                      \
    } while (0)

static const size_t kOneMiB    = 1048576UL;
static const size_t kTwoMiB    = 2097152UL;
static const size_t kThreeMiB  = 3145728UL;
static const size_t kFourMiB   = 4194304UL;
static const size_t kNumFloats = kFourMiB / sizeof(float);  /* 1,048,576 */

__global__ void gpu_kernel_short(const float *in, float *out, size_t n, int iters) {
    size_t idx = (size_t)hipBlockIdx_x * hipBlockDim_x + hipThreadIdx_x;
    if (idx < n) {
        float v = in[idx];
        for (int i = 0; i < iters; i++) {
            v = v * 1.0001f + 0.0002f;
        }
        out[idx] = v;
    }
}

__global__ void gpu_kernel_long(const float *in, float *out, size_t n, int iters) {
    size_t idx = (size_t)hipBlockIdx_x * hipBlockDim_x + hipThreadIdx_x;
    if (idx < n) {
        float v = in[idx];
        for (int i = 0; i < iters; i++) {
            v = v * 1.00001f + 0.00003f;
        }
        out[idx] = v;
    }
}

int main(void) {
    int dev_count = 0;
    HIP_CHECK(hipGetDeviceCount(&dev_count));
    if (dev_count <= 0) {
        fprintf(stderr, "No HIP devices available\n");
        return 2;
    }
    HIP_CHECK(hipSetDevice(0));

    float *h_in = (float *)malloc(kFourMiB);
    float *h_out = (float *)malloc(kFourMiB);
    if (!h_in || !h_out) {
        fprintf(stderr, "Host allocation failed\n");
        return 3;
    }
    for (size_t i = 0; i < kNumFloats; i++) {
        h_in[i] = (float)(i & 255UL) * 0.01f + 1.0f;
        h_out[i] = 0.0f;
    }

    float *d_in = NULL;
    float *d_tmp = NULL;
    float *d_out = NULL;
    HIP_CHECK(hipMalloc(&d_in, kFourMiB));
    HIP_CHECK(hipMalloc(&d_tmp, kFourMiB));
    HIP_CHECK(hipMalloc(&d_out, kFourMiB));

    hipStream_t streams[2];
    HIP_CHECK(hipStreamCreate(&streams[0]));
    HIP_CHECK(hipStreamCreate(&streams[1]));

    /* Exact Memcpy H2D: 1 MiB + 3 MiB = 4 MiB (2 transfers) */
    HIP_CHECK(hipMemcpyAsync(d_in, h_in, kOneMiB, hipMemcpyHostToDevice, streams[0]));
    HIP_CHECK(hipMemcpyAsync(d_in + (kOneMiB / sizeof(float)),
                             h_in + (kOneMiB / sizeof(float)),
                             kThreeMiB, hipMemcpyHostToDevice, streams[1]));
    HIP_CHECK(hipStreamSynchronize(streams[0]));
    HIP_CHECK(hipStreamSynchronize(streams[1]));

    /* Exact Memcpy D2D: 2 MiB (1 transfer) */
    HIP_CHECK(hipMemcpyAsync(d_tmp, d_in, kTwoMiB, hipMemcpyDeviceToDevice, streams[0]));
    HIP_CHECK(hipStreamSynchronize(streams[0]));

    const unsigned int threads = 256;
    const unsigned int blocks = (unsigned int)((kNumFloats + threads - 1) / threads);

    /* Phase 1: 5 launches of gpu_kernel_short across 2 streams */
#ifdef GPU_CHECK_HAS_ROCTX
    roctxRangePush("GPU_CHECK_PHASE");
#endif
    for (int i = 0; i < 5; i++) {
        hipLaunchKernelGGL(gpu_kernel_short, dim3(blocks), dim3(threads), 0, streams[i & 1],
                           d_in, d_tmp, kNumFloats, 32);
    }
    HIP_CHECK(hipStreamSynchronize(streams[0]));
    HIP_CHECK(hipStreamSynchronize(streams[1]));
#ifdef GPU_CHECK_HAS_ROCTX
    roctxRangePop();
#endif

    /* Phase 2: 3 launches of gpu_kernel_long (~16x work) across 2 streams */
#ifdef GPU_CHECK_HAS_ROCTX
    roctxRangePush("GPU_CHECK_PHASE");
#endif
    for (int i = 0; i < 3; i++) {
        hipLaunchKernelGGL(gpu_kernel_long, dim3(blocks), dim3(threads), 0, streams[i & 1],
                           d_in, d_out, kNumFloats, 512);
    }
    HIP_CHECK(hipStreamSynchronize(streams[0]));
    HIP_CHECK(hipStreamSynchronize(streams[1]));
#ifdef GPU_CHECK_HAS_ROCTX
    roctxRangePop();
#endif

    /* Exact Memcpy D2H: 4 MiB (1 transfer) */
    HIP_CHECK(hipMemcpyAsync(h_out, d_out, kFourMiB, hipMemcpyDeviceToHost, streams[0]));
    HIP_CHECK(hipStreamSynchronize(streams[0]));

    for (size_t i = 0; i < kNumFloats; i += 4099) {
        float expected = h_in[i];
        for (int k = 0; k < 512; k++) {
            expected = expected * 1.00001f + 0.00003f;
        }
        if (fabsf(h_out[i] - expected) > 1e-3f) {
            fprintf(stderr, "HIP result mismatch at %lu: got %f expected %f\n",
                    (unsigned long)i, h_out[i], expected);
            return 4;
        }
    }

    HIP_CHECK(hipStreamDestroy(streams[0]));
    HIP_CHECK(hipStreamDestroy(streams[1]));
    HIP_CHECK(hipFree(d_in));
    HIP_CHECK(hipFree(d_tmp));
    HIP_CHECK(hipFree(d_out));
    free(h_in);
    free(h_out);

    HIP_CHECK(hipDeviceSynchronize());
    printf("GPU_CHECK_OK\n");
    fflush(stdout);
    return 0;
}
