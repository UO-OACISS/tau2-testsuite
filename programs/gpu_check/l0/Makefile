ifeq ($(origin CXX),default)
CXX := icpx
endif
CXXFLAGS ?= -fsycl -std=c++17 -O2 -g
LDFLAGS ?=

all: gpu_check_l0

gpu_check_l0: gpu_check_l0.cpp
	$(CXX) $(CXXFLAGS) -o $@ $< $(LDFLAGS)

clean:
	rm -f gpu_check_l0 *.o *.pdb *.inst.* *.ppk *.pprof profile.* ebstrace.*
	rm -rf MULTI_* traces traces.otf2 traces.def tau.perfetto*
