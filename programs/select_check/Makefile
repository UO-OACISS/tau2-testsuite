TAU_CC ?= tau_cc.sh
CFLAGS ?= -O2 -Wall

.PHONY: all clean

all: select_check

select_check.o: select_check.c select.tau
	TAU_OPTIONS="$(TAU_OPTIONS) -optTauSelectFile=select.tau" $(TAU_CC) $(CFLAGS) -c select_check.c -o $@

select_check: select_check.o
	$(TAU_CC) $(CFLAGS) -o $@ select_check.o

clean:
	rm -f select_check *.o *.pdb *.inst.* *.ppk *.pprof profile.* ebstrace.*
	rm -rf MULTI_* traces
