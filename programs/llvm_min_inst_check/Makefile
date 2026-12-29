TAU_CC ?= tau_cc.sh
CFLAGS ?= -O2 -Wall

.PHONY: all low high clean

all: low high

low: llvm_min_inst_low

high: llvm_min_inst_high

llvm_min_inst_low: llvm_min_inst_check.c
	TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 $(TAU_CC) $(CFLAGS) -o $@ $<

llvm_min_inst_high: llvm_min_inst_check.c
	TAU_COMPILER_MIN_INSTRUCTION_COUNT=100 $(TAU_CC) $(CFLAGS) -o $@ $<

clean:
	rm -f llvm_min_inst_low llvm_min_inst_high *.o *.pdb *.inst.* *.ppk *.pprof \
	      profile.* ebstrace.*
	rm -rf MULTI_* traces
