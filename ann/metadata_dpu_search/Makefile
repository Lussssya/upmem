UPMEM_HOME ?= /home/vboxuser/pim/upmem-sdk
DPU_CC := $(UPMEM_HOME)/bin/dpu-upmem-dpurte-clang
DPU_PKG_CONFIG := UPMEM_HOME=$(UPMEM_HOME) $(UPMEM_HOME)/bin/dpu-pkg-config
HOST_CXX := g++

PRUNE_INTERVAL ?= 0
PRUNE_COUNTERS ?= 0
PRUNE_FLAGS := -DPRUNE_INTERVAL=$(PRUNE_INTERVAL) -DPRUNE_COUNTERS=$(PRUNE_COUNTERS)
BUILD_DIR := $(if $(filter 0-0,$(PRUNE_INTERVAL)-$(PRUNE_COUNTERS)),build,build/prune-$(PRUNE_INTERVAL)-count-$(PRUNE_COUNTERS))
DPU_BINARY := $(BUILD_DIR)/dpu_search
HOST_BINARY := $(BUILD_DIR)/metadata_dpu_search

DPU_SOURCE := dpu/search.c
HOST_SOURCES := src/statistics.cpp src/host.cpp src/metadata.cpp ../faiss_cpp/src/vecs_io.cpp
METADATA_CSV := $(abspath ../metadata/upload_dates.csv)
HOST_INCLUDES := -I.. -Iinclude -I../faiss_cpp/include

.PHONY: all run test clean versions

all: $(DPU_BINARY) $(HOST_BINARY)

$(BUILD_DIR):
	mkdir -p $@

$(DPU_BINARY): $(DPU_SOURCE) include/search_common.h ../pruning_config.h | $(BUILD_DIR)
	$(DPU_CC) -std=c11 -O2 -DNR_TASKLETS=1 -Iinclude -I.. $(PRUNE_FLAGS) -o $@ $(DPU_SOURCE)

$(HOST_BINARY): Makefile $(METADATA_CSV) $(HOST_SOURCES) include/search_common.h include/metadata.hpp include/statistics.hpp ../pruning_config.h | $(BUILD_DIR)
	$(HOST_CXX) $(PRUNE_FLAGS) -std=c++20 -O2 -ffp-contract=off -Wall -Wextra -Wpedantic \
		-Wconversion -Wshadow $(HOST_INCLUDES) \
		-DDPU_BINARY='"$(abspath $(DPU_BINARY))"' \
		-DUPLOAD_METADATA_CSV='"$(METADATA_CSV)"' $(HOST_SOURCES) -o $@ \
		$$($(DPU_PKG_CONFIG) --cflags --libs dpu) \
		-Wl,-rpath,$(UPMEM_HOME)/lib

run: all
	UPMEM_HOME=$(UPMEM_HOME) LD_LIBRARY_PATH=$(UPMEM_HOME)/lib \
		UPMEM_PROFILE_BASE=backend=simulator ./$(HOST_BINARY) $(ARGS)

test: all
	METADATA_SEARCH_HOST="$(abspath $(HOST_BINARY))" ./run_tests.sh

versions:
	@$(DPU_CC) --version | head -n 1
	@$(DPU_PKG_CONFIG) --modversion dpu

clean:
	rm -rf $(BUILD_DIR)

