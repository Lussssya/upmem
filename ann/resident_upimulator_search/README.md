# Resident SIFT-small search in Go uPIMulator

Each run uses one simulated channel and rank, 1, 2, 4, or 8 DPUs, and
1, 2, 4, 8, or 16 tasklets per DPU. The default is one tasklet. With the
corrected 64 KiB WRAM, the default separate-buffer build fits through eight
tasklets. Both reuse layouts fit at 16. The linker rejects programs whose
footprint exceeds WRAM. The host assigns each record to exactly one DPU. Contiguous
partitioning assigns consecutive ranges, with the first `N % D` DPUs receiving
one extra record when `N` records do not divide evenly across `D` DPUs.
Round-robin assigns original ID `i` to DPU `i % D`. Both keep original ID order
within each partition and retain position-to-ID maps on the host.

The host preloads every partition into its DPU's MRAM and sends identical
query/filter WRAM payloads through the simulator's host-symbol transfers.
A separate WRAM symbol carries the local record count. The DPU reads only
active metadata columns in 128-record blocks, applies all active filter groups,
and fetches only eligible vectors. It computes squared L2 using float32
subtraction, multiplication, and accumulation, then maintains local top-K.
Each tasklet handles a static range of local records. Partitioning pairs of
metadata rows gives every nonempty range an eight-byte aligned start. Only an
odd tail needs DMA padding. Each tasklet owns its DMA storage and sorted
top-K list. The WRAM query and filters are shared read-only.

Choose the compile-time layout with `--buffer-mode`:

| Mode | Private bytes per tasklet | Filtering and scoring |
|---|---:|---|
| `separate` (default) | 2,048 | Load the three enabled-column buffers, then filter each position and immediately score its vector through a separate 512-byte buffer. |
| `reuse` | 528 | Read enabled columns serially into one 512-byte scratch buffer, refining a 16-byte bitmap after each read. Reuse the scratch buffer for vectors. |
| `partial` | 1,552 | Load enabled columns into three 512-byte buffers, evaluate all predicates in one pass into a 16-byte bitmap, then reuse the upload-day slot for vectors. |

The partial upload-day slot is a typed union of 128 metadata words and 128
floats. No vector DMA overwrites it until the entire metadata block has been
filtered. All modes use the existing predicate order, read every enabled
column, and keep candidate and dimension order. All tasklets synchronize
once, including those with empty ranges. Tasklet 0 merges the private lists
and counters into the original DPU output format. The single-tasklet build
retains its direct output path.

The host translates positions and merges the DPU rankings by distance and
original ID. A DPU with fewer than K matches returns only the matches it has.

## Per-DPU MRAM layout

For a partition with `n` records, let `C = 4 × round_up_to_even(n)` bytes.
Each odd-length column has one zero padding word. The final DMA block is
rounded to an eight-byte multiple and the kernel examines only real records.

| Array | Offset from MRAM heap | Size |
|---|---:|---:|
| Upload day | 0 | C |
| File size in KiB | C | C |
| Tag mask | 2C | C |
| Float32 vectors | 3C | 512 × n |

There is no record replication. The maximum per-DPU database occupies
5,240,000 bytes with one DPU, within the simulator's 64 MiB MRAM capacity.

## Reproduce on the VM

```bash
cd ~/pim/upmem-tests/ann/resident_upimulator_search
./install.sh ~/pim/upimulator/golang/uPIMulator
python3 run.py fixtures
python3 run.py tasklet-fixtures --timeout 120
python3 run.py compare --dpus 4 --query-id 42 --k 5 --min-date 2025-12-15 \
  --min-size 512 --max-size 2048 --all-tags outdoor,people
```

Use `sift --dpus N --partition contiguous` or `sift --dpus N --partition
round-robin` for a single strategy. The default for `sift` is one DPU with
contiguous partitioning. Use `--tasklets N` to set tasklets for `sift` or
`compare`. The benchmark and SDK builds both use the requested tasklet count,
which the runner checks against the build caches and linker configuration.
Date and size bounds are optional and inclusive.
`--all-tags` and `--any-tags` take comma-separated names from the
[image metadata mapping](../metadata/README.md#synthetic-sift-small-image-metadata).
Every enabled group must pass. K is 1–5. The default timeout is 300 seconds per
simulator process and can be changed with `--timeout`. Build artifacts are
reused within a suite for the same DPU count, tasklet count, buffer mode,
and diagnostics mode. These builds have separate directories from the simulator baseline.

## Statistics and verification

- `report.json` contains the global top-K, per-DPU workload and counters,
  and global metrics. `compare` also writes `comparison.json`. Each run preserves
  raw `log.txt` counters, `simulator.log`, and per-DPU binary results under
  `build/`.
- Initial database bytes sum all partition payloads, including column padding.
  Query input is 548 bytes per DPU recipient (544 shared-query bytes and
  a four-byte local count).
  Performance output is 72 bytes per DPU, or 80 with metadata early stop. Optional diagnostic builds with
  more than one tasklet append 32 bytes per tasklet. These are logical host
  payloads.
- The kernel returns examined and eligible record counts and metadata and
  vector DMA bytes. The runner checks that their DMA byte sum matches the
  simulator's MRAM row-buffer read-byte counter.
- A resident-only simulator hook snapshots logic and memory-controller
  counters when each DPU first becomes quiescent. All DPUs start on the same
  simulator timeline. The runner checks that the raw lockstep logic counters
  agree and equal the largest completion snapshot. The maximum completion
  count describes simulated parallel query execution. The mean and minimum
  describe per-DPU completion, and efficiency is
  `sum(completion cycles) / (DPU count × max completion cycles)`.
  Issued instructions are summed separately.
- Simulator process wall time includes compilation or build reuse, linking,
  initialization, simulation, and readback. Cycle metrics exclude host
  transfers. Runs use one query per process. Multi-query residency and
  physical hardware performance remain unverified.
- The CPU independently scans source vectors and metadata with float32
  arithmetic. The simulator compares each local output to a reference stream.
  The runner then checks the actual merged global results and eligible count
  against a separate scan of the original database. CPU filtering supplies
  verification only.

## Tasklet diagnostics and WRAM

`--tasklet-diagnostics` appends assigned and examined records, eligible
candidates, distance computations, and metadata and vector DMA bytes per
tasklet. The fixture runner checks every diagnostic word against a CPU
reference. Performance builds compile out these diagnostic stores and transfers.
They report tasklet assignment sizes and mark the unmeasured per-tasklet
counters as JSON `null` (N/A). For one tasklet the DPU counters already describe
that tasklet. Per-tasklet completion cycles and stack high-water marks are
N/A in this simulator configuration.

Per-DPU issued IPC is issued instructions divided by that DPU's completion
cycles. The global comparison uses completion-weighted issued IPC
(`sum(instructions) / sum(completion cycles)`). Raw scheduler breakdown and
active-tasklet counters use the simulator's lockstep timeline, including idle
time after an earlier DPU finishes. The WRAM footprint comes from the linker's
heap-start address relative to the WRAM base. It includes static data, the
shared query, DMA buffers and local results, 2 KiB of reserved stack per active
tasklet, and runtime cache and alignment. Inactive CRT stack symbols have a
null address and zero size. The kernel does not allocate from the WRAM heap.
Reserved bytes describe the linker layout; peak stack use is unavailable.

The installer updates the resident Go adapter and benchmark registration. It
applies `simulator.patch` to the installed simulator for per-DPU result
capture and completion counters, scoped to runs that set
`UPIMULATOR_RESIDENT_OUTPUT_DIR`. On Go uPIMulator revision
`870d916334e9ff0b190f555f951a9ec3c4257781`, it also applies the WRAM capacity,
active-stack, and WRAM alignment patches in `simulator_patches/` and checks
the existing XOR fix. The configured
WRAM byte range is `[0x0200, 0x10200)`. The linker counts static sections,
stack alignment, active stacks, runtime cache, and final heap alignment
against all 65,536 bytes. Positioning the heap pointer at the exclusive end
leaves zero space for dynamic allocation. The alignment patch handles
single-operand `.p2align` in WRAM data sections, zero-filling padding within
sections and between them in the load image. The linker previously parsed the
directive without applying it. A regression checks both linked addresses and
the bytes at those addresses; the runner also checks the linked DMA symbols,
allocation sizes, and MRAM transfer ranges.

The installer rebuilds the resident simulator and writes a manifest containing
the revision, patch hashes, WRAM configuration, and binary hash. The runner
checks the executable against the manifest and uses the binary hash in private
build-cache paths. Each run relinks the DPU image. Earlier build trees and raw
results remain available as historical artifacts.

All eight simulator fixtures passed. They include cross-DPU ties, uneven
partition sizes, zero matches, fewer than K matches, combined filter groups,
and an eight-DPU smoke test with three empty partitions.

## Prior single-tasklet placement comparison

Query 42, K=5, upload date on or after 2025-12-15, size 512–2,048 KiB, and
both outdoor and people returned the same results for both strategies and the
CPU reference. The three original IDs and squared distances, in rank order,
were 4391 (140579), 6918 (164533), and 1186 (417753).

Each DPU stored and examined 2,500 records and read 10,000 bytes from each
metadata column. Each run transferred 5,240,000 initial database bytes,
2,192 query bytes, and 288 output bytes.

| Partition | DPU | Eligible | Vector DMA B | MRAM read B | Logic cycles | Issued instructions | Memory-controller cycles |
|---|---:|---:|---:|---:|---:|---:|---:|
| Contiguous | 0 | 1 | 512 | 30,512 | 661,852 | 58,128 | 3,971,112 |
| Contiguous | 1 | 1 | 512 | 30,512 | 654,329 | 57,443 | 3,925,974 |
| Contiguous | 2 | 1 | 512 | 30,512 | 647,893 | 56,859 | 3,887,358 |
| Contiguous | 3 | 0 | 0 | 30,000 | 260,257 | 21,653 | 1,561,542 |
| Round-robin | 0 | 0 | 0 | 30,000 | 258,497 | 21,493 | 1,550,982 |
| Round-robin | 1 | 0 | 0 | 30,000 | 259,113 | 21,549 | 1,554,678 |
| Round-robin | 2 | 2 | 1,024 | 31,024 | 1,051,018 | 93,472 | 6,306,108 |
| Round-robin | 3 | 1 | 512 | 30,512 | 655,715 | 57,569 | 3,934,290 |

| Partition | Max logic cycles | Mean | Min | Total instructions | Efficiency | Simulator process wall time |
|---|---:|---:|---:|---:|---:|---:|
| Contiguous | 661,852 | 556,082.75 | 260,257 | 194,083 | 84.02% | 24.94 s |
| Round-robin | 1,051,018 | 556,085.75 | 258,497 | 194,083 | 52.91% | 25.43 s |

With this filter, contiguous placed the matches across three DPUs and
completed in 37.0% fewer simulated logic cycles. Both runs issued the same
total instructions. The recorded wall times include build and host work.

The earlier scaling, selectivity, and synthetic-skew evidence is preserved
with its [configurations and metric definitions](research/scaling-selectivity-skew/README.md).

## Original 128 KiB four-DPU tasklet comparison

These historical runs used the original 128 KiB simulator and reserved stacks
for all 24 slots. All runs used contiguous placement, query 42, K=5, randomized
SIFT-small metadata, and upload dates on or after 2025-12-25. All configurations found
21 eligible records and returned the same top-K as the CPU reference.
The one-tasklet row reuses the compatible previous measurement. The
single-tasklet search assembly has the same instruction stream as the saved
build used for that measurement. Diagnostic stores and transfers were
disabled for the performance comparison.

```bash
for t in 1 2 4 8 16; do
  python3 run.py sift --dpus 4 --partition contiguous --tasklets "$t" \
    --query-id 42 --k 5 --min-date 2025-12-25 --timeout 420
done
```

| Tasklets per DPU | Max completion cycles | Speedup | Issued IPC | Total MRAM read bytes | Linked WRAM per DPU (bytes) |
|---:|---:|---:|---:|---:|---:|
| 1 | 3,373,489 | 1.00× | 0.091 | 50,752 | 52,544 |
| 2 | 2,546,111 | 1.32× | 0.132 | 50,752 | 54,760 |
| 4 | 1,656,627 | 2.04× | 0.188 | 50,752 | 59,000 |
| 8 | 1,230,734 | 2.74× | 0.265 | 50,752 | 67,480 |
| 16 | 1,231,715 | 2.74× | 0.302 | 50,752 | 84,440 |

Eight tasklets had the lowest maximum completion count for this query.
Sixteen raised completion-weighted issued IPC while giving almost the same
completion time and consuming 16,960 additional WRAM bytes per DPU. The
maximum linked diagnostic footprint was 84,952 bytes, within this
simulator's 131,072-byte limit. The fixture suite verified uneven ranges, idle
tasklets, an empty DPU partition, zero and fewer-than-K matches, ties across
tasklets and DPUs, inclusive combined filters, and odd-tail DMA.

The original comparison is preserved in
[original-128-kib.json](research/tasklet-wram/original-128-kib.json).
Its raw logs remain on the VM under `build/tasklet-performance/`.
The historical commands above select the same workload with the current
patched installer; the corrected simulator yields new measurements. Simulator completion cycles, simulator process
wall time, and the installed simulator's WRAM capacity are specific to this
configuration. Hardware performance and portability to other WRAM budgets
remain unverified.

## Corrected 64 KiB comparison

The same four-DPU, contiguous, date-only workload was rerun with the patched
simulator. All executable runs found the same 21 candidates and matched the
CPU top-K. Each read 50,752 bytes from MRAM. Speedup uses the one-tasklet
maximum completion cycles for the corresponding simulator configuration.
The 16-tasklet separate-buffer build was rejected by the linker before execution.

Each memory value is bytes per DPU. Other linked bytes include static data,
the runtime cache, and alignment. The original build reserved 49,152 stack
bytes at every count. Revised reservations describe allocated space; peak
stack usage is unavailable.

| Tasklets | Linked bytes, original → corrected | Corrected stack bytes | Other linked bytes | Free bytes, original → corrected |
|---:|---:|---:|---:|---:|
| 1 | 52,544 → 5,440 | 2,048 | 3,392 | 78,528 → 60,096 |
| 2 | 54,760 → 9,704 | 4,096 | 5,608 | 76,312 → 55,832 |
| 4 | 59,000 → 18,040 | 8,192 | 9,848 | 72,072 → 47,496 |
| 8 | 67,480 → 34,712 | 16,384 | 18,328 | 63,592 → 30,824 |
| 16 | 84,440 → 68,056 required | 32,768 | 35,288 | 46,632 → 2,520 over capacity |

| Tasklets | Max logic cycles, original → corrected | Speedup, original → corrected | Issued IPC, original → corrected |
|---:|---:|---:|---:|
| 1 | 3,373,489 → 3,373,513 | 1.00× → 1.00× | 0.09054 → 0.09054 |
| 2 | 2,546,111 → 2,546,110 | 1.32× → 1.32× | 0.13241 → 0.13241 |
| 4 | 1,656,627 → 1,656,652 | 2.04× → 2.04× | 0.18800 → 0.18800 |
| 8 | 1,230,734 → 1,231,001 | 2.74× → 2.74× | 0.26480 → 0.26481 |
| 16 | 1,231,715 → N/A | 2.74× → N/A | 0.30209 → N/A |

Focused Go tests cover valid and crossing-end WRAM/DMA transfers, rejection
without a partial DMA write, active stack reservations for 1, 2, 4, 8, 16,
and 24 tasklets, and linker rejection when alignment exceeds capacity.
The XOR regression, INCREMENT, and MRAM_SUM passed. TASKLET_SUM executed
successfully with both 16 and 24 tasklets. Resident ANN fixture runs passed
with 1, 2, 4, and 8 tasklets. Its 16-tasklet diagnostic fixture correctly
failed to link at 68,568 bytes.

```bash
sim=~/pim/upimulator/golang/uPIMulator
./install.sh "$sim"
~/.local/go/bin/go -C "$sim" test -count=1 \
  ./src/linker/logic ./src/simulator/dpu/sram ./src/simulator/dpu/logic
python3 run.py tasklet-fixtures --timeout 150
```

The repeated performance commands are in the preceding section. Corrected
reports and logs are local to the VM under `build/wram-64-tasklet-performance/`,
including the paired `comparison.json`. Smoke logs are in `build/wram-64-smoke/`.
The 64 KiB model constrains simulated allocation; these runs do not measure
hardware performance or peak stack use.

## Prior full scratch reuse comparison

The reuse build replaces 2,048 private DMA bytes per tasklet with 512 DMA
bytes and a 16-byte bitmap. Private storage drops by 1,520 bytes per tasklet
before linker padding. The bitmap requires an additional filtering pass and
per-record bit operations, while metadata DMA still uses blocks of 128 and
candidate DMA transfers all 512 bytes. Eight-tasklet comparisons use
identical transfer requests. Sixteen tasklets can have more metadata
requests because each assigned range ends in its own DMA block, although
the compared workloads transfer the same payload bytes.

```bash
./install.sh ~/pim/upimulator/golang/uPIMulator
python3 run.py fixtures --buffer-mode reuse --timeout 150
python3 run.py tasklet-fixtures --buffer-mode reuse --timeout 150
for pair in separate:8 reuse:8 reuse:16; do
  python3 run.py sift --dpus 4 --partition contiguous --query-id 42 --k 5     --buffer-mode "${pair%:*}" --tasklets "${pair#*:}" --min-date 2025-12-25 --timeout 240
done
```

The combined-filter comparison uses `--min-date 2025-12-15 --min-size 512
--max-size 2048 --all-tags outdoor,people` with the same query and search
configuration. Reports distinguish source-derived kernel DMA request counts
from the simulator's measured MRAM row-buffer traffic. Raw outputs and
the consolidated JSON are under `build/buffer-reuse-comparison/`.

All six runs matched the independent CPU reference. The eight-tasklet
separate baselines were relinked and rerun with the alignment fix. IPC is
completion-weighted across DPUs. The table reports actual linked WRAM bytes;
an eight-byte difference between query runs at eight tasklets comes from
padding in different section orders.

| Workload | Buffer mode | Tasklets | Linked WRAM per DPU | Free WRAM per DPU | Max completion cycles | Issued instructions | Issued IPC |
|---|---|---:|---:|---:|---:|---:|---:|
| Date, 21 candidates | Separate | 8 | 34,736 | 30,800 | 1,230,836 | 883,232 | 0.265 |
| Date, 21 candidates | Reuse | 8 | 22,568 | 42,968 | 1,287,248 | 1,037,416 | 0.291 |
| Date, 21 candidates | Reuse | 16 | 43,752 | 21,784 | 1,278,118 | 1,047,159 | 0.334 |
| Combined, 3 candidates | Separate | 8 | 34,728 | 30,808 | 473,387 | 254,079 | 0.174 |
| Combined, 3 candidates | Reuse | 8 | 22,576 | 42,960 | 621,503 | 686,797 | 0.332 |
| Combined, 3 candidates | Reuse | 16 | 43,752 | 21,784 | 598,647 | 697,726 | 0.354 |

Stack, DMA buffer, and bitmap bytes per DPU are respectively
16,384 / 16,384 / 0 for separate-8, 16,384 / 4,096 / 128 for reuse-8, and
32,768 / 8,192 / 256 for reuse-16. Date-only traffic was 40,000 metadata
bytes and 10,752 vector bytes in every run. Combined-filter traffic was
40,000 bytes per metadata column and 1,536 vector bytes in every run.
Simulator MRAM reads matched those totals. The kernel issues 96 metadata
requests per enabled column with eight tasklets and 128 with sixteen,
plus one vector request per eligible record.

At eight tasklets, reuse added 4.6% maximum completion cycles for the
date-only query and 31.3% for the combined query. The combined query pays
for the extra column passes and bitmap operations even when an earlier
column already rejected a record. Reuse enabled the 16-tasklet workload
under 64 KiB, with 21,784 bytes of linked headroom in both measured runs.
These are simulator measurements for the two tested queries.

## Partial scratch reuse comparison

```bash
python3 run.py fixtures --buffer-mode partial --timeout 150
python3 run.py tasklet-fixtures --buffer-mode partial --timeout 150
for t in 8 16; do
  python3 run.py sift --dpus 4 --partition contiguous --tasklets "$t" \
    --buffer-mode partial --query-id 42 --k 5 --min-date 2025-12-25 --timeout 240
  python3 run.py sift --dpus 4 --partition contiguous --tasklets "$t" \
    --buffer-mode partial --query-id 42 --k 5 --min-date 2025-12-15 \
    --min-size 512 --max-size 2048 --all-tags outdoor,people --timeout 240
done
```

The partial comparison reuses the saved separate and full-reuse baselines
under the same corrected Go simulator build. The prior and current separate
and full-reuse kernels emitted identical main instructions at the measured
tasklet counts. Raw reports, logs, and the consolidated comparison are in
`build/partial-buffer-comparison/`.

| Workload | Partial tasklets | Linked WRAM per DPU (B) | Free WRAM per DPU (B) | Max completion cycles | Issued instructions | Issued IPC |
|---|---:|---:|---:|---:|---:|---:|
| Date, 21 candidates | 8 | 30,760 | 34,776 | 1,252,447 | 945,942 | 0.277 |
| Date, 21 candidates | 16 | 60,136 | 5,400 | 1,245,529 | 955,548 | 0.318 |
| Combined, 3 candidates | 8 | 30,768 | 34,768 | 494,079 | 316,041 | 0.204 |
| Combined, 3 candidates | 16 | 60,136 | 5,400 | 483,979 | 326,525 | 0.215 |

All 15 partial fixtures passed against the independent CPU reference. They
covered 1, 2, 4, 8 and 16 tasklets, and their output bytes matched available
reports for the same inputs in the other modes. The four performance runs
matched both saved modes. All linked DMA bases were eight-byte aligned and
the runner verified the private layout sizes and calculated transfer ranges.
At 16 tasklets, partial uses 24,576 DMA buffer bytes, 256 bitmap bytes and
32,768 reserved stack bytes per DPU.

Every date run transferred 40,000 metadata bytes and 10,752 vector bytes.
Every combined run transferred 40,000 bytes per metadata column and 1,536
vector bytes. The simulator's MRAM read bytes matched these totals. Derived
request counts were 96 per enabled column at eight tasklets and 128 at 16,
with 21 or 3 vector requests. At matched tasklet counts, partial preserved
the prior modes' requests and payloads.

Partial mode uses 496 fewer private bytes per tasklet than separate and
1,024 more than full reuse. In these runs it had fewer completion cycles
than full reuse at each matched tasklet count. The eight-tasklet partial
build was 1.8% slower than separate for date-only and 4.4% slower for the
combined query. The fused predicates avoid full reuse's per-column bitmap
updates, while partial still needs a second pass over the bitmap.

### Source walkthrough

All three kernel paths are in `benchmark/dpu/task.c`. CMake selects the
layout at `benchmark/dpu/CMakeLists.txt:6–13`.

| Mode | Storage and typed views | Core filtering in `main()` |
|---|---|---|
| Separate | 73–85 and 164–170 | 253–266 loads columns, 273–290 checks the ordered predicates, and 302–311 scores each passing position immediately. |
| Full reuse | 50–63 and 149–157 | 222–252 initializes and refines the bitmap per enabled column. `clear_ineligible_range()` is at 129–139. Lines 296–311 score set bits. |
| Partial | 50–60, 64–72 and 149–163 | 253–266 loads columns, 267–294 builds the bitmap in one metadata pass, and 296–311 scores set bits using the upload-day union slot. |

Tasklet merging starts at the barrier in `task.c:324`. The host's
`merge_neighbors()` in `run.py` combines the per-DPU rankings.

## Optional metadata early termination

`--metadata-early-stop` is available with `--buffer-mode reuse`. After each
enabled column, an empty eligibility bitmap ends the block immediately.
Date, size, and the joint ALL/ANY tag stage retain their order. All predicates
can only clear bits, so no later stage can make a rejected record eligible.
The default compiles the checks and the two early-stop counters out.

Run `python3 run.py early-stop-fixtures --timeout 150` for focused verification.
The [buffer-mode research comparison](research/buffer-modes/README.md) records
the combined-filter measurements, counter definitions, and reproduction
commands. Early stop reduced simulated MRAM read bytes from 121,536 to 70,656
at eight tasklets and to 69,248 at sixteen. All three neighbors were identical
to the disabled runs. The raw comparison is under `build/metadata-early-stop/`.
