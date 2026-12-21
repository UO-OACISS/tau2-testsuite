TAU_CC ?= tau_cc.sh
CFLAGS ?= -O2 -Wall

.PHONY: all serial pthread clean

all: serial

serial: io_mem_check_serial

pthread: io_mem_check_pthread

io_mem_check_serial: io_mem_check.c
	$(TAU_CC) $(CFLAGS) -o $@ $<

io_mem_check_pthread: io_mem_check.c
	$(TAU_CC) $(CFLAGS) -DUSE_PTHREADS -pthread -o $@ $< -lpthread

clean:
	rm -f io_mem_check_serial io_mem_check_pthread *.o *.pdb *.inst.* *.ppk *.pprof \
	      profile.* ebstrace.* .io_mem_check_*.bin
	rm -rf MULTI_* traces
