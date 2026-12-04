HIPCC    ?= hipcc
HIPFLAGS ?= --offload-arch=gfx942 -O2
BUILDDIR ?= ../build/tests

SOURCES := $(wildcard kernels/hip/*.cpp)
TARGETS := $(patsubst kernels/hip/%.cpp,$(BUILDDIR)/%,$(SOURCES))

.PHONY: all clean

all: $(TARGETS)

$(BUILDDIR)/%: kernels/hip/%.cpp common/test_utils.h | $(BUILDDIR)
	$(HIPCC) $(HIPFLAGS) -I. -o $@ $<

$(BUILDDIR):
	mkdir -p $(BUILDDIR)

clean:
	rm -rf $(BUILDDIR)
