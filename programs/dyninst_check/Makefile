CC ?= gcc
CFLAGS ?= -O1 -g -no-pie -Wall

.PHONY: all clean

all: dyninst_check

dyninst_check: dyninst_check.c
	$(CC) $(CFLAGS) dyninst_check.c -o $@

clean:
	rm -f dyninst_check dyninst_check.inst *.o profile.* ebstrace.*
	rm -rf MULTI_* traces
