NVCC ?= nvcc
NVCCFLAGS ?= -O2 -g --compiler-options=-finstrument-functions
LDFLAGS ?= -ldl

all: gpu_check_cuda

gpu_check_cuda: gpu_check_cuda.cu
	$(NVCC) $(NVCCFLAGS) -o $@ $< $(LDFLAGS)

clean:
	rm -f gpu_check_cuda *.o *.pdb *.inst.* *.ppk *.pprof profile.* ebstrace.*
	rm -rf MULTI_* traces traces.otf2 traces.def tau.perfetto*
