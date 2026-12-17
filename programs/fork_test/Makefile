TAU_MAKEFILE ?= $(TAU_ROOT)/include/Makefile
include $(TAU_MAKEFILE)

CC      = $(TAU_CC)
CXX     = $(TAU_CXX)
CFLAGS  = -O2 -g $(TAU_INCLUDE) $(TAU_DEFS)
LDFLAGS = $(USER_OPT)
LIBS    = $(TAU_LIBS) $(LEXTRA1) $(EXTRALIBS)
TARGET  = fork_test
RM      = /bin/rm -rf

all: $(TARGET)

$(TARGET): fork_test.c
	$(CC) $(CFLAGS) -c fork_test.c -o fork_test.o
	$(CXX) $(LDFLAGS) fork_test.o -o $@ $(LIBS)

clean:
	$(RM) $(TARGET) fork_test.o profile.* MULTI_* traces traces.* tau.perfetto* *.trc *.edf
