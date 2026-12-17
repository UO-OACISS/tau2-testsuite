TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

TAU_F90_WRAPPER = TAU_MAKEFILE=$(TAU_MAKEFILE) $(TAU_PREFIX_INSTALL_DIR)/$(CONFIG_ARCH)/bin/tau_f90.sh
FFLAGS          = -O2 -g
TARGET          = mpi_f08_test
RM              = /bin/rm -rf

all: $(TARGET)

$(TARGET): mpi_f08_test.f90
	$(TAU_F90_WRAPPER) $(FFLAGS) mpi_f08_test.f90 -o $@

clean:
	$(RM) $(TARGET) *.o *.pdb *.inst.* *.mod profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
