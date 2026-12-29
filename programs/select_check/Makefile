TAU_CC ?= tau_cc.sh
CFLAGS ?= -O2 -Wall

.PHONY: all clean

all: select_check

# Single-step compile+link ensures -optTauSelectFile is honored on both
# 1-step CompInst/LLVM/SALT/PDT invocations and runtime TAU_SELECT_FILE runs.
select_check: select_check.c select.tau
	TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 TAU_OPTIONS="$(TAU_OPTIONS) -optTauSelectFile=select.tau" $(TAU_CC) $(CFLAGS) select_check.c -o $@

clean:
	rm -f select_check *.o *.pdb *.inst.* *.ppk *.pprof profile.* ebstrace.*
	rm -rf MULTI_* traces
