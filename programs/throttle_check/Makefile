TAU_CC ?= tau_cc.sh
CFLAGS ?= -O2 -Wall

.PHONY: all clean

all: throttle_check

throttle_check: throttle_check.c
	TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 $(TAU_CC) $(CFLAGS) -o $@ $<

clean:
	rm -f throttle_check *.o *.pdb *.inst.* *.ppk *.pprof profile.* ebstrace.*
	rm -rf MULTI_* traces
