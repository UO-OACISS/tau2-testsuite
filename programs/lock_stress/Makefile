TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

TAU_CC_WRAPPER = TAU_MAKEFILE=$(TAU_MAKEFILE) $(TAU_PREFIX_INSTALL_DIR)/$(CONFIG_ARCH)/bin/tau_cc.sh
CFLAGS         = -O1 -g $(TAU_INCLUDE) $(TAU_DEFS)
RM             = /bin/rm -rf

.PHONY: all pthread omp clean

all: pthread

pthread: lock_stress_pthread

omp: lock_stress_omp

lock_stress_pthread: lock_stress.c
	$(TAU_CC_WRAPPER) $(CFLAGS) -pthread lock_stress.c -o $@

lock_stress_omp: lock_stress.c
	$(TAU_CC_WRAPPER) $(CFLAGS) -DLOCK_STRESS_OMP $(TAU_OPENMP_OPTION) lock_stress.c -o $@

clean:
	$(RM) lock_stress_pthread lock_stress_omp *.o *.pdb *.inst.* *.pomp.* *.opari.inc .lock_stress_io_*.tmp profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
