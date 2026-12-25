# CPU metadata filter to DPU exact search

This correctness experiment filters SIFT-small base vectors by synthetic upload
date on the native CPU, transfers the eligible vectors to one simulated UPMEM
DPU, and performs exact squared-L2 nearest-neighbor search in a real DPU C
kernel.

The backend is the **UPMEM SDK 2023.1.0 functional simulator** selected with
`backend=simulator`. It is not the cycle-level Go uPIMulator and it is not
physical DPU hardware.

## Data and metadata

The experiment reuses the existing `ann/faiss_cpp` TEXMEX loader without
changing it. Synthetic upload dates come from the shared seed-42 permutation
in [`ann/metadata/upload_dates.csv`](../metadata/upload_dates.csv). Each original
ID and each day from 0 through 9999 occurs exactly once. Dates still run from
2000-01-01 through 2027-05-18, but qualifying IDs are scattered.
See the [shared metadata guide](../metadata/README.md) for regeneration,
validation, examples, loader paths, and a suggested line-by-line review order.

## Execution order

1. The host loads base and query `.fvecs` files.
2. `metadata.cpp` loads the shared dates and selects IDs satisfying `upload_date >=`
   the requested date.
3. The host independently computes the exact CPU reference on those candidates.
4. The host allocates one DPU with `backend=simulator` and transfers the query,
   filtered vectors and an
   8-byte configuration structure.
5. The DPU reads each 512-byte float vector from MRAM into WRAM, computes
   float32 squared L2, and maintains the best K results.
6. The DPU returns packed positions and distances in the 48-byte output.
   The host validates the result count and every position, maps positions through
   `FilteredCandidates.original_ids`, and compares original IDs/ranking/distances
   against the independent CPU reference.

The DPU has no hardware floating-point unit. This SDK compiles float operations
to compiler-rt soft-float routines. The metric remains float32 squared L2; it
is not converted to integer arithmetic. CPU compilation disables fused
multiply-add contraction. Results use deterministic `(distance, original ID)`
tie ordering and are compared with
`abs_error <= 1e-3 + 1e-6 * abs(reference)`.

## Memory layout

- Query: 128 float32 values in MRAM, read once into a 512-byte WRAM buffer.
- Candidates: up to 10,000 x 128 float32 values in MRAM, read one vector at a
  time into a second 512-byte WRAM buffer.
- Original IDs: retained exclusively in the host mapping; no DPU ID buffer or DMA.
- Computation: one DPU and one tasklet.
- Results: up to five uint32 packed positions and float32 distances in WRAM.

Every MRAM DMA operation is aligned, 8-byte granular, and at most 512 bytes,
within the SDK's 8-to-2048-byte DMA requirement. The maximum candidate payload
is 5,120,000 bytes, below one DPU's 64 MiB MRAM.

## Build and run

```bash
cd /home/vboxuser/pim/upmem-tests/ann/metadata_dpu_search
make
make run ARGS="--min-date 2027-05-01 --query-id 0 --k 5"
```

Or initialize the SDK environment and run the binary directly:

```bash
. /home/vboxuser/pim/upmem-sdk/upmem_env.sh simulator
./build/metadata_dpu_search \
    --dataset-dir ../datasets/siftsmall \
    --min-date 2026-01-01 --query-id 17 --k 5
```

Run all correctness cases:

```bash
make test
```

The test suite covers restrictive and less restrictive dates, no candidates,
fewer than K candidates, and multiple query IDs. It also checks the shared
metadata invariants and independently verifies DPU results in Python against
the CSV and original SIFT vectors, including original IDs, rankings, and distances.


## Execution measurements

Every run prints phase wall times, process CPU time, hardware-cycle availability,
payload bytes and experiment context, then writes a CSV. Use `--stats-file PATH`
to select the output; the default is `build/functional_statistics.csv` next to
the compiled DPU program. All timings describe the SDK functional simulator on
the host. See [execution statistics](../EXECUTION_STATISTICS.md) for exact scopes,
source definitions, real examples, limitations and reproduction commands.

## Packed-position invariant and tests

Metadata records and selected original IDs are ascending. Packing preserves this
order, so smaller positions correspond to smaller original IDs. The DPU orders
by `(squared L2, packed position)`, preserving the prior `(squared L2, original ID)`
ranking, including exact ties. Reordering candidates would require revisiting
this invariant. The float32 distance loop is unchanged.

Input payload is `8 + 512 + candidate_count * 512` bytes. Output remains 48 bytes.
`original_id_bytes` in CSV is zero; `host_original_id_mapping_bytes` measures the
retained host vector storage. `host_position_mapping` measures validation/lookup.
Console output shows both raw packed positions and mapped original neighbors.

`make test` retains all five SIFT cases and independently validates positions.
It also runs `--self-test`: actual-DPU equal-distance/top-K tests and host rejection
of out-of-range positions, sentinel positions and invalid result counts.

## Optional asynchronous CPU-DPU pipeline

The default remains the synchronous baseline. Opt in with:

```bash
make run ARGS="--pipeline --batch-size 128 --query-id 17 --min-date 2026-01-01 --k 5 --stats-file build/pipeline.csv"
```

`--batch-size` is the maximum number of eligible candidates per batch (1..10000;
default 128). It applies only with `--pipeline`. Metadata is scanned incrementally
using a cursor. Each batch retains its own ascending original-ID array and packed
vectors. One DPU is allocated and its program loaded once; the query is copied
once. For each nonempty batch the host copies configuration/vectors, launches
`DPU_ASYNCHRONOUS`, and filters/packs the next host batch while execution can
proceed. `dpu_sync()` completes before reading results or overwriting DPU inputs.
The current mapping stays alive through retrieval and bounds-checked lookup.
Exception cleanup also synchronizes an outstanding launch before freeing the DPU.

There are two host batch buffers and one reused DPU input region. Transfers and
batch DPU executions are serialized; only CPU preparation is scheduled to overlap
DPU execution. This offers overlap opportunity, not a guarantee of nonzero overlap
on every run. The installed SDK 2023.1.0 header declares both async launch and
`dpu_sync`, and the simulator regression suite exercises these APIs directly.

Each batch returns at most K local results. After position-to-ID translation the
host merges into a bounded global top-K ordered by `(distance, original ID)`.
An item outside a batch's local top-K cannot enter global top-K because at least
K items in its own batch already precede it. Ascending ID packing preserves ties
inside each batch; merging by original ID preserves ties across batches. Neither
the DPU kernel nor its float32 distance loop changes.

For N eligible candidates and B nonempty batches, cumulative application input is
`512 + 8*B + 512*N` bytes and output is `48*B` bytes. An empty pipeline loads once,
transfers only the 512-byte query, and launches no batches. IDs stay on the host.
Small batches add configuration, launch, synchronization and result-transfer costs.

CSV reports cumulative filtering, packing, input/output transfer, async submission,
explicit synchronization/wait, per-batch mapping, global merging, batch count and
bytes. `pipeline_execution` spans allocation through release, excluding the CPU
reference. `total_execution` also includes dataset/metadata loading and validation.
Validation independently uses the original full filtering/packing and CPU reference
AFTER the timed pipeline; its preparation cost is included in `cpu_exact_search`.
Thus validation still materializes all candidates and host mapping storage, even
though pipeline preparation itself holds only current/next batches. Pipeline output
prints final original IDs; it does not present batch-local positions as global ones.

`make test` includes five synchronous and twenty async comparison runs (batch sizes
1, 7, 128, 10000), independent Python result/byte validation, empty and fewer-than-K
cases, invalid capacities, and cross-batch tie tests. Outputs and `summary.json`
are saved in `build/pipeline_validation/`. The execution statistics guide includes
real observations and limitations; simulator wall times imply no physical speedup.

## Optional squared-L2 early termination

Use compile-time `PRUNE_INTERVAL=0|1|4|8|16|32` (default 0) and
`PRUNE_COUNTERS=0|1` (default 0). Enabled variants check a partial sum only after
each fixed-size block, once K valid neighbors exist. Strictly greater sums stop
and skip insertion; equality is fully evaluated. Pipeline thresholds are local
to each batch. Diagnostic builds append counters; performance builds retain the
48-byte output. See [pruning configuration, correctness and validation](../PRUNING.md).
