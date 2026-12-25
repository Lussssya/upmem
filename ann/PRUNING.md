# Optional partial squared-L2 termination

The default remains the original full-distance baseline: interval 0, counters
disabled. Both DPU kernels support compile-time check intervals **0, 1, 4, 8,
16 and 32**. The shared `ann/pruning_config.h` validates these choices. Limits,
float32 squared-L2 arithmetic, packed positions, host ID maps and metadata are
unchanged. SDK asynchronous batching remains optional and unchanged in structure.

## Mechanism and exactness

For an enabled interval the kernel evaluates consecutive fixed-size blocks in
dimension order. An inner loop computes exactly the same subtraction, product
and sequential float32 accumulation as the baseline. There is no modulo operation
or per-dimension interval division. After a block, with dimensions still left,
the kernel checks whether K valid positions exist and the partial distance is
**strictly greater** than the worst accepted distance. If so, it stops the
candidate and skips insertion. No check is needed after the final block.

SDK validity uses the Kth output-position sentinel; fewer than K candidates
therefore cannot activate a threshold. The cycle-level kernel uses its valid
best-position sentinel because K=1. In SDK pipeline mode, output positions and
threshold are reinitialized on every batch launch. A global top-K threshold is
not sent back to the DPU or used to prune another batch.

Squared differences are nonnegative. For the finite SIFT inputs and unchanged
sequential IEEE float32 arithmetic, adding a nonnegative term cannot decrease
an accumulated distance. Once the partial sum exceeds the current worst valid
neighbor, completion cannot improve that candidate's rank. Equality must not
terminate: full evaluation preserves exact ties and the existing ascending packed
position/original-ID tie order. The CPU references remain full-distance and
independent. The existing project does not define nearest-neighbor ordering for
NaN data; this feature does not introduce such a policy.

## Functional simulator variants

```bash
# Baseline (same build/ binary paths as before)
make -C ann/metadata_dpu_search
make -C ann/metadata_dpu_search test

# Counter-free pruning variant, including async mode if requested
make -C ann/metadata_dpu_search PRUNE_INTERVAL=8 PRUNE_COUNTERS=0 run \
  ARGS="--pipeline --batch-size 128 --query-id 17 --min-date 2026-01-01 --k 5 --stats-file build/prune8.csv"

# Diagnostic variant; test target selects the matching host binary
make -C ann/metadata_dpu_search PRUNE_INTERVAL=8 PRUNE_COUNTERS=1 test
```

Nondefault variants have separate directories such as
`build/prune-8-count-1/`; this avoids accidentally reusing another variant's
kernel/host. Compile-time definitions are passed to both host and DPU. CSV records
`prune_interval`, `pruning_counters`, `pruned_candidates` and
`dimensions_evaluated`. Pipeline counts sum batch-local measurements.

## Cycle-level variants

Use the supported installer to synchronize the adapter, kernel, shared header,
CMake variant definitions and verifier:

```bash
ann/metadata_upimulator_search/install.sh /home/vboxuser/pim/upimulator/golang/uPIMulator
cd /home/vboxuser/pim/upimulator/golang/uPIMulator
./run_sift_metadata_search.sh --query-id 42 --min-date 2027-05-17 --candidates 2 \
  --prune-interval 8 --prune-counters 0
```

The runner validates choices and supplies `ANN_PRUNE_INTERVAL` and
`ANN_PRUNE_COUNTERS` to the existing CMake/Go integration. It rebuilds the kernel
for each run and preserves the selected interval/instrumentation mode in the
JSON report's `pruning` section. The Go expected result and Python exact reference
still fully evaluate candidates. Diagnostic counter expectations are computed
separately by Go and Python; Python decodes and checks the actual DPU counters.
The simulator core instruction/memory models and XOR fix are untouched.

## Instrumentation and measurement scopes

Performance builds (`PRUNE_COUNTERS=0` or `--prune-counters 0`) contain no counter
updates or counter fields. Existing input layouts stay unchanged; output remains
48 bytes for SDK and eight bytes for Go. Counter values display N/A/null rather
than being inferred from time or a CPU estimate.

Diagnostic builds append two uint32 counters to the output: pruned candidates and
scalar dimensions evaluated (output 56 bytes SDK, 16 bytes Go). Counters reset on
each launch. Updates occur once per completed block, or once per full candidate
in interval-0 diagnostics. A pruned candidate has at least one unevaluated
dimension; no final-block rejection is counted. Counter collection changes code,
register allocation, instructions and output transfer bytes, so its cycles/times
must never be used as counter-free performance measurements or subtracted as a
universal correction. The harness records diagnostic and performance rows
separately for each interval/workload.

Whole 512-byte candidate vectors are still read from MRAM before evaluation.
This feature saves arithmetic, not MRAM reads or input bytes. SDK CSV retains all
host timing/transfer scopes; cycle JSON retains logic cycles, issued instructions,
host child-process timings, memory counters and raw logs. Clock-domain and VM
limitations in [execution statistics](EXECUTION_STATISTICS.md) still apply.

## Reproducible validation matrix

```bash
python3 ann/test_pruning.py --backend all
# Or --backend functional / --backend cycle
```

The harness creates local fixtures under ignored build storage; original SIFT
files are untouched. In the pruning fixture, the first selected vector equals
query 42 and the second differs in its first component. With K=1, threshold zero
makes the second candidate terminate after the first interval. Expected work is
`128 + interval` dimensions and one prune, versus 256 dimensions/zero prunes for
interval 0. The tie fixture makes both selected vectors equal to the query;
strict comparison must produce zero prunes and 256 dimensions. Fewer-than-K and
single-candidate cases likewise cannot prune. A one-candidate-per-batch SDK test
must evaluate 256 dimensions even when a zero-distance neighbor was found in
an earlier batch, verifying the local-only threshold.

Every interval has both diagnostic and counter-free SDK builds. Tests cover the
five SIFT correctness cases, async batches, empty batches, fewer-than-K, ties,
actual pruning and direct position/bounds self-tests. Diagnostic work counts are
checked against an independent sequential float32 top-K model. Cycle tests cover
all intervals/modes on SIFT and the pruning fixture, plus diagnostic tie and
single-candidate cases. Actual output positions, original IDs, distance bits,
input vectors/padding and measured counters are independently verified.

Artifacts are generated under `ann/metadata_dpu_search/build/pruning_validation/`:
per-case CSV/logs, fixtures and `summary.json`. Cycle records link to preserved
simulator JSON/raw logs. These outputs remain excluded from Git. The matrix is
sequential so performance runs do not overlap other simulator jobs.

## Functional-simulator measurements (2026-12-25)

All 132 matrix cases (six intervals, two instrumentation modes, eleven cases)
and per-variant self-tests passed. Below: query 17, filter 2026-01-01,
503 candidates, K=5. Diagnostic counts come from separate counter-enabled runs;
wall times come exclusively from counter-free runs. Pipeline capacity is 128
(four batches), with its threshold reset per batch. Total wall time includes
loading and independent CPU validation; it is not hardware kernel time.

| Interval | Sync pruned (diagnostic) | Sync dimensions (diagnostic) | Pipeline pruned (diagnostic) | Pipeline dimensions (diagnostic) | Sync total ms (counter-free) | Pipeline total ms (counter-free) |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 0 | 64384 | 0 | 64384 | 1811.904325 | 1960.905612 |
| 1 | 473 | 28207 | 424 | 37037 | 1683.832407 | 1617.136428 |
| 4 | 472 | 29028 | 422 | 37696 | 1157.550170 | 1551.516872 |
| 8 | 471 | 30024 | 417 | 38672 | 1176.774486 | 1538.361571 |
| 16 | 466 | 32128 | 400 | 40176 | 1256.036264 | 1523.637406 |
| 32 | 437 | 37760 | 341 | 44736 | 1617.145512 | 1759.703057 |

All intervals transfer 258056 input bytes and 48 output bytes in counter-free
synchronous mode; pipeline transfers 258080 input bytes and 192 output bytes.
Diagnostic output is 56 bytes synchronous or 224 bytes for four pipeline batches.
No original-ID data is transferred. Input vectors, candidate limits, K and the
selected metadata mapping are identical across these comparisons. Diagnostic
counts are independently checked, not inferred from performance timings.

## Cycle-level uPIMulator measurements (2026-12-25)

All 36 cycle-level cases passed (six intervals, two instrumentation modes,
SIFT two-candidate case, forced-prune fixture, and diagnostic one-candidate/tie
cases). For the table below, the SIFT case used query 42, filter 2027-05-17,
two searched candidates, K=1. The deterministic fixture uses the same two IDs,
with its first vector equal to the query and its second vector far away. The
fixture diagnostic run reports one pruned candidate and `128 + interval`
evaluated dimensions at every enabled interval; the performance run has
instrumentation disabled. The SIFT two-candidate search prunes none.

| Interval | SIFT logic cycles | SIFT issued instructions | SIFT memory-controller cycles | Fixture logic cycles | Fixture issued instructions | Fixture memory-controller cycles | Fixture row-buffer read bytes |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | 773166 | 70187 | 4638996 | 279860 | 25341 | 1679160 | 1536 |
| 1 | 798389 | 72480 | 4790334 | 142008 | 12809 | 852048 | 1536 |
| 4 | 775872 | 70433 | 4655232 | 142151 | 12822 | 852906 | 1536 |
| 8 | 770252 | 69921 | 4621512 | 145012 | 13081 | 870072 | 1536 |
| 16 | 767436 | 69665 | 4604616 | 153284 | 13833 | 919704 | 1536 |
| 32 | 771373 | 70024 | 4628238 | 172137 | 15548 | 1032822 | 1536 |

These values come from counter-free run JSON fields
`raw_counters.Logic[0_0_0]_logic_cycle`,
`raw_counters.Logic[0_0_0]_num_instructions`,
`raw_counters.MemoryController[0_0_0]_memory_cycle`, and
`raw_counters.RowBuffer[0_0_0]_read_bytes`. The fixture diagnostic runs count
`pruned_candidates=1`, with dimensions 129, 132, 136, 144 and 160 for intervals
1, 4, 8, 16 and 32 respectively; interval 0 evaluates 256 dimensions and
prunes none. Counts are returned from the DPU diagnostic output. Issued IPC is
instructions divided by logic cycles; retired instructions and DMA command
counts are unavailable in this simulator.

Both cycle cases retain a 1540-byte logical H2D payload and 8-byte D2H output;
the simulator's MRAM input stream is 1536 bytes and the reported row-buffer
read traffic is 1536 bytes (192 reads). Candidate-vector DMA reads remain whole
vector transfers, so partial arithmetic does not reduce MRAM bytes. The SIFT
counter-free host simulator-process wall measurements varied from 19.1 to
25.4 seconds across these sequential runs; that phase includes setup, assembly,
linking, simulation and verification, and is not a DPU-only time. Neither wall
time nor simulated cycles represent physical DPU performance. Interval 1
adds enough loop/check code to raise the SIFT cycle count; the fixture shows
large savings once pruning fires. This small set does not establish one best
interval across workloads.
