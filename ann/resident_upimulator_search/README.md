# Resident SIFT-small search in Go uPIMulator

Each run uses one simulated channel and rank, 1, 2, 4, or 8 DPUs, and one
tasklet per DPU. The host assigns each record to exactly one DPU. Contiguous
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
The host translates positions and merges the local rankings by distance and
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
python3 run.py compare --dpus 4 --query-id 42 --k 5 --min-date 2025-12-15 \
  --min-size 512 --max-size 2048 --all-tags outdoor,people
```

Use `sift --dpus N --partition contiguous` or `sift --dpus N --partition
round-robin` for a single strategy. The default for `sift` is one DPU with
contiguous partitioning. Date and size bounds are optional and inclusive.
`--all-tags` and `--any-tags` take comma-separated names from the
[image metadata mapping](../metadata/README.md#synthetic-sift-small-image-metadata).
Every enabled group must pass. K is 1–5. The default timeout is 300 seconds per
simulator process and can be changed with `--timeout`. Build artifacts are
reused within each suite for the same DPU count and kept separate from the
installed simulator's baseline build directories.

## Statistics and verification

- `report.json` contains the global top-K, per-DPU workload and counters,
  and global metrics. `compare` also writes `comparison.json`. Each run preserves
  raw `log.txt` counters, `simulator.log`, and per-DPU binary results under
  `build/`.
- Initial database bytes sum all partition payloads, including column padding.
  Query input is 548 bytes per DPU recipient (544 shared-query bytes and
  a four-byte local count).
  Output is 72 bytes per DPU. These are logical host payloads.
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

The installer updates the resident Go adapter and benchmark registration. It
applies `simulator.patch` to the installed simulator for per-DPU result
capture and completion counters, scoped to runs that set
`UPIMULATOR_RESIDENT_OUTPUT_DIR`. The patch leaves existing capture behavior
available when that variable is unset.

All eight simulator fixtures passed. They include cross-DPU ties, uneven
partition sizes, zero matches, fewer than K matches, combined filter groups,
and an eight-DPU smoke test with three empty partitions.

## Targeted four-DPU SIFT-small comparison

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
