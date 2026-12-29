TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

TAU_CC_WRAPPER = TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 TAU_MAKEFILE=$(TAU_MAKEFILE) $(TAU_PREFIX_INSTALL_DIR)/$(CONFIG_ARCH)/bin/tau_cc.sh
CFLAGS         = -O1 -g -Wall
TARGET         = shlib_bfd_check
RM             = /bin/rm -rf

.PHONY: all clean

all: $(TARGET)

shlib_linked.o: shlib_linked.c
	$(TAU_CC_WRAPPER) $(CFLAGS) -fPIC -c shlib_linked.c -o $@

libshlib_linked.so: shlib_linked.o
	$(TAU_CC) -shared -fPIC shlib_linked.o -o $@

shlib_dlopen.o: shlib_dlopen.c
	$(TAU_CC_WRAPPER) $(CFLAGS) -fPIC -c shlib_dlopen.c -o $@

libshlib_dlopen.so: shlib_dlopen.o
	$(TAU_CC) -shared -fPIC shlib_dlopen.o -o $@

main.o: main.c
	$(TAU_CC_WRAPPER) $(CFLAGS) -c main.c -o $@

$(TARGET): main.o libshlib_linked.so libshlib_dlopen.so
	$(TAU_CC_WRAPPER) $(CFLAGS) main.o -L$(CURDIR) -Wl,-rpath,$(CURDIR) -lshlib_linked -ldl -o $@

clean:
	$(RM) $(TARGET) libshlib_linked.so libshlib_dlopen.so *.o *.pdb *.inst.* profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
