# ANN execution statistics

These reports instrument the existing exact float32 squared-L2 experiments.
The packed-position update removes ID storage/reads from both DPU kernels.
Metadata, selection/packing order, candidate limits, distance arithmetic,
UPMEM SDK and simulator instruction/memory models remain unchanged. The shared metadata remains
`ann/metadata/upload_dates.csv`, generated with seed 42.

## Run and find results

From the repository root:

```bash
make -C ann/metadata_dpu_search test
make -C ann/metadata_dpu_search run ARGS="--query-id 0 --min-date 2027-05-01 --k 5 --stats-file build/example.csv"
ann/metadata_upimulator_search/test_cycle_level.sh /home/vboxuser/pim/upimulator/golang/uPIMulator
```

For a separate cycle-level run after installation:

```bash
cd /home/vboxuser/pim/upimulator/golang/uPIMulator
./run_sift_metadata_search.sh --query-id 42 --min-date 2027-05-17 --candidates 1
./run_sift_metadata_search.sh --query-id 42 --min-date 2027-05-17 --candidates 2
```

The functional binary prints its report and writes CSV with columns
`metric,value,unit,source`. Its default destination is
`ann/metadata_dpu_search/build/functional_statistics.csv`; `--stats-file` selects
another path. The test suite saves five distinct `build/statistics_*.csv` files.
The numeric values in the CSV use six decimal places. Context includes dataset
path/shape, query, filter date, mapping path/seed, eligible/searched counts, K,
DPU/tasklet counts, backend, compiler version, and correctness status.

Every cycle-level run creates a unique UTC-stamped directory under the installed
simulator's `results/sift_metadata_search/`. The runner prints its exact path.
It retains `result.json`, `host_timings.json`, `verification.json`, `log.txt`,
`options.txt`, simulator/verifier stdout logs, actual output bytes, generated
input byte streams, mapping CSV, and available args/value files. A subsequent
run reuses the simulator's working `bin/` directory but leaves these archives
intact. The existing integration supports sequential runs, not concurrent runs
that share that working directory.

JSON records all requested context, selected original IDs, CPU/DPU result bits,
metadata SHA-256, simulator revision and source hashes, simulator options, raw
counters, units, source functions, meanings, and clock domains. Missing values
are JSON `null` and console `N/A`. An explicit recorded zero remains zero.

## Native host measurement scopes

`Statistics::elapsed()` in `metadata_dpu_search/src/statistics.cpp` uses
`std::chrono::steady_clock` and converts elapsed durations to milliseconds.
`host.cpp::run()` marks dataset, metadata, filtering, packing, CPU search,
verification and total scopes. `run_dpu()` marks allocation/load, transfers,
synchronous launch and release scopes. The exact boundaries are listed below.
Every phase is host elapsed wall time, including time when the process is not
scheduled. In particular, `dpu_launch_execution` is the wall time of the SDK
functional simulator's synchronous API call; it is not physical DPU performance.

Filtering still scans the same `UploadMetadata` records in the same order.
`filter_by_minimum_date()` now selects IDs; the original packing loop moved to
`pack_candidate_vectors()`. That is the only split needed to time these steps
separately. `UploadMetadata` and `FilteredCandidates` are retained.

`process_cpu_ms()` uses `std::clock` deltas and `CLOCKS_PER_SEC`: current-process
CPU milliseconds, all threads, excluding child processes. It can exceed elapsed
wall time when multiple threads run. `total_execution` covers entry to `run()`
through verification and DPU release. It includes instrumentation/bookkeeping,
but excludes option parsing, reporting, program startup, and final container
and host-object destruction. Phase sums need not equal total time.

`HardwareCycles` attempts Linux `perf_event_open(PERF_COUNT_HW_CPU_CYCLES)` for
the calling thread, excluding kernel and hypervisor. If accessible, its scope
surrounds the measured pipeline plus counter/timing bookkeeping, and is narrower
in thread coverage than process CPU time. It rejects multiplexed/unscheduled
counts rather than scaling them. It never converts wall time to cycles.
In this VM, `/proc/sys/kernel/perf_event_paranoid` is 4, `perf stat -e cycles --
true` failed, and the direct syscall returned `Permission denied`. Reports
therefore show `host_cpu_cycles=N/A` with that reason. Permissions were not changed.

`measure_command.py` measures actual host subprocesses for Go build, DPU build,
the uPIMulator process, and independent Python verification. It uses
`time.perf_counter_ns()` around `subprocess.run()` for wall milliseconds and
`resource.getrusage(RUSAGE_CHILDREN)` deltas for user/system CPU milliseconds.
CPU usage includes the waited child and its waited descendants; wall time
includes spawning/waiting, while the timing wrapper's own startup and report
writing are excluded. Commands and working directories are recorded. These are
separate command scopes, not an end-to-end runner timer or kernel timings.
The simulator-process scope includes Go data preparation and CPU reference,
assembly/link, simulated execution, validation and log generation. The Python
scope includes dataset/metadata loading and independent verification. The
wrapper does not collect hardware CPU cycles and explicitly reports N/A.

## Simulated counter semantics

All raw counters come directly from `bin/sift_metadata_search/log.txt` for DPU
`[0_0_0]`. `report_statistics.py::read_counters()` parses the log;
`summarize_counters()` attaches units/source semantics and computes issued IPC.
It does not instrument or modify the simulator core. The source paths in the
table below are relative to its `src/simulator/dpu/` directory.

`Logic_num_instructions` counts scheduling/pipeline insertion, not retirement:
non-DMA instructions execute at this point, while DMA execution/completion is
later. IPC is this issued count divided by `Logic_logic_cycle`, never divided
by host time or memory cycles. The current core exports no retirement counter
or DMA-request counter. Row-buffer reads are split memory commands, not DMA
request counts.

`Dpu.Cycle()` in `src/simulator/dpu/dpu.go` advances logic once and invokes the
memory controller according to the existing frequency-ratio loop. Configured
frequencies come from `options.txt`; their MHz units are defined in `src/main.go`.
The defaults are logic=350 and memory=2400. The current loop converts each
per-call ratio difference to an integer; these runs advance memory six times
per logic cycle. Both raw counters are retained without changing that model
or converting either count to physical time.

Scheduler breakdowns count calls to `ThreadScheduler.Schedule()`, which can
be skipped under backpressure. They are not a complete universal busy/stall
partition. `active_tasklets_*` samples RUNNABLE states after scheduling (or
records zero for backpressure), not active-computation utilization. Cycle-rule
extra delays can overlap other work and must not be added to elapsed cycles.
FR/FCFS labels count specific open-row selection paths, not every DRAM command.

`RowBuffer.ServiceBusQ()` counts completed READ/WRITE commands and their sizes.
`MemoryScheduler.PopulateMemoryCommands()` splits DMA requests at the configured
minimum access granularity (8 bytes here) and row boundaries. Read bytes are
requested data bytes, not full-row activation traffic. Direct host initialization
via `MemoryController.Read/Write()` bypasses these counter increments. Row
activation/precharge counters are separate; uncounted flush activity must not
be inferred from them. No physical DRAM bus-byte counter is exported.

Counters are created lazily by `misc.StatFactory.Increment()`. An absent write
or backpressure counter is displayed as unavailable, even when it may simply
never have been incremented. It is not silently inferred to be zero.

## Current payload accounting (packed-position output)

Functional payload: configuration 8 bytes, query 512 bytes, candidate vectors
`count * 512`, original-ID transfer zero. Input is `520 + count * 512`; output
remains 48 bytes, containing positions instead of original IDs. The host retains
its uint64 ID vector. CSV distinguishes transferred `original_id_bytes=0` from
`host_original_id_mapping_bytes=count*8`; `host_position_mapping` times bounded
position-to-ID lookup. No functional MRAM-traffic counter is available.

Cycle-level payload: configuration 4 bytes, query 512 bytes, two padded candidate
slots of 512 bytes each. The old eight-byte ID region and its DMA read are removed.
Padded MRAM input is 1536 bytes; total transferred input is 1540 bytes in either
candidate case. Useful logical input is `516 + searched_count*512`. Output is
still eight bytes, now position plus distance bits. JSON schema 2 explicitly
records semantics, actual/expected positions, and mapped original IDs. ID payload
fields are zero. Byte-stream line counts measure transport bytes, not text size.

Host ID arrays remain ascending; every raw DPU position is bounds checked before
lookup. Ties by packed position therefore preserve ties by original ID. The Go
adapter emits expected positions; the Python independent host verifier maps the
actual result. Logical payload, padded transport and measured row-buffer traffic
remain separate quantities. Executable/runtime initialization remains excluded
from application input payload.

## Interpretation and review order

The recorded examples below are single observations in a VM, without pinning,
warmups or statistical repetitions. Host scheduling, caching, compilation caches,
background load and instrumentation affect them. Small phase timings can be
close to measurement overhead. CPU time, wall time, logic cycles, memory cycles,
summed delay cycles and scheduler samples have different scopes/units. Functional
and cycle-level examples also use different candidate counts and K. They cannot
establish an end-to-end physical speedup, and no speedup is calculated.

For a student review: start with C++ `run()`, `run_dpu()`, the filter/packing
split, then `Statistics::elapsed/report` and `HardwareCycles`. In Python, read
`measure_command.py::main()`, the decoder's optional JSON-writing block,
`read_counters()`, `summarize_counters()`, and `report_statistics.py::main()`.
The report helpers use only the standard library.

Tests check metadata invariants, all five functional cases against the existing
independent SIFT/CSV reference, CSV scope/payload fields, missing-vs-zero counter
semantics, IPC domain selection, both actual cycle-level JSON artifacts,
bit-exact CPU/DPU agreement, positive raw cycles/instructions, preserved raw
logs, the ten-case float diagnostic, and the five-case installed XOR unit test.

## Historical before-optimization functional example (2026-12-19)

SIFT-small: 10000 base vectors, 100 queries, 128 float32 dimensions;
query 0, minimum date 2027-05-01, eligible/searched=18, K=5, one DPU/tasklet,
shared seed 42. Correctness: PASS. These are functional-simulator host times.

Source CSV: `metadata_dpu_search/build/statistics_restrictive_filter.csv`.

| Metric | Recorded value | Unit | Exact source/scope |
|---|---|---|---|
| `dataset_loading` | 44.835706 | ms wall | texmex::read_fvecs base and query files, shape/range checks |
| `metadata_loading` | 0.679062 | ms wall | generate_upload_metadata shared CSV read and validation |
| `metadata_filtering` | 0.006773 | ms wall | parse_date and filter_by_minimum_date ID selection |
| `candidate_vector_packing` | 0.006122 | ms wall | pack_candidate_vectors copies base rows into contiguous storage |
| `cpu_exact_search` | 0.005826 | ms wall | cpu_exact_search squared L2, sort, top-K truncation |
| `dpu_allocation_and_load` | 2.521781 | ms wall | dpu_alloc, count check, dpu_load |
| `host_to_dpu_transfer` | 2.305528 | ms wall | configuration and query/candidate/ID dpu_copy_to calls |
| `dpu_launch_execution` | 84.185370 | ms wall | synchronous dpu_launch in SDK functional simulator |
| `dpu_to_host_transfer` | 0.415515 | ms wall | dpu_copy_from search_output |
| `dpu_release` | 0.619790 | ms wall | dpu_free |
| `cpu_result_verification` | 0.000655 | ms wall | compare_results status, count, IDs, order and tolerance |
| `total_execution` | 135.689903 | ms wall | run entry through verification and DPU release; excludes console/CSV and final container destruction |
| `process_cpu_time` | 204.458000 | ms CPU | std::clock delta; current process, all threads, excludes child processes |
| `host_cpu_cycles` | N/A | hardware cycles | perf_event_open: Permission denied |
| `host_cpu_cycles_status` | perf_event_open: Permission denied | context | perf_event_open probe; no wall-time estimate |
| `backend` | UPMEM-SDK-functional-simulator | context | backend=simulator; host wall times are not physical DPU timings |
| `dataset` | /home/vboxuser/pim/upmem-tests/ann/datasets/siftsmall | context | --dataset-dir |
| `metadata_mapping` | /home/vboxuser/pim/upmem-tests/ann/metadata/upload_dates.csv | context | shared CSV; Python random.Random(42).shuffle |
| `metadata_seed` | 42 | context | ann/metadata/generate_upload_dates.py |
| `filter_date` | 2027-05-01 | context | inclusive upload_date >= minimum_date |
| `compiler` | 13.3.0 | context | C++ __VERSION__ |
| `base_vectors` | 10000.000000 | vectors | base fvecs row count |
| `query_vectors` | 100.000000 | vectors | query fvecs row count |
| `dimensions` | 128.000000 | float32 components | validated fvecs dimensions |
| `query_id` | 0.000000 | context | --query-id |
| `eligible_candidates` | 18.000000 | vectors | filter_by_minimum_date |
| `searched_candidates` | 18.000000 | vectors | search_config.candidate_count |
| `k` | 5.000000 | context | --k |
| `dpus` | 1 | context | dpu_get_nr_dpus check |
| `tasklets` | 1 | context | Makefile NR_TASKLETS=1 |
| `config_bytes` | 8.000000 | bytes | sizeof(search_config_t) |
| `query_bytes` | 512.000000 | bytes | 128 float32 values |
| `candidate_vector_bytes` | 9216.000000 | bytes | packed candidate float count * sizeof(float) |
| `original_id_bytes` | 144.000000 | bytes | one uint64 transport ID per candidate |
| `host_to_dpu_bytes` | 9880.000000 | bytes | configuration + query + candidate vectors + IDs; excludes program/runtime transfers |
| `dpu_to_host_bytes` | 48.000000 | bytes | sizeof(search_output_t), including unused result slots |
| `correctness` | PASS | context | compare_results independent CPU reference |

## Historical before-optimization cycle-level examples (2026-12-19)

Both runs use query 42, minimum date 2027-05-17, two eligible vectors,
K=1, one DPU/tasklet, shared seed 42, the same SIFT-small dataset and dimensions.
Both passed with exactly matching CPU/DPU float32 result bits.

| Run | Searched IDs | Winning ID | Squared L2 |
|---|---|---|---|
| 1 candidate(s) | [2383] | 2383 | 346803.0 |
| 2 candidate(s) | [2383, 7573] | 7573 | 153624.0 |

All raw keys below have DPU identity `[0_0_0]` between the component name
and suffix; for example `Logic[0_0_0]_logic_cycle`. Sources are relative to
the installed simulator `src/simulator/dpu/`.

| Counter | One candidate | Two candidates | Unit/domain | Source function and definition |
|---|---:|---:|---|---|
| `Logic_logic_cycle` | 383420 | 773278 | cycles; DPU logic | `logic/logic.go:Logic.Cycle`: One increment per logic Cycle call; includes SDK/runtime execution |
| `Logic_num_instructions` | 34786 | 70194 | issued instructions; DPU logic | `logic/logic.go:Logic.ServiceThreadScheduler`: Increment after scheduling/pipeline insertion; DMA completion is later; not retirement |
| `ThreadScheduler_breakdown_run` | 34786 | 70194 | scheduling calls; DPU logic | `logic/thread_scheduler.go:ThreadScheduler.Schedule`: A runnable thread was selected |
| `ThreadScheduler_breakdown_dma` | 760 | 1130 | scheduling calls; DPU logic | `logic/thread_scheduler.go:ThreadScheduler.Schedule`: No issue; at least one issue-age-eligible thread was BLOCKed |
| `ThreadScheduler_breakdown_etc` | 347874 | 701954 | scheduling calls; DPU logic | `logic/thread_scheduler.go:ThreadScheduler.Schedule`: No issue and no such blocked thread; includes revolver delay and idle states |
| `Logic_backpressure` | N/A | N/A | cycles; DPU logic | `logic/logic.go:Logic.ServiceThreadScheduler`: Pipeline/cycle-rule/wait-queue admission failed; scheduler not called |
| `Logic_active_tasklets_0` | 808 | 1189 | samples; DPU logic | `logic/logic.go:Logic.ServiceThreadScheduler`: Zero RUNNABLE threads after scheduling, or backpressure |
| `Logic_active_tasklets_1` | 382612 | 772089 | samples; DPU logic | `logic/logic.go:Logic.ServiceThreadScheduler`: One RUNNABLE thread after scheduling; not busy-cycle utilization |
| `CycleRule_cycle_rule` | 11806 | 23815 | summed extra delay cycles; DPU logic | `logic/cycle_rule.go:CycleRule.ServiceInputQ`: Sum of CalculateExtraCycles register-bank delays; not additive elapsed time |
| `MemoryController_memory_cycle` | 2300520 | 4639668 | cycles; memory controller | `dram/memory_controller.go:MemoryController.Cycle`: One increment per memory-controller Cycle call |
| `MemoryScheduler_num_fr` | 48 | 48 | selections; memory controller | `dram/memory_scheduler.go:MemoryScheduler.ReorderFr`: Open-row match selected from non-head reorder-buffer position |
| `MemoryScheduler_num_fcfs` | 78 | 141 | selections; memory controller | `dram/memory_scheduler.go:MemoryScheduler.ReorderFr`: Open-row match selected from head; not every memory command |
| `RowBuffer_num_reads` | 129 | 193 | read commands; memory controller | `dram/row_buffer.go:RowBuffer.ServiceBusQ`: Completed row-buffer READ commands, split at min_access_granularity/row boundaries |
| `RowBuffer_read_bytes` | 1032 | 1544 | bytes; memory controller | `dram/row_buffer.go:RowBuffer.ServiceBusQ`: Sum of completed READ command sizes; not full activated row bytes |
| `RowBuffer_num_writes` | N/A | N/A | write commands; memory controller | `dram/row_buffer.go:RowBuffer.ServiceBusQ`: Completed row-buffer WRITE commands |
| `RowBuffer_write_bytes` | N/A | N/A | bytes; memory controller | `dram/row_buffer.go:RowBuffer.ServiceBusQ`: Sum of completed WRITE command sizes |
| `RowBuffer_num_activations` | 3 | 4 | row activations; memory controller | `dram/row_buffer.go:RowBuffer.ServiceActivationQ`: Activation commands moved to ready queue |
| `RowBuffer_num_precharges` | 2 | 3 | row precharges; memory controller | `dram/row_buffer.go:RowBuffer.ServicePrechargeQ`: Precharge commands moved to ready queue; excludes uncounted flush work |
| Issued IPC | 0.090726 | 0.090775 | issued instructions / logic cycle | `Logic_num_instructions / Logic_logic_cycle` |
| Retired instructions / DMA-request count / host hardware cycles | N/A | N/A | unavailable | No exported retirement/DMA-request counter; wrapper does not measure host cycles |

| Payload field | One candidate | Two candidates | Unit |
|---|---:|---:|---|
| `query_bytes` | 512 | 512 | bytes |
| `useful_candidate_vector_bytes` | 512 | 1024 | bytes |
| `useful_original_id_bytes` | 4 | 8 | bytes |
| `configuration_bytes` | 4 | 4 | bytes |
| `logical_useful_h2d_bytes` | 1032 | 1548 | bytes |
| `transferred_mram_input_bytes_including_padding` | 1544 | 1544 | bytes |
| `candidate_vector_slot_bytes_including_padding` | 1024 | 1024 | bytes |
| `original_id_slot_bytes_including_padding` | 8 | 8 | bytes |
| `transferred_h2d_bytes_including_padding` | 1548 | 1548 | bytes |
| `d2h_output_bytes` | 8 | 8 | bytes |

Payload source: `host.go` fixed transport layout and generated byte-stream
line counts, as defined in Payload accounting above.

| Run | Real host child-command phase | Wall ms | User CPU ms | System CPU ms |
|---|---|---:|---:|---:|
| 1 candidate(s) | go_build | 747.219446 | 126.336000 | 150.231000 |
| 1 candidate(s) | dpu_build | 863.366304 | 461.211000 | 404.275000 |
| 1 candidate(s) | simulator_process | 13008.372366 | 13602.137000 | 5411.913000 |
| 1 candidate(s) | python_verification | 199.433851 | 145.427000 | 52.882000 |
| 2 candidate(s) | go_build | 140.154821 | 92.440000 | 111.960000 |
| 2 candidate(s) | dpu_build | 863.341609 | 449.295000 | 413.823000 |
| 2 candidate(s) | simulator_process | 15837.471015 | 14912.556000 | 6538.324000 |
| 2 candidate(s) | python_verification | 152.882899 | 114.955000 | 35.675000 |

Host phase sources: `measure_command.py::main()`, `time.perf_counter_ns()`
and `resource.getrusage(RUSAGE_CHILDREN)`, with scopes described above.

Raw archives for these observations:

- `/home/vboxuser/pim/upimulator/golang/uPIMulator/results/sift_metadata_search/20261219T131227Z-q42-c1-HQYOsG`
- `/home/vboxuser/pim/upimulator/golang/uPIMulator/results/sift_metadata_search/20261219T131242Z-q42-c2-QQV3Uz`

The independent verifier, artifact validators, float diagnostic, XOR unit test
and both regression suites passed. Existing CMake compiler/ABI-probe and unused-
variable messages remained nonblocking. Snapshot checks verified unchanged
metadata CSV, generator/tests, Go selection/arithmetic, both kernels, XOR patch,
and all existing simulator files except the intentionally updated integration
runner and decoder. No commits or pushes were made.

## Packed-position optimization validation (2026-12-25)

A fresh before baseline was run from commit `0893a89`, followed by the same five
functional cases and the same query-42 one/two-candidate cycle-level cases after
removing ID MRAM regions, buffers, serialization, and associated DMA reads.
No distance-loop text changed in either kernel (verified against HEAD). Metadata,
filtering/packing code, seed-42 CSV and the saved XOR patch kept their original
hashes. Every tracked file in the separate simulator checkout retained its
pre-task hash; only the supported ANN integration files were synchronized.

The DPU now returns packed positions. C++ `map_dpu_results()` validates status,
count and positions before host lookup. Python `original_id_for_position()`
rejects negative, past-end and sentinel positions before lookup. The CPU
references still rank original IDs independently. Ascending original-ID packing
makes the new position tie order equivalent. C++ output remains 48 bytes and
Go output remains eight bytes. Kernel source checks find exactly two vector-DMA
call sites each, and no ID symbols/buffers. The SDK ELF symbol table and Go generated assembly
likewise contain no ID buffers; the Go input-byte tests confirm
exact query/vector content and zero padding with no ID suffix.

### Functional-simulator input comparison

All five final original-ID rankings and printed distances matched the before
baseline exactly, in addition to the independent SIFT/metadata verification.
Durations below are single real-host observations, not physical DPU performance.

| Query | Minimum date | Candidates | Before H2D bytes | After H2D bytes | Before total wall ms | After total wall ms |
|---:|---|---:|---:|---:|---:|---:|
| 99 | 2027-05-01 | 18 | 9880 | 9736 | 83.379083 | 84.558377 |
| 42 | 2027-05-17 | 2 | 1560 | 1544 | 56.021105 | 50.261182 |
| 17 | 2026-01-01 | 503 | 262080 | 258056 | 1393.019007 | 1505.373624 |
| 0 | 2027-05-19 | 0 | 520 | 520 | 39.167892 | 53.001678 |
| 0 | 2027-05-01 | 18 | 9880 | 9736 | 109.912576 | 86.659668 |

Configuration stays 8 bytes, query 512 bytes, vector input is candidates*512,
original-ID transfer is zero. The difference is exactly 8 bytes per candidate.
The host retains candidates*8 bytes of ID elements. `host_position_mapping` is
an additional measured phase, included in total execution. MRAM read bytes,
logic cycles, memory cycles and issued instructions are N/A for this functional
backend; no traffic or cycles were inferred from elapsed time.

### Cycle-level comparison

Both use query 42, minimum date 2027-05-17, seed 42, K=1, one DPU/tasklet.
Before and after CPU/DPU result bits and mapped original IDs agree exactly.
Padded MRAM input shrank from 1544 to 1536 bytes; configuration stays 4 bytes.
Output remains 8 bytes. One-candidate useful input is now 1028 bytes; two-candidate
useful input is 1540 bytes. Padding still reserves both vector slots.

| Metric | One candidate before | One candidate after | Two candidates before | Two candidates after |
|---|---:|---:|---:|---:|
| H2D bytes (including vector padding) | 1548 | 1540 | 1548 | 1540 |
| Row-buffer read bytes | 1032 | 1024 | 1544 | 1536 |
| Row-buffer read commands | 129 | 128 | 193 | 192 |
| Logic cycles | 383420 | 383352 | 773278 | 773166 |
| Memory-controller cycles | 2300520 | 2300112 | 4639668 | 4638996 |
| Issued instructions | 34786 | 34782 | 70194 | 70187 |

| Searched | Returned position | Mapped original ID | Squared L2 |
|---:|---:|---:|---:|
| 1 | 0 | 2383 | 346803.0 |
| 2 | 1 | 7573 | 153624.0 |

Counter sources/units and clock-domain limitations are unchanged from the
semantics section above. Row-buffer bytes are observed completed memory-command
bytes. Memory cycles are not host CPU cycles and must not be added to logic
cycles. Small host wall-time changes, including regressions in individual cases,
are noisy single VM observations; no end-to-end physical speedup is claimed.

### Tests and artifact locations

Passed: all five original functional cases, two functional DPU tie tests
(including top-K truncation), host invalid-count/position checks, four Python
counter/position/source tests, Go serialization/tie checks for both padding cases,
both original cycle-level ANN cases, their independent JSON/raw-input validators,
ten float-diagnostic cases, the installed XOR test, and a real cycle-level DPU
tie fixture. The latter duplicates the second selected SIFT vector in a temporary
copy, then verifies position 0 maps to ID 2383. The real dataset is untouched.
The temporary fixture is removed; its raw input vectors and reproducible fixture
recipe (`test_ties.py`) remain available.

Functional before/after CSVs, console logs and machine-readable `comparison.json`
are preserved locally under `metadata_dpu_search/build/packed_position_validation/`.
Build outputs remain ignored by Git. Cycle-level JSONs below sit beside their
preserved raw logs, input/output streams, metadata and timing files:

- 1 candidate before: `/home/vboxuser/pim/upimulator/golang/uPIMulator/results/sift_metadata_search/20261225T130451Z-q42-c1-6Et1hO/result.json`
- 1 candidate after: `/home/vboxuser/pim/upimulator/golang/uPIMulator/results/sift_metadata_search/20261225T131026Z-q42-c1-5SAOSa/result.json`
- 2 candidate before: `/home/vboxuser/pim/upimulator/golang/uPIMulator/results/sift_metadata_search/20261225T130507Z-q42-c2-hFEOQT/result.json`
- 2 candidate after: `/home/vboxuser/pim/upimulator/golang/uPIMulator/results/sift_metadata_search/20261225T131040Z-q42-c2-6LuVtw/result.json`
- Tie fixture: `/home/vboxuser/pim/upimulator/golang/uPIMulator/results/sift_metadata_search/20261225T131054Z-q42-c2-dU5vca/result.json`

## Optional asynchronous functional pipeline (2026-12-25)

Only `ann/metadata_dpu_search` changes in this step. The previous synchronous
mode is the default; `--pipeline --batch-size N` selects batching, with capacity
1..10000 (default 128). The DPU kernel and packed-position ABI are unchanged.
The installed `dpu-pkg-config --modversion dpu` reports **2023.1.0**. Its installed
`include/dpu/dpu.h` declares `DPU_ASYNCHRONOUS` (returns control after boot) and
`dpu_sync()` (waits for execution completion). Compilation and actual simulator
relaunch tests passed using those APIs without SDK changes.

`run_pipeline()` in `src/host.cpp` performs one allocation and program load,
transfers the query once, scans metadata incrementally, and prepares two host
batches. After async submission of current, next is filtered/packed using host
memory only. It synchronizes before reading current output or copying another
batch into DPU input memory. Current's original-ID array stays alive until
bounded position lookup completes. Exception cleanup synchronizes a pending
launch before freeing the DPU. Transfers use ordinary synchronous copies; there
is one reused DPU input region, not concurrent DMA into active input buffers.

Mapped local top-K results merge by `(distance, original ID)` into global top-K.
The merge stores at most 2K neighbors before truncation. Any item discarded from
a local top-K already has at least K predecessors in its own batch and cannot
enter the global top-K. Ascending original-ID packing makes the unchanged DPU
position tie order valid in every batch; original IDs resolve cross-batch ties.

### Scopes and cumulative bytes

All new durations use host `std::chrono::steady_clock`, in milliseconds:

| Metric | Source and scope |
|---|---|
| `pipeline_execution` | `run_pipeline`, allocation through final release; excludes CPU reference |
| `metadata_filtering` | Sum of cursor scans selecting next eligible IDs, including final empty scan |
| `candidate_vector_packing` | Sum of `pack_candidate_vectors` calls for batches |
| `host_to_dpu_transfer` | Query once, configurations/vectors per batch |
| `dpu_launch_submission` | Sum of `DPU_ASYNCHRONOUS` call durations; not execution duration |
| `synchronization_wait` | Sum of explicit `dpu_sync()` calls after preparing next |
| `dpu_to_host_transfer` | Sum of output reads after synchronization |
| `batch_position_mapping` | Sum of batch-local result validation and original-ID lookup |
| `global_topk_merge` | Sum of sort/truncate operations on mapped local results |
| `dpu_allocation_and_load`, `dpu_release` | One allocation/load and one final release |
| `total_execution` | Dataset/metadata load, pipeline, CPU reference and verification; reporting excluded |

The pipeline CPU reference is deliberately independent: AFTER pipeline execution,
full original filtering/packing and `cpu_exact_search()` run again. Their combined
cost is labeled `cpu_exact_search` for this mode. Thus validation materializes a
full candidate array; two-batch memory use describes pipeline preparation only,
not the complete validation process. The pipeline's final `host_position_mapping`
is zero because mapping is already included in `batch_position_mapping`.

For N candidates and B nonempty launches, input bytes are **512 + 8B + 512N**,
output bytes are **48B**, and original-ID transfer remains zero. Config bytes are
cumulative (8B), query bytes are 512, candidate bytes are 512N. The empty case
allocates/loads once and transfers just the query (512 bytes), with zero launches,
waits or output bytes. CSV records mode, capacity, batch/synchronization counts,
allocation/load counts, timings and cumulative bytes. Pipeline console neighbors
are mapped global IDs, without mislabeling batch-local positions as global ones.

### Reproduction and observed results

```bash
make -C ann/metadata_dpu_search test
make -C ann/metadata_dpu_search run ARGS="--pipeline --batch-size 128 --query-id 17 --min-date 2026-01-01 --k 5 --stats-file build/pipeline.csv"
```

The full test target passes its original five cases, original position/tie/bounds
checks, cross-batch equal-distance/top-K tests at capacities 1, 2 and 4, and a new
matrix of five synchronous versus twenty asynchronous runs. Async capacities are
1, 7, 128, 10000. Filters cover 18, 503, zero and two eligible vectors; K is 5
(or 3 for query 99). Invalid capacities 0, -1 and 10001 are rejected. Every case
matches synchronous IDs/ranking/distances and the independent Python SIFT/CSV
reference. Byte totals and one-time allocation/load counts are also validated.
No cycle-level simulator files or kernels changed in this step.

Measured single-run observations (total includes validation):

| Query | Filter | Capacity (0 = sync) | Candidates | Batches | Total wall ms | Filter ms | Pack ms | H2D ms | Wait ms | H2D bytes | D2H bytes |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | 2027-05-01 | 0 | 18 | 1 | 81.937835 | 0.007499 | 0.009026 | 1.246983 | N/A | 9736 | 48 |
| 0 | 2027-05-01 | 1 | 18 | 18.000000 | 502.494821 | 0.028520 | 0.010396 | 10.498604 | 413.201995 | 9872 | 864 |
| 0 | 2027-05-01 | 7 | 18 | 3.000000 | 85.028079 | 0.133806 | 0.012210 | 2.011014 | 47.407172 | 9752 | 144 |
| 0 | 2027-05-01 | 128 | 18 | 1.000000 | 86.862394 | 0.014977 | 0.003505 | 0.996129 | 49.718633 | 9736 | 48 |
| 17 | 2026-01-01 | 0 | 503 | 1 | 1291.435707 | 0.013870 | 0.184514 | 0.936016 | N/A | 258056 | 48 |
| 17 | 2026-01-01 | 7 | 503 | 72.000000 | 1370.388644 | 0.086047 | 0.163151 | 10.093914 | 1314.681001 | 258624 | 3456 |
| 17 | 2026-01-01 | 128 | 503 | 4.000000 | 1345.705649 | 0.044082 | 0.356695 | 3.384204 | 1302.412727 | 258080 | 192 |
| 0 | 2027-05-19 | 7 | 0 | 0.000000 | 37.051745 | 0.235118 | 0.000204 | 0.160898 | 0.000000 | 512 | 0 |

CSV and full console logs for each run plus machine-readable `summary.json` are
in `ann/metadata_dpu_search/build/pipeline_validation/` (ignored build artifacts).
The synchronous row has one launch; empty async has none. These observations
are not averages or physical DPU measurements. Small batches add transfers,
launches and synchronization; many observed async times are slower than sync.
CPU preparation is scheduled between launch and wait, but elapsed times do not
prove a specific amount of simultaneous execution. The simulator shares host
CPU resources, so no hardware speedup or physical performance claim is made.
Phase sums exclude unobserved DPU execution time and must not be interpreted as
a CPU/DPU clock-domain breakdown. Hardware cycle availability is unchanged.

## Optional partial-distance termination

Both experiments now provide interval variants 0, 1, 4, 8, 16 and 32. Interval 0
preserves the full-distance loop. New reports identify the selected interval and
whether counters were compiled in. DPU diagnostic counters measure pruned
candidates and evaluated dimensions; performance variants report these as N/A.
Diagnostic output grows by eight bytes (SDK 56, Go 16), while counter-free output
and all input layouts stay unchanged. Do not mix instrumented cycles/times with
performance comparisons. See [the pruning guide](PRUNING.md) for the correctness
argument, source/scopes, reproduction commands and measured matrix results.
