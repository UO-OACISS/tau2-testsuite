TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

TAU_CC_WRAPPER = TAU_MAKEFILE=$(TAU_MAKEFILE) $(TAU_PREFIX_INSTALL_DIR)/$(CONFIG_ARCH)/bin/tau_cc.sh
CFLAGS         = -O1 -g $(TAU_INCLUDE) $(TAU_DEFS)
TARGET         = teardown_stress
RM             = /bin/rm -rf

.PHONY: all clean

all: $(TARGET)

$(TARGET): teardown_stress.c
	$(TAU_CC_WRAPPER) $(CFLAGS) -pthread teardown_stress.c -o $@

clean:
	$(RM) $(TARGET) *.o *.pdb *.inst.* .teardown_stress_*.tmp profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
