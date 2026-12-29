TAU_CC ?= tau_cc.sh
CFLAGS ?= -O2 -Wall

.PHONY: all serial pthread clean

all: serial

serial: papi_check_serial

pthread: papi_check_pthread

papi_check_serial: papi_check.c
	TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 $(TAU_CC) $(CFLAGS) -o $@ $<

papi_check_pthread: papi_check.c
	TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 $(TAU_CC) $(CFLAGS) -DUSE_PTHREADS -pthread -o $@ $< -lpthread

clean:
	rm -f papi_check_serial papi_check_pthread *.o *.pdb *.inst.* *.ppk *.pprof \
	      profile.* ebstrace.*
	rm -rf MULTI_* traces
