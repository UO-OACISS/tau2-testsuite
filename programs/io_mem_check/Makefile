TAU_CC ?= tau_cc.sh
TAU_CXX ?= tau_cxx.sh
CFLAGS ?= -O2 -Wall
CXXFLAGS ?= -O2 -Wall

.PHONY: all serial pthread cpp clean

all: serial

serial: io_mem_check_serial

pthread: io_mem_check_pthread

cpp: io_mem_check_cpp

io_mem_check_serial: io_mem_check.c
	$(TAU_CC) $(CFLAGS) -o $@ $<

io_mem_check_pthread: io_mem_check.c
	$(TAU_CC) $(CFLAGS) -DUSE_PTHREADS -pthread -o $@ $< -lpthread

io_mem_check_cpp: io_mem_check_cpp.cpp
	$(TAU_CXX) $(CXXFLAGS) -o $@ $<

clean:
	rm -f io_mem_check_serial io_mem_check_pthread io_mem_check_cpp \
	      *.o *.pdb *.inst.* *.ppk *.pprof profile.* ebstrace.* .io_mem_check_*.bin
	rm -rf MULTI_* traces
