TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

TAU_CC_WRAPPER = TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 TAU_MAKEFILE=$(TAU_MAKEFILE) $(TAU_PREFIX_INSTALL_DIR)/$(CONFIG_ARCH)/bin/tau_cc.sh
CFLAGS         = -O2 -g
TARGET         = mpi_pthread_check
RM             = /bin/rm -rf

.PHONY: all clean

all: $(TARGET)

$(TARGET): mpi_pthread_check.c
	$(TAU_CC_WRAPPER) $(CFLAGS) -pthread mpi_pthread_check.c -o $@

clean:
	$(RM) $(TARGET) *.o *.pdb *.inst.* .mpi_pthread_*.tmp profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
