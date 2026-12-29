TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

TAU_CXX_WRAPPER = TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 TAU_MAKEFILE=$(TAU_MAKEFILE) $(TAU_PREFIX_INSTALL_DIR)/$(CONFIG_ARCH)/bin/tau_cxx.sh
CXXFLAGS        = -std=c++11 -O1 -g -Wall
TARGET          = lifecycle_mem_check
RM              = /bin/rm -rf

.PHONY: all clean

all: $(TARGET)

$(TARGET): lifecycle_mem_check.cpp
	$(TAU_CXX_WRAPPER) $(CXXFLAGS) -pthread lifecycle_mem_check.cpp -o $@ -lpthread

clean:
	$(RM) $(TARGET) *.o *.pdb *.inst.* .lifecycle_mem_*.tmp profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
