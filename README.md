# Processing-in-Memory Capstone

This repository contains the implementation and supporting experiments for my
undergraduate capstone on Processing-in-Memory (PIM) and heterogeneous CPU–DPU
execution. The current focus is a modular C workload-distribution engine that
supports CPU-only, simulated-DPU-only, and hybrid execution through
runtime-loaded workload plugins, with correctness validation and simulated DPU
cycle reporting.

Supporting UPMEM and uPIMulator experiments are used to study DPU architecture,
memory hierarchy, data movement, computation, and tasklet-level parallelism.

## Repository contents

### UPMEM SDK experiments

The [`upmem/`](upmem/) directory contains C experiments using the regular UPMEM
host/DPU programming flow:

1. `increment` — transfer one value to a DPU and read the incremented result.
2. `sum_dpus` — split an array across multiple DPUs and combine partial sums.
3. `tasklets` — use multiple tasklets, shared partial results, and a barrier.
4. `cooperative_sum` — overlap host CPU and asynchronous DPU computation.
5. `mram_sum` — transfer MRAM blocks into WRAM with `mram_read()` before summing.

Each directory contains `host.c`, `dpu.c`, a `Makefile`, and its own README.

```bash
cd upmem/increment
make clean
make
make run
```

### uPIMulator experiments

The [`upimulator/`](upimulator/) directory contains controlled, single-DPU
experiments for studying simulated DPU cycles:

- `increment`
- `loop_add`
- `wram_sum`
- `mram_sum`
- `tasklet_sum`

It also contains a correctness-focused generic C CPU–DPU distribution engine.
Runtime-loaded plugins supply the operation, CPU implementation, combination
semantics, and WRAM/MRAM DPU kernels. Sum, maximum, and count-even are included
examples:

```bash
make -C upimulator/engine/c
upimulator/engine/c/engine \
  --workload upimulator/engine/c/workloads/sum/plugin.so \
  --mode hybrid --cpu-share 0.4 \
  --dpu-memory mram --tasklets 8 \
  --input upimulator/engine/examples/mixed_values.txt
```

Run the six-case presentation demo with:

```bash
UPIMULATOR_ROOT=~/pim/upimulator/golang/uPIMulator \
  ./upimulator/engine/c/demo.sh
```

uPIMulator models the host, channel, rank, DPU, tasklet scheduler, instruction
pipeline, WRAM, MRAM, DMA, and memory controller. These experiments use its
existing `Logic[0_0_0]_logic_cycle` statistic—not host wall-clock time—and keep
the important files easy to distinguish:

```text
run_<experiment>.sh  experiment runner and cycle summary
task.c               DPU kernel
host.go              input generation and correctness check
CMakeLists.txt        benchmark build integration
```

The included installer adds the experiments and portable native-build support
to the tested uPIMulator revision:

```bash
git clone https://github.com/VIA-Research/uPIMulator.git
git -C uPIMulator checkout 870d916334e9ff0b190f555f951a9ec3c4257781
./upimulator/install.sh ./uPIMulator/golang/uPIMulator

cd uPIMulator/golang/uPIMulator
./run_loop_add.sh 100
./run_wram_sum.sh 128
./run_mram_sum.sh 128
./run_tasklet_sum.sh 12
```

See [`upimulator/README.md`](upimulator/README.md) for prerequisites, complete
installation steps, experiment parameters, and all run commands.

