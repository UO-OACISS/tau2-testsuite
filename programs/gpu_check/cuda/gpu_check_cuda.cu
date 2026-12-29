/*
 * gpu_check_cuda.cu — Deterministic CUDA / CUPTI / NVTX / UM accuracy test.
 *
 * Performs exact, known GPU operations across 2 CUDA streams and validates
 * numerical results on the host:
 *   - Memcpy: 2x H2D (1 MiB + 3 MiB = 4 MiB), 1x D2D (2 MiB), 1x D2H (4 MiB)
 *   - Kernels: 5x gpu_kernel_short (32 iters/elem), 3x gpu_kernel_long (512 iters/elem)
 *   - NVTX ranges: 2x nvtxRangePushA("GPU_CHECK_PHASE") / nvtxRangePop()
 *   - Optional (--um): 2 MiB Unified Memory managed allocation + H2D/D2H migration
 */

#include <cuda_runtime.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(__has_include)
#if __has_include(<nvtx3/nvToolsExt.h>)
#include <nvtx3/nvToolsExt.h>
#define GPU_CHECK_HAS_NVTX 1
#elif __has_include(<nvToolsExt.h>)
#include <nvToolsExt.h>
#define GPU_CHECK_HAS_NVTX 1
#endif
#else
#include <nvToolsExt.h>
#define GPU_CHECK_HAS_NVTX 1
#endif

#define CUDA_CHECK(call)                                                       \
    do {                                                                       \
        cudaError_t err__ = (call);                                            \
        if (err__ != cudaSuccess) {                                            \
            fprintf(stderr, "CUDA error %s:%d: %s\n", __FILE__, __LINE__,      \
                    cudaGetErrorString(err__));                                \
            return 1;                                                          \
        }                                                                      \
    } while (0)

static const size_t kOneMiB   = 1048576UL;
static const size_t kTwoMiB   = 2097152UL;
static const size_t kThreeMiB = 3145728UL;
static const size_t kFourMiB  = 4194304UL;
static const size_t kNumFloats = kFourMiB / sizeof(float);  /* 1,048,576 */

__global__ void gpu_kernel_short(const float *in, float *out, size_t n, int iters) {
    size_t idx = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (idx < n) {
        float v = in[idx];
        for (int i = 0; i < iters; i++) {
            v = v * 1.0001f + 0.0002f;
        }
        out[idx] = v;
    }
}

__global__ void gpu_kernel_long(const float *in, float *out, size_t n, int iters) {
    size_t idx = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (idx < n) {
        float v = in[idx];
        for (int i = 0; i < iters; i++) {
            v = v * 1.00001f + 0.00003f;
        }
        out[idx] = v;
    }
}

__global__ void gpu_kernel_um(float *buf, size_t n) {
    size_t idx = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (idx < n) {
        buf[idx] = buf[idx] * 2.0f + 1.0f;
    }
}

int main(int argc, char **argv) {
    int do_um = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--um") == 0) {
            do_um = 1;
        }
    }

    int dev_count = 0;
    CUDA_CHECK(cudaGetDeviceCount(&dev_count));
    if (dev_count <= 0) {
        fprintf(stderr, "No CUDA devices available\n");
        return 2;
    }
    int dev = 0;
    CUDA_CHECK(cudaSetDevice(dev));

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
    CUDA_CHECK(cudaMalloc(&d_in, kFourMiB));
    CUDA_CHECK(cudaMalloc(&d_tmp, kFourMiB));
    CUDA_CHECK(cudaMalloc(&d_out, kFourMiB));

    cudaStream_t streams[2];
    CUDA_CHECK(cudaStreamCreate(&streams[0]));
    CUDA_CHECK(cudaStreamCreate(&streams[1]));

    /* Exact Memcpy H2D: 1 MiB + 3 MiB = 4 MiB (2 transfers) */
    CUDA_CHECK(cudaMemcpyAsync(d_in, h_in, kOneMiB, cudaMemcpyHostToDevice, streams[0]));
    CUDA_CHECK(cudaMemcpyAsync(d_in + (kOneMiB / sizeof(float)),
                               h_in + (kOneMiB / sizeof(float)),
                               kThreeMiB, cudaMemcpyHostToDevice, streams[1]));
    CUDA_CHECK(cudaStreamSynchronize(streams[0]));
    CUDA_CHECK(cudaStreamSynchronize(streams[1]));

    /* Exact Memcpy D2D: 2 MiB (1 transfer) */
    CUDA_CHECK(cudaMemcpyAsync(d_tmp, d_in, kTwoMiB, cudaMemcpyDeviceToDevice, streams[0]));
    CUDA_CHECK(cudaStreamSynchronize(streams[0]));

    const int threads = 256;
    const int blocks = (int)((kNumFloats + threads - 1) / threads);

    /* Phase 1: 5 launches of gpu_kernel_short across 2 streams */
#ifdef GPU_CHECK_HAS_NVTX
    nvtxRangePushA("GPU_CHECK_PHASE");
#endif
    for (int i = 0; i < 5; i++) {
        gpu_kernel_short<<<blocks, threads, 0, streams[i & 1]>>>(d_in, d_tmp, kNumFloats, 32);
    }
    CUDA_CHECK(cudaStreamSynchronize(streams[0]));
    CUDA_CHECK(cudaStreamSynchronize(streams[1]));
#ifdef GPU_CHECK_HAS_NVTX
    nvtxRangePop();
#endif

    /* Phase 2: 3 launches of gpu_kernel_long (~16x work) across 2 streams */
#ifdef GPU_CHECK_HAS_NVTX
    nvtxRangePushA("GPU_CHECK_PHASE");
#endif
    for (int i = 0; i < 3; i++) {
        gpu_kernel_long<<<blocks, threads, 0, streams[i & 1]>>>(d_in, d_out, kNumFloats, 512);
    }
    CUDA_CHECK(cudaStreamSynchronize(streams[0]));
    CUDA_CHECK(cudaStreamSynchronize(streams[1]));
#ifdef GPU_CHECK_HAS_NVTX
    nvtxRangePop();
#endif

    /* Exact Memcpy D2H: 4 MiB (1 transfer) */
    CUDA_CHECK(cudaMemcpyAsync(h_out, d_out, kFourMiB, cudaMemcpyDeviceToHost, streams[0]));
    CUDA_CHECK(cudaStreamSynchronize(streams[0]));

    /* Validate numerical result of gpu_kernel_long(512 iters) on host */
    for (size_t i = 0; i < kNumFloats; i += 4099) {
        float expected = h_in[i];
        for (int k = 0; k < 512; k++) {
            expected = expected * 1.00001f + 0.00003f;
        }
        if (fabsf(h_out[i] - expected) > 1e-3f) {
            fprintf(stderr, "GPU result mismatch at %lu: got %f expected %f\n",
                    (unsigned long)i, h_out[i], expected);
            return 4;
        }
    }

    if (do_um) {
        const size_t um_bytes = kTwoMiB;
        const size_t um_elems = um_bytes / sizeof(float);
        float *um_buf = NULL;
        CUDA_CHECK(cudaMallocManaged(&um_buf, um_bytes));
        for (size_t i = 0; i < um_elems; i++) {
            um_buf[i] = (float)(i & 127UL) + 0.5f;
        }
        int conc_um = 0;
        cudaDeviceGetAttribute(&conc_um, cudaDevAttrConcurrentManagedAccess, dev);
        if (conc_um) {
#if defined(CUDART_VERSION) && (CUDART_VERSION >= 13000)
            cudaMemLocation dev_loc;
            dev_loc.type = cudaMemLocationTypeDevice;
            dev_loc.id = dev;
            cudaMemPrefetchAsync(um_buf, um_bytes, dev_loc, 0, streams[0]);
#else
            cudaMemPrefetchAsync(um_buf, um_bytes, dev, streams[0]);
#endif
        }
        int um_blocks = (int)((um_elems + threads - 1) / threads);
        gpu_kernel_um<<<um_blocks, threads, 0, streams[0]>>>(um_buf, um_elems);
        CUDA_CHECK(cudaStreamSynchronize(streams[0]));
        if (conc_um) {
#if defined(CUDART_VERSION) && (CUDART_VERSION >= 13000)
            cudaMemLocation host_loc;
            host_loc.type = cudaMemLocationTypeHost;
            host_loc.id = 0;
            cudaMemPrefetchAsync(um_buf, um_bytes, host_loc, 0, streams[0]);
#else
            cudaMemPrefetchAsync(um_buf, um_bytes, cudaCpuDeviceId, streams[0]);
#endif
            CUDA_CHECK(cudaStreamSynchronize(streams[0]));
        }
        for (size_t i = 0; i < um_elems; i += 4099) {
            float exp_um = ((float)(i & 127UL) + 0.5f) * 2.0f + 1.0f;
            if (fabsf(um_buf[i] - exp_um) > 1e-3f) {
                fprintf(stderr, "UM result mismatch at %lu: got %f expected %f\n",
                        (unsigned long)i, um_buf[i], exp_um);
                cudaFree(um_buf);
                return 5;
            }
        }
        CUDA_CHECK(cudaFree(um_buf));
    }

    CUDA_CHECK(cudaStreamDestroy(streams[0]));
    CUDA_CHECK(cudaStreamDestroy(streams[1]));
    CUDA_CHECK(cudaFree(d_in));
    CUDA_CHECK(cudaFree(d_tmp));
    CUDA_CHECK(cudaFree(d_out));
    free(h_in);
    free(h_out);

    CUDA_CHECK(cudaDeviceSynchronize());
    printf("GPU_CHECK_OK\n");
    fflush(stdout);
    return 0;
}
