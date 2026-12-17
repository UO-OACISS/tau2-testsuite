TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

TAU_CC_WRAPPER = TAU_MAKEFILE=$(TAU_MAKEFILE) $(TAU_PREFIX_INSTALL_DIR)/$(CONFIG_ARCH)/bin/tau_cc.sh
CFLAGS         = -O2 -g
RM             = /bin/rm -rf

.PHONY: all pthread mpi omp clean

all: pthread

pthread: ebs_stress_pthread

mpi: ebs_stress_mpi

omp: ebs_stress_omp

ebs_stress_pthread: ebs_stress.c
	$(TAU_CC_WRAPPER) $(CFLAGS) -pthread ebs_stress.c -o $@

ebs_stress_mpi: ebs_stress.c
	$(TAU_CC_WRAPPER) $(CFLAGS) -DEBS_STRESS_MPI -pthread ebs_stress.c -o $@

ebs_stress_omp: ebs_stress.c
	$(TAU_CC_WRAPPER) $(CFLAGS) -DEBS_STRESS_OMP $(TAU_OPENMP_OPTION) ebs_stress.c -o $@

clean:
	$(RM) ebs_stress_pthread ebs_stress_mpi ebs_stress_omp *.o *.pdb *.inst.* *.pomp.* *.opari.inc .ebs_stress_io_*.tmp profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
