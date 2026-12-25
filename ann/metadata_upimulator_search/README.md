# Metadata-filtered SIFT search in Go uPIMulator

This is a separate cycle-level execution path for the metadata-aware nearest-
neighbor experiment. It leaves `ann/metadata_dpu_search/` and its UPMEM SDK
functional-simulator program unchanged.

The prototype uses one DPU, one tasklet, K=1, and one or two real SIFT-small
candidates. Synthetic metadata is identical to the functional experiment:
the shared seed-42 permutation in `ann/metadata/upload_dates.csv`. Eligible IDs are
selected in ascending original-ID order after applying `upload_date >=` the
requested date.

`install.sh` installs an identical copy as `sift_upload_dates.csv` in the
simulator root. The runner supplies that path to both the Go adapter (through
`UPIMULATOR_METADATA_CSV`) and Python verifier (through `--metadata-file`).
Both validate the full 10,000-record permutation and filter by actual dates.
Rerun installation after regenerating metadata. The default date now selects
original IDs 2383 and 7573; expected neighbor IDs are computed from the data.
See the [shared metadata guide](../metadata/README.md) for generation commands,
examples, validation, and a suggested line-by-line review order.

## MRAM layout

```text
offset 0:       query, 128 float32 values (512 bytes)
offset 512:     candidate 0, 128 float32 values (512 bytes)
offset 1024:    candidate 1, 128 float32 values (512 bytes)
total:          1536 bytes (query + two padded vector slots; no ID region)
```

The DPU reads each vector into WRAM with aligned 512-byte `mram_read` calls.
Squared L2 uses float32 subtraction, multiplication, and addition. The UPMEM
compiler emits the SDK soft-float helpers; arithmetic is not replaced with
integer operations.

## Install and run

```bash
git clone https://github.com/VIA-Research/uPIMulator.git \
    /home/vboxuser/pim/upimulator
cd /home/vboxuser/pim/upimulator
git checkout 870d916334e9ff0b190f555f951a9ec3c4257781

cd /home/vboxuser/pim/upmem-tests/ann/metadata_upimulator_search
./install.sh /home/vboxuser/pim/upimulator/golang/uPIMulator

cd /home/vboxuser/pim/upimulator/golang/uPIMulator
./run_sift_metadata_search.sh \
    --query-id 42 --min-date 2027-05-17 --candidates 2
```

The runner captures the real DPU output, independently recomputes the same
filtered brute-force result in `decode_result.py`, and prints the simulator's
raw execution and memory counters. The Go adapter also supplies independently
calculated expected bytes to uPIMulator's normal output validator.

This is the Go cycle-level uPIMulator, not the UPMEM SDK functional simulator
and not physical UPMEM hardware. It is intentionally limited to two candidates
while validating soft-float execution and data layout.

## Floating-point compatibility fix

The DPU compiler emits the SDK helpers `__subsf3`, `__mulsf3`, and `__addsf3`.
The initial uPIMulator run exposed an ALU XOR defect: XOR returned its second
operand instead of combining both operands. That broke both the sign-bit flip
inside `__subsf3` and the opposite-sign test inside `__addsf3`.

The one-line ALU correction is covered by a Go unit test and the independent
`FLOAT_DIAGNOSTIC` DPU benchmark. The diagnostic covers the two original
subtraction failures, opposite-sign addition, positive and negative
multiplication, same-sign addition, zero, and `FLT_MAX`. No integer-distance
substitute is used.

The exact simulator correction is stored in
`upimulator_patch/0001-fix-xor-alu.patch`. `install.sh` verifies the documented
simulator revision and applies the patch only when it is not already present.
It refuses an incompatible revision or conflicting local edit instead of
overwriting it.

Run all cycle-level regressions with:

```bash
cd /home/vboxuser/pim/upmem-tests/ann/metadata_upimulator_search
./test_cycle_level.sh /home/vboxuser/pim/upimulator/golang/uPIMulator
```

## Execution measurements

The runner reports issued instructions and issued IPC, separate logic/memory
clock domains, scheduler breakdowns, row-buffer traffic and payload sizes.
It separately measures real host build/simulator/verifier wall and CPU times.
Each run preserves JSON results, raw logs/options/output/input streams, stdout,
and the metadata mapping in a unique `results/sift_metadata_search/` directory
under the installed simulator. Missing counters appear as N/A (JSON null).
See [execution statistics](../EXECUTION_STATISTICS.md) for every metric's source,
real examples, limitations and reproduction commands. The regression suite also
validates these artifacts and runs the installed XOR unit test.

## Packed-position output

The eight-byte output is `uint32 position` followed by float32 squared-L2 bits.
The Go CPU reference still uses original IDs for tie-breaking but emits the
expected packed position. The Python host verifier decodes the actual DPU
position, rejects values outside `[0, searched_count)`, then translates using
its host-only selected-ID array. The Go adapter retains `candidateIDs` only on
host; it never serializes that array into MRAM.

Packing is ascending by original ID. Thus `(distance, position)` and
`(distance, original ID)` have identical ranking/ties. Do not reorder packing
without revisiting this invariant. Float32 arithmetic and limits are unchanged.

The configuration is four bytes; padded MRAM input is 1536 bytes, including an
unused zero vector slot when searching one candidate. Total transferred input is
1540 bytes in both cases; useful logical input is `516 + searched_count * 512`.
ID-related payload fields are zero. Output stays eight bytes. JSON schema 2
explicitly identifies position semantics and records both positions and IDs.

The regression suite adds Go serialization/tie tests, Python bounds/source checks,
and an actual-DPU tie run on a temporary copy of SIFT-small. The fixture duplicates
the second qualifying vector from the first, so equal distances must return
position zero and the smaller original ID. Original dataset files stay untouched.
Archived raw input preserves the fixture vectors; the temporary dataset is removed.

## Optional squared-L2 early termination

The runner accepts `--prune-interval 0|1|4|8|16|32` and `--prune-counters 0|1`.
Defaults preserve full-distance execution without instrumentation. These select
compile-time kernel variants, not a new input layout. The K=1 threshold is valid
only after a neighbor exists. Strictly greater partial sums stop; ties do not.
Counter-free output stays eight bytes; diagnostic output is 16 bytes and the
independent verifier checks the DPU counters as well as the exact original-ID
result. See [mechanism, measurement scopes and matrix tests](../PRUNING.md).
