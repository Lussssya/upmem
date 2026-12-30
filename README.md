# Processing-in-Memory Capstone

Research prototype for an undergraduate capstone on **metadata-aware vector similarity search using Processing-in-Memory (PIM)**. The project investigates CPU–DPU data movement, resident data placement, metadata filtering, parallel search, and memory/computation trade-offs on UPMEM-style DPUs.

The current implementation performs **exact metadata-filtered nearest-neighbor search** using float32 squared L2 distance. It is a verified baseline for future approximate nearest-neighbor (ANN) methods, not yet a compressed or approximate index.

## Current implementation: resident data and DPU-side filtering

The active research implementation is [`ann/resident_upimulator_search/`](ann/resident_upimulator_search/README.md). Vectors and metadata are preloaded into DPU-local MRAM; filtering and similarity computation both run on the DPUs.

```text
CPU: load vectors + metadata
     partition database across DPUs
                 |
          Initial MRAM preload
                 |
CPU: broadcast query + filter configuration to WRAM
                 |
      +----------+----------+
      |          |          |
    DPU 0      DPU 1      DPU ...
      |          |          |
   Local metadata filtering (MRAM → WRAM)
   Fetch eligible vectors only
   Parallel tasklet-local squared-L2 search
   Merge tasklet-local top-K into DPU top-K
      |          |          |
      +----------+----------+
                 |
CPU: map local positions to original IDs
     merge DPU results into global top-K
     verify independently against CPU exact search
```

- **Data placement:** configurable 1, 2, 4 or 8 DPUs, with contiguous or round-robin partitioning. Each vector belongs to exactly one DPU.
- **Intra-DPU parallelism:** configurable 1, 2, 4, 8 or 16 tasklets, subject to the 64 KiB WRAM limit. Tasklets use private working storage and share read-only query/filter configuration.
- **Metadata filtering:** inclusive upload-date and file-size ranges, and ALL/ANY tag predicates. Metadata is stored in separate MRAM columns and scanned in blocks of 128 records.
- **Search:** only metadata-eligible vectors are fetched and scored. Tasklet-local, DPU-local and global top-K results preserve deterministic original-ID tie-breaking. K is 1–5.
- **Correctness:** independent CPU exact search checks eligible counts, result IDs, ranking and distances.

The earlier CPU-filtered approach is preserved for comparison: the CPU filters and packs eligible vectors, then transfers them to the DPU for distance computation. The resident approach instead loads the database initially and sends query/filter configuration and returns results. Current simulator runs execute one query per process; persistent residency across multiple queries is not yet verified.

## WRAM buffer strategies

Three compile-time layouts are available. Each tasklet owns its buffer storage and top-K state.

| Mode | Private buffer/bitmap bytes per tasklet | Method |
| --- | ---: | --- |
| `separate` (default) | 2,048 | Three metadata buffers and a separate vector buffer; filter and score in one pass |
| `reuse` | 528 | One 512-byte scratch buffer and a 16-byte eligibility bitmap; process metadata columns sequentially |
| `partial` | 1,552 | Three metadata slots and a bitmap; evaluate all predicates together, then reuse one slot for candidate vectors |

Full reuse supports optional `--metadata-early-stop`: when a block's eligibility bitmap becomes empty, skip remaining metadata-column reads and its candidate scan. All modes retain 128-record metadata blocks, full-vector DMA reads and exact float32 scoring. Separate buffers fit through eight tasklets; both reuse modes fit at sixteen under the corrected 64 KiB WRAM configuration.

## Experimental findings

Representative measurements from the Go cycle-level uPIMulator, on SIFT-small with synthetic metadata:

| Experiment | Measured result |
| --- | --- |
| DPU scaling (one tasklet, fixed dataset, three eligible vectors) | 3.36× simulated completion speedup with 4 DPUs; 4.17× with 8 DPUs, relative to one DPU |
| Data placement (four DPUs, one tasklet, 21 eligible vectors) | Round-robin reduced maximum completion cycles by 69.1% versus contiguous under controlled synthetic timestamp skew; randomized metadata showed a 0.13% difference |
| Tasklet scaling (four DPUs, 21 eligible vectors, corrected 64 KiB WRAM) | Eight tasklets achieved 2.74× simulated completion speedup versus one tasklet |
| Full scratch reuse (eight tasklets, date-only filter) | Linked WRAM fell from 34,736 B to 22,568 B per DPU, with 4.6% more completion cycles |
| Partial reuse (16 tasklets, date-only filter) | Linked WRAM of 60,136 B per DPU; the separate-buffer layout exceeds 64 KiB |
| Metadata early stop (eight tasklets, combined filter, three eligible vectors) | MRAM read traffic fell from 121,536 B to 70,656 B (41.9%); maximum completion cycles fell by 13.6% versus full reuse without early stop |

The eight-tasklet combined-filter comparison illustrates the memory/performance trade-off:

| Buffer strategy | Linked WRAM per DPU | Maximum completion cycles |
| --- | ---: | ---: |
| Separate | 34,728 B | 473,387 |
| Partial reuse | 30,768 B | 494,079 |
| Full reuse | 22,576 B | 621,503 |
| Full reuse + early stop | 22,640 B | 537,086 |

All configurations in these comparisons matched the independent CPU reference. The results show that data placement, tasklet count, buffer layout and predicate processing affect different resources; no single strategy is universally optimal.

Reproducible configurations, metric definitions and consolidated results:
- [DPU scaling, selectivity and metadata skew](ann/resident_upimulator_search/research/scaling-selectivity-skew/README.md)
- [Tasklet scaling and WRAM correction](ann/resident_upimulator_search/README.md#corrected-64-kib-comparison)
- [Buffer strategies and metadata early stop](ann/resident_upimulator_search/research/buffer-modes/README.md)

**Measurement limitations:** these are simulated completion cycles for particular queries and synthetic metadata distributions, not physical UPMEM timings. Cycle metrics exclude host transfers. Simulator process wall time is measured separately and includes simulator overhead. No end-to-end hardware speedup or statistically representative workload result is claimed.

## Simulator validation and corrections

The project uses the Go implementation of [uPIMulator](https://github.com/VIA-Research/uPIMulator), pinned to revision `870d916334e9ff0b190f555f951a9ec3c4257781`.

During validation, several simulator issues were identified and addressed in reproducible local patches:

| Finding | Local correction |
| --- | --- |
| Incorrect XOR behavior affecting software float32 arithmetic | ALU correction with unit and DPU floating-point regression tests |
| WRAM configured as 128 KiB rather than physical UPMEM's 64 KiB | Correct capacity and enforce full WRAM/DMA access bounds |
| Fixed stack reservation for all 24 tasklet slots | Reserve 2 KiB only for active tasklets, preserving inactive CRT symbols |
| Ignored WRAM `.p2align` directives | Respect alignment and zero-fill padding in generated memory images |

See the [XOR patch](ann/metadata_upimulator_search/upimulator_patch/0001-fix-xor-alu.patch) and [resident simulator patches](ann/resident_upimulator_search/simulator_patches/). The resident installer also adds scoped per-DPU completion snapshots and output capture, records patch hashes and separates build caches. These corrections are tested in the Go simulator; they do not establish full hardware fidelity or imply upstream fixes.

## Repository experiments

| Component | Purpose |
| --- | --- |
| [Resident multi-DPU search](ann/resident_upimulator_search/README.md) | Current implementation: DPU metadata filtering, parallel exact search, memory and placement experiments |
| [CPU-filtered UPMEM SDK search](ann/metadata_dpu_search/README.md) | Functional-simulator baseline, with optional asynchronous CPU preparation / DPU execution |
| [CPU-filtered Go uPIMulator search](ann/metadata_upimulator_search/README.md) | Cycle-level baseline, one DPU/tasklet, up to 10,000 searched candidates and K=1–5 |
| [FAISS C++ baseline](ann/faiss_cpp/README.md) | CPU IVF-Flat and exact search with SIFT-small; no metadata filtering |
| [Shared metadata](ann/metadata/README.md) | Reproducible synthetic upload metadata and generic image metadata |
| [Partial-distance pruning](ann/PRUNING.md) | Earlier CPU-filtered kernels: optional exact squared-L2 early termination, tested against CPU results |
| [Execution statistics](ann/EXECUTION_STATISTICS.md) | Counter definitions, timing scopes, payload measurements and earlier experiments |

The earlier SDK asynchronous pipeline overlaps preparation of the next batch with current DPU execution while keeping transfers serialized; it is not implemented in the resident path. Partial-distance pruning experiments also belong to the earlier CPU-filtered search paths.

## Dataset and measurements

SIFT-small contains 10,000 base vectors, 100 queries and 128 float32 dimensions per vector. Dataset binaries are downloaded separately; see [dataset setup](ann/datasets/README.md).

The earlier baselines use reproducible shuffled upload dates. The resident experiment uses synthetic image metadata with repeated upload dates, file sizes and a tag mask. The project also preserves controlled metadata-skew experiments. Synthetic metadata does not represent real image upload behavior.

Reports distinguish:
- Maximum DPU completion cycles from per-DPU mean/minimum and load-balancing efficiency.
- Issued instructions and issued IPC from memory-controller cycles in a separate clock domain.
- MRAM read traffic from logical CPU–DPU payloads and derived DMA request counts.
- Linked WRAM footprint (including reserved stacks) from unmeasured peak runtime stack usage.
- Simulator process wall time from simulated DPU execution.

The CPU retains original-ID mappings. In the resident experiment, logical per-query input is 548 B per DPU and output is 72 B per DPU (80 B with metadata early stop), excluding optional diagnostics and the initial database preload.

## Quick start

The tested environment is Linux with UPMEM SDK 2023.1.0, Python 3 and a local Go uPIMulator checkout at the pinned revision. Follow the [cycle-level setup guide](ann/metadata_upimulator_search/README.md) for prerequisites and install the existing XOR correction before the resident integration.

From the repository root, with the simulator already configured:

```bash
./ann/datasets/download_siftsmall.sh
python3 ann/metadata/generate_upload_dates.py --check
test -f ann/metadata/image_metadata.csv || python3 ann/metadata/generate_image_metadata.py

sim=~/pim/upimulator/golang/uPIMulator
cd ann/resident_upimulator_search
./install.sh "$sim"
python3 run.py fixtures
python3 run.py early-stop-fixtures --timeout 150

python3 run.py sift --dpus 4 --partition contiguous --tasklets 8 \
  --buffer-mode reuse --metadata-early-stop --query-id 42 --k 5 \
  --min-date 2025-12-15 --min-size 512 --max-size 2048 \
  --all-tags outdoor,people
```

Adjust the simulator path for another installation. See the [resident experiment guide](ann/resident_upimulator_search/README.md) for tasklet fixtures, alternate buffer modes and comparison commands. Generated binaries, dataset archives and raw simulator logs remain outside Git.

## Research roadmap

Planned work:
- Metadata indexing and local sorting to reduce scanning; evaluate adaptive predicate ordering.
- RaBitQ-based compressed distance estimation with bitwise/integer DPU operations; evaluate recall, memory footprint and reranking costs.
- Advanced top-K selection and merging, including max-heaps and UpANNS-inspired approaches.
- Workload-aware placement and adaptive load balancing, including replication or redistribution only where justified by communication cost.
- Persistent multi-query residency and asynchronous scheduling/pipelining.
- Comparative evaluation against CPU exact and FAISS baselines, across larger datasets, selectivities and metadata distributions, with physical hardware validation if available.

## Supporting work

- [`upmem/`](upmem/) — earlier SDK architecture, DMA and parallel tasklet exercises.
- [`upimulator/`](upimulator/) — simulator microbenchmarks and earlier CPU/DPU workload-distribution experiments.

The metadata-aware vector search experiments in `ann/` are the current capstone focus.
