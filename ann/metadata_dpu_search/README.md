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
