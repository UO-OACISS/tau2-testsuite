TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

CC      = $(TAU_CC)
CXX     = $(TAU_CXX)
CFLAGS  = -O2 -g $(TAU_INCLUDE) $(TAU_DEFS)
LDFLAGS = $(USER_OPT)
LIBS    = $(TAU_LIBS) $(TAU_MPI_LIBS) $(LEXTRA1) $(EXTRALIBS)
RM      = /bin/rm -rf

.PHONY: all serial pthread clean

all: serial

serial: overhead_bench_serial

pthread: overhead_bench_pthread

overhead_bench_serial: overhead_bench.c
	$(CC) $(CFLAGS) -c overhead_bench.c -o overhead_bench_serial.o
	$(CXX) $(LDFLAGS) overhead_bench_serial.o -o $@ $(LIBS)

overhead_bench_pthread: overhead_bench.c
	$(CC) $(CFLAGS) -DOVERHEAD_PTHREAD -pthread -c overhead_bench.c -o overhead_bench_pthread.o
	$(CXX) $(LDFLAGS) -pthread overhead_bench_pthread.o -o $@ $(LIBS)

clean:
	$(RM) overhead_bench_serial overhead_bench_pthread *.o profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
