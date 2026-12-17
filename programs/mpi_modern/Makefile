TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

TAU_CC_WRAPPER = TAU_MAKEFILE=$(TAU_MAKEFILE) $(TAU_PREFIX_INSTALL_DIR)/$(CONFIG_ARCH)/bin/tau_cc.sh
CFLAGS         = -O2 -g
TARGET         = mpi_modern
RM             = /bin/rm -rf

all: $(TARGET)

$(TARGET): mpi_modern.c
	$(TAU_CC_WRAPPER) $(CFLAGS) mpi_modern.c -o $@

clean:
	$(RM) $(TARGET) *.o *.pdb *.inst.* profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
