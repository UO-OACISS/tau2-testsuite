TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

TAU_CC_WRAPPER = TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 TAU_MAKEFILE=$(TAU_MAKEFILE) $(TAU_PREFIX_INSTALL_DIR)/$(CONFIG_ARCH)/bin/tau_cc.sh
CFLAGS         = -O1 -g
TARGET         = omp_cold_start
RM             = /bin/rm -rf

.PHONY: all clean

all: $(TARGET)

# Deliberately bypass tau_cc.sh so main() does not initialize TAU before
# #pragma omp parallel.
main_uninst.o: main_uninst.c
	$(TAU_CC) $(CFLAGS) $(TAU_OPENMP_OPTION) -c main_uninst.c -o $@

worker_inst.o: worker_inst.c
	$(TAU_CC_WRAPPER) $(CFLAGS) $(TAU_INCLUDE) $(TAU_DEFS) $(TAU_OPENMP_OPTION) -c worker_inst.c -o $@

$(TARGET): main_uninst.o worker_inst.o
	$(TAU_CC_WRAPPER) $(CFLAGS) $(TAU_OPENMP_OPTION) main_uninst.o worker_inst.o -o $@

clean:
	$(RM) $(TARGET) *.o *.pdb *.inst.* *.pomp.* *.opari.inc opari.tab.* opari.rc profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
