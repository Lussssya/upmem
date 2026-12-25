# Processing-in-Memory Capstone

Research prototype for an undergraduate capstone on **metadata-aware vector similarity search with Processing-in-Memory (PIM)**. The project explores which parts of a filtered nearest-neighbor search can run on UPMEM-style DPUs, how CPU–DPU data movement affects the design, and what instruction, memory, and scheduling costs are visible in simulation.

The current research baseline is **exact squared-L2 search over metadata-filtered SIFT vectors**. It provides a verified reference for future approximate and parallel implementations; it is **not yet a demonstrated PIM speedup**.

## Research workflow

```text
SIFT-small vectors + upload-date metadata
                  |
             CPU host
       load data and metadata
       apply date threshold
       pack eligible vectors
       retain original IDs on host
                  |
            CPU -> DPU
       query + candidate vectors
                  |
            DPU (MRAM)
          MRAM -> WRAM
       exact float32 squared L2
       maintain nearest positions
                  |
            DPU -> CPU
       packed positions + distances
                  |
       host validates positions
       maps back to original IDs
                  |
       independent CPU check
       + execution measurements
```

The CPU evaluates `upload_date >= minimum_date`; the DPU computes distances for the selected vectors. Original dataset IDs are preserved across filtering and packing. The programs are correctness-oriented prototypes, not yet an ANN index: the DPU scans the selected candidates exactly.

## Current experiments

| Component | Purpose | Current scope |
| --- | --- | --- |
| [FAISS C++ baseline](ann/faiss_cpp/README.md) | CPU IVF-Flat vs exact search on SIFT-small | IVF baseline and recall evaluation; no metadata filtering |
| [Shared metadata](ann/metadata/README.md) | Reproducible synthetic upload dates | Seed-42 permutation of 10,000 day values, shared by C++, Go and Python |
| [UPMEM SDK functional simulator](ann/metadata_dpu_search/README.md) | Verify CPU metadata filtering, DPU exact top-K and CPU/DPU agreement | One DPU, one tasklet, up to 10,000 candidates, K <= 5; synchronous baseline or optional async batches |
| [Go uPIMulator cycle-level integration](ann/metadata_upimulator_search/README.md) | Inspect simulated DPU instruction, scheduling and memory behavior | One DPU, one tasklet, 1–2 searched candidates, K = 1 |
| [Execution statistics](ann/EXECUTION_STATISTICS.md) | Document measured timings, bytes, simulated counters and their meanings | CSV/JSON reports, retained logs and correctness checks |

The two simulators serve **different purposes**:

- The **UPMEM SDK functional simulator** runs the actual C DPU kernel and checks results. Its host wall-clock times include simulator overhead, and are **not physical DPU execution times**.
- The **Go uPIMulator cycle-level simulator** produces model-specific logic cycles, issued instructions, scheduler breakdowns and memory-controller/row-buffer counters. Its simulated cycles are **not host CPU cycles or measured hardware latency**.

Neither backend is physical UPMEM hardware. Do not infer end-to-end PIM speedup by comparing host CPU time with simulated DPU cycles.

### Dataset and metadata

The experiments use **SIFT-small**: 10,000 base vectors, 100 queries and 128 float32 dimensions per vector. Dataset binaries are downloaded separately and are not committed; see [dataset setup](ann/datasets/README.md).

Upload dates are currently **synthetic but randomized reproducibly**: `ann/metadata/upload_dates.csv` assigns each original base ID exactly one date from 2000-01-01 through 2027-05-18, using a fixed seed (42). Dates are permuted independently of ID order, so date filtering selects scattered vectors rather than an ID suffix. This preserves controllable filter selectivity, but is **not real-world metadata**.

The code keeps the CSV as the shared authority instead of relying on C++, Go and Python to produce identical random sequences. We plan to evaluate datasets with real metadata separately.

## Packed-position search results

Both metadata-filtered experiments keep original database IDs exclusively on the
host. The DPU receives query/candidate vectors and returns packed candidate
positions with float32 squared-L2 distances. The host bounds-checks positions
before translating them back into original IDs. Packing is ascending by original
ID, so `(distance, position)` preserves `(distance, original ID)` ranking and ties.

The functional input payload is `520 + 512*N` bytes for N candidates, with a
48-byte output. The cycle-level adapter retains its one/two-candidate limit and
two padded vector slots: 1536 MRAM input bytes plus four configuration bytes,
with an eight-byte output. Neither kernel has an ID region, ID buffer or ID DMA
read. Exact distance arithmetic, metadata and the XOR fix are preserved.

Regression tests cover original results, returned positions, invalid bounds,
serialization and equal-distance tie-breaking. See the experiment READMEs and
[execution statistics](ann/EXECUTION_STATISTICS.md) for measured before/after
payloads and simulator counters. Dataset binaries, build products and raw logs
remain outside Git; run reports are generated locally.

## Optional asynchronous functional-simulator pipeline

The SDK experiment also supports `--pipeline --batch-size N` (1..10000; default
capacity 128). The synchronous path remains the default. One DPU is allocated
and loaded once, and the query is transferred once. The CPU incrementally filters
and packs the next host batch after launching the current batch with
`DPU_ASYNCHRONOUS`. It calls `dpu_sync()` before reading results or reusing DPU
input memory. Each batch retains its own host ID map; mapped local top-K results
merge into global top-K by `(distance, original ID)`.

```bash
make -C ann/metadata_dpu_search run ARGS="--pipeline --batch-size 128 --query-id 17 --min-date 2026-01-01 --k 5 --stats-file build/pipeline.csv"
```

This mode is verified with UPMEM SDK **2023.1.0**. It changes only the functional
host path; the DPU kernel, packed-position ABI and cycle-level uPIMulator mode
are unchanged. Two host buffers allow preparation to overlap DPU execution;
transfers and DPU batches remain serialized. Input is `512 + 8*B + 512*N` bytes
for B nonempty batches and N candidates; output is `48*B` bytes.

Regression tests compare synchronous and async results across multiple capacities,
restrictive/empty filters, fewer-than-K candidates and cross-batch ties. CSV reports
include cumulative filtering, packing, transfers, submission, synchronization,
merging and bytes. Independent full CPU-reference preparation runs after the timed
pipeline and is included in total validation time. Small batches add overhead;
simulator wall times establish neither physical speedup nor a measured overlap
fraction. See [pipeline details](ann/metadata_dpu_search/README.md#optional-asynchronous-cpu-dpu-pipeline)
and [recorded statistics](ann/EXECUTION_STATISTICS.md).

## Optional partial-distance pruning

Both ANN kernels support compile-time squared-L2 checks every 1, 4, 8, 16 or 32
dimensions; interval 0 preserves full-distance computation. A candidate stops
only when its partial sum strictly exceeds a valid local top-K threshold. Ties,
float32 arithmetic, host ID mappings and pipeline batch-local semantics remain
exact. Counter-free builds retain existing transfers; separate diagnostic builds
measure pruned candidates and dimensions evaluated. See [configuration,
correctness and measured validation](ann/PRUNING.md).

## What we measure

The [statistics guide](ann/EXECUTION_STATISTICS.md) gives exact counter definitions, timing scopes, examples, source functions and reproduction commands.

- **CPU/host:** dataset loading, metadata filtering, vector packing, CPU reference search, transfer API calls, simulator launch, verification and overall wall/CPU time.
- **Data movement:** query, candidate and result payload bytes, including the cycle-level adapter's fixed-slot padding. Original-ID transfer is zero; ID mappings remain on the host.
- **Cycle-level DPU:** logic cycles, **issued** instructions, issued IPC, scheduler breakdowns, memory-domain cycles, row-buffer reads/bytes, row activations and precharges.
- **Correctness:** exact original IDs and result ordering, with float32 distance checks against independent CPU results.

Important: CPU hardware cycle counters were unavailable in the tested Linux VM because of permissions; the report marks them `N/A` rather than estimating them. Memory-controller cycles and DPU logic cycles are different domains; they should not be added. Current example measurements are single-VM observations, not statistically repeated benchmarks or physical performance claims.

### Floating-point correctness

UPMEM DPUs do not have a native floating-point unit; the current exact-search kernel uses software float32 helpers. During cycle-level validation, we found an XOR logic defect in the tested uPIMulator revision that broke those helpers. The minimal correction and regression tests are preserved in [the uPIMulator integration](ann/metadata_upimulator_search/upimulator_patch/0001-fix-xor-alu.patch), with an installer that checks the pinned simulator revision. This is a **simulator correctness fix**, not a change to the distance algorithm.

## Quick start

The main experiments were developed on Linux with the UPMEM SDK and a local Go uPIMulator checkout. Setup details and tool prerequisites are in each experiment's README.

```bash
# Download SIFT-small (once)
cd ann/datasets
./download_siftsmall.sh
cd ../..

# Check the version-controlled metadata permutation
python3 ann/metadata/generate_upload_dates.py --check
python3 ann/metadata/test_metadata.py

# Build and test the functional-simulator search
make -C ann/metadata_dpu_search
make -C ann/metadata_dpu_search test
make -C ann/metadata_dpu_search run ARGS="--min-date 2027-05-01 --query-id 0 --k 5"
```

For cycle-level tests, install the pinned uPIMulator revision and this project's integration according to [its setup guide](ann/metadata_upimulator_search/README.md), then run:

```bash
ann/metadata_upimulator_search/test_cycle_level.sh \
  /home/vboxuser/pim/upimulator/golang/uPIMulator
```

The cycle-level scripts use the installed simulator and shared metadata, and archive run outputs as JSON plus raw logs. The `/home/vboxuser/pim/...` path above is the tested VM layout; adjust it for another installation.

## Research roadmap

The following items are **planned, not implemented**:

1. **Scale and validate the cycle-level baseline:** more searched candidates, top-K output and multiple queries; retain independent CPU checks.
2. **Study tasklet parallelism and memory behavior:** distribute vectors among tasklets, merge local results and evaluate scheduler stalls, DMA and row-buffer effects.
3. **Vary filter selectivity and placement:** quantify CPU filtering, payload sizes and CPU–DPU work distribution; test realistic metadata.
4. **Explore approximate search with RaBitQ:** investigate PIMCQG-inspired binary-quantized distance estimation using bitwise/integer DPU operations rather than float32 soft-float, with possible CPU reranking. Measure recall–cost tradeoffs against the exact baseline.
5. **Compare search strategies:** revisit IVF/other indexing and quantify when offloading is beneficial once transfer, computation and approximation costs are accounted for.

For RaBitQ, a compact binary representation alone is not a complete distance estimator: quantization, query-side processing and correction factors must be implemented and validated. The existing float32 kernel remains the exact reference.

## Other supporting work

This repository also contains earlier, smaller experiments for learning UPMEM architecture and CPU–DPU coordination:

- [`upmem/`](upmem/) — SDK increment, multi-DPU sum, tasklets, cooperative CPU–DPU sum and MRAM-to-WRAM summation.
- [`upimulator/`](upimulator/) — simulated increment, loops, WRAM/MRAM sum and tasklet benchmarks, plus an earlier plugin-based C CPU-only/DPU-only/hybrid workload-distribution engine. See [its README](upimulator/README.md) for setup and demos.

These experiments provide architectural background; **the metadata-aware ANN experiments in `ann/` are the current capstone focus**.
