ifeq ($(origin CXX),default)
CXX := hipcc
endif
ROCM_PATH ?= $(shell hipconfig --rocmpath 2>/dev/null || echo /opt/rocm)
CXXFLAGS += -std=c++11 -O2 -g -I$(ROCM_PATH)/include/rocprofiler-sdk-roctx/ -DROCPROF_SDK
LDFLAGS  += -L$(ROCM_PATH)/lib -Wl,-rpath,$(ROCM_PATH)/lib -lrocprofiler-sdk-roctx

all: gpu_check_hip

gpu_check_hip: gpu_check_hip.cpp
	$(CXX) $(CXXFLAGS) -o $@ $< $(LDFLAGS)

clean:
	rm -f gpu_check_hip *.o *.pdb *.inst.* *.ppk *.pprof profile.* ebstrace.*
	rm -rf MULTI_* traces traces.otf2 traces.def tau.perfetto*
