# Metadata-filtered SIFT search in Go uPIMulator

This is a separate cycle-level execution path for the metadata-aware nearest-
neighbor experiment. It leaves `ann/metadata_dpu_search/` and its UPMEM SDK
functional-simulator program unchanged.

The experiment uses one DPU and one tasklet, with K=1–5 and up to 10,000
SIFT-small candidates. Synthetic metadata is identical to the functional experiment:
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
offset 512+512*i: candidate i (512 bytes)
total:          512 * (1 + searched_count) bytes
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
    --query-id 42 --min-date 2027-05-01 --candidates 18 --k 5
```

The defaults are two candidates and K=1. The candidate limit caps the number
of eligible vectors scanned. Filters must select at least one candidate.

The runner captures the real DPU output, independently recomputes the same
filtered brute-force result in `decode_result.py`, and prints the simulator's
raw execution and memory counters. The Go adapter also supplies independently
calculated expected bytes to uPIMulator's normal output validator.

Statistics describe the Go cycle-level model. Float32 software arithmetic
makes larger simulations expensive.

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

The DPU uses the functional SDK kernel's sorted top-K insertion. Its 48-byte
output contains a result count, status, five packed positions and five float32
distances. The verifier compares all returned ranks and distance bits against
the full CPU reference and maps positions to original IDs. When fewer than K
vectors qualify, only that many ranks are returned. Unused slots carry sentinel
values.

Packing is ascending by original ID, so distance ties ordered by packed position
match distance ties ordered by original ID. The configuration is eight bytes
(candidate count and K). Input totals `520 + searched_count * 512` bytes with no
unused vector slots. Original IDs stay on the host. JSON schema 3 records the
actual and expected ranked lists.

The regression suite adds Go serialization/tie tests, Python bounds/source checks,
and an actual-DPU tie run on a temporary copy of SIFT-small. The fixture duplicates
the second qualifying vector from the first, so equal distances must return
position zero and the smaller original ID. Original dataset files stay untouched.
Archived raw input preserves the fixture vectors; the temporary dataset is removed.

## Optional squared-L2 early termination

The runner accepts `--prune-interval 0|1|4|8|16|32` and `--prune-counters 0|1`.
Defaults keep full-distance execution and disable diagnostic counters. These
flags select compile-time kernel variants. The pruning threshold becomes valid
when K neighbors have been inserted. A partial sum must strictly exceed the
worst accepted distance to prune. Diagnostic output adds eight bytes for pruned
candidate and evaluated dimension counts. See the [pruning guide](../PRUNING.md)
for the correctness argument.
