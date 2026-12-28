/*
 * gpu_check_l0.cpp — Deterministic Intel oneAPI / SYCL / Level Zero accuracy test.
 *
 * Performs exact, known GPU operations across 2 in-order SYCL queues using USM
 * memcpy calls so TAU's Level Zero backend records verifiable kernel launch
 * counts, relative durations, and memcpy byte totals:
 *   - Memcpy: 2x H2D (1 MiB + 3 MiB = 4 MiB), 1x D2D (2 MiB), 1x D2H (4 MiB)
 *   - Kernels: 5x gpu_kernel_short (32 iters/elem), 3x gpu_kernel_long (512 iters/elem)
 */

#include <sycl/sycl.hpp>
#include <cmath>
#include <cstdio>
#include <cstdlib>

class gpu_kernel_short;
class gpu_kernel_long;

static constexpr size_t kOneMiB    = 1048576UL;
static constexpr size_t kTwoMiB    = 2097152UL;
static constexpr size_t kThreeMiB  = 3145728UL;
static constexpr size_t kFourMiB   = 4194304UL;
static constexpr size_t kNumFloats = kFourMiB / sizeof(float);

int main() {
    sycl::queue q0(sycl::default_selector_v, sycl::property::queue::in_order{});
    sycl::queue q1(q0.get_context(), q0.get_device(), sycl::property::queue::in_order{});

    float *h_in = static_cast<float *>(std::malloc(kFourMiB));
    float *h_out = static_cast<float *>(std::malloc(kFourMiB));
    if (!h_in || !h_out) {
        std::fprintf(stderr, "Host allocation failed\n");
        return 1;
    }
    for (size_t i = 0; i < kNumFloats; i++) {
        h_in[i] = static_cast<float>(i & 255UL) * 0.01f + 1.0f;
        h_out[i] = 0.0f;
    }

    float *d_in = sycl::malloc_device<float>(kNumFloats, q0);
    float *d_tmp = sycl::malloc_device<float>(kNumFloats, q0);
    float *d_out = sycl::malloc_device<float>(kNumFloats, q0);
    if (!d_in || !d_tmp || !d_out) {
        std::fprintf(stderr, "Device allocation failed\n");
        return 2;
    }

    /* Exact Memcpy H2D: 1 MiB + 3 MiB = 4 MiB (2 transfers) */
    q0.memcpy(d_in, h_in, kOneMiB);
    q1.memcpy(d_in + (kOneMiB / sizeof(float)),
              h_in + (kOneMiB / sizeof(float)), kThreeMiB);
    q0.wait();
    q1.wait();

    /* Exact Memcpy D2D: 2 MiB (1 transfer) */
    q0.memcpy(d_tmp, d_in, kTwoMiB).wait();

    /* 5 launches of gpu_kernel_short across 2 queues */
    for (int i = 0; i < 5; i++) {
        sycl::queue &q = (i & 1) ? q1 : q0;
        q.submit([&](sycl::handler &h) {
            h.parallel_for<gpu_kernel_short>(sycl::range<1>(kNumFloats), [=](sycl::id<1> idx) {
                float v = d_in[idx];
                for (int k = 0; k < 32; k++) {
                    v = v * 1.0001f + 0.0002f;
                }
                d_tmp[idx] = v;
            });
        });
    }
    q0.wait();
    q1.wait();

    /* 3 launches of gpu_kernel_long (~16x work) across 2 queues */
    for (int i = 0; i < 3; i++) {
        sycl::queue &q = (i & 1) ? q1 : q0;
        q.submit([&](sycl::handler &h) {
            h.parallel_for<gpu_kernel_long>(sycl::range<1>(kNumFloats), [=](sycl::id<1> idx) {
                float v = d_in[idx];
                for (int k = 0; k < 512; k++) {
                    v = v * 1.00001f + 0.00003f;
                }
                d_out[idx] = v;
            });
        });
    }
    q0.wait();
    q1.wait();

    /* Exact Memcpy D2H: 4 MiB (1 transfer) */
    q0.memcpy(h_out, d_out, kFourMiB).wait();

    for (size_t i = 0; i < kNumFloats; i += 4099) {
        float expected = h_in[i];
        for (int k = 0; k < 512; k++) {
            expected = expected * 1.00001f + 0.00003f;
        }
        if (std::fabs(h_out[i] - expected) > 1e-3f) {
            std::fprintf(stderr, "L0/SYCL result mismatch at %lu: got %f expected %f\n",
                         static_cast<unsigned long>(i), h_out[i], expected);
            return 3;
        }
    }

    sycl::free(d_in, q0);
    sycl::free(d_tmp, q0);
    sycl::free(d_out, q0);
    std::free(h_in);
    std::free(h_out);

    std::printf("GPU_CHECK_OK\n");
    std::fflush(stdout);
    return 0;
}
