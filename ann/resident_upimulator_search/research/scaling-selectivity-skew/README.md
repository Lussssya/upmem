# Single-tasklet scaling, selectivity, and synthetic skew

The nine runs in [results.json](results.json) use commit `e3c731e`, one tasklet
per DPU, one query per process, SIFT-small (10,000 resident vectors), query 42,
and K=5. All results matched the independent CPU exact reference. These historical measurements use the original
128 KiB Go simulator with all 24 stack slots reserved.

## Strong scaling with three eligible vectors

Contiguous placement, upload date on or after 2025-12-15, file size
512–2,048 KiB inclusive, and both outdoor and people tags.

| DPUs | Eligible per DPU | Max completion cycles | Speedup | Parallel efficiency | Load balance |
|---:|---|---:|---:|---:|---:|
| 1 | 3 | 2,221,168 | 1.00× | 100.0% | 100.0% |
| 2 | 2, 1 | 1,315,269 | 1.69× | 84.4% | 84.5% |
| 4 | 1, 1, 1, 0 | 661,852 | 3.36× | 83.9% | 84.0% |
| 8 | 1, 0, 0, 1, 0, 1, 0, 0 | 532,857 | 4.17× | 52.1% | 52.3% |

Speedup is serial maximum completion cycles divided by the parallel maximum.
Parallel efficiency is speedup divided by DPU count. Load-balancing efficiency
is mean completion cycles divided by maximum completion cycles. Completion
snapshots use the first quiescent cycle on the common simulator timeline.

## Four-DPU placement comparison

The inclusive date-only cutoff 2025-12-25 selected 21 records in both date
distributions. The synthetic clustered variant assigns the original upload
dates in ascending order to consecutive original IDs, preserving the date
multiset, file sizes, tags, and vectors. It models controlled skew.

| Metadata and filter | Partition | Eligible per DPU | Max completion cycles | Load balance |
|---|---|---|---:|---:|
| Randomized, 3-match combined | Contiguous | 1, 1, 1, 0 | 661,852 | 84.0% |
| Randomized, 3-match combined | Round-robin | 0, 0, 2, 1 | 1,051,018 | 52.9% |
| Randomized, 21-match date | Contiguous | 5, 2, 6, 8 | 3,373,489 | 67.2% |
| Randomized, 21-match date | Round-robin | 4, 3, 6, 8 | 3,377,717 | 67.1% |
| Clustered, 21-match date | Contiguous | 0, 0, 0, 21 | 8,443,532 | 27.1% |
| Clustered, 21-match date | Round-robin | 5, 5, 5, 6 | 2,610,647 | 87.5% |

The 21-match randomized comparison was within 0.13% in maximum cycles.
For the clustered copy, round-robin reduced the maximum by 69.1%. The
three-match and 21-match cases differ in both selectivity and active columns.

## Reproduction

From `ann/resident_upimulator_search/` on a VM with the existing toolchain.
The measurement configuration was the original install at `e3c731e`; the
current WRAM-corrected installer runs the same workload under a different
memory configuration.

```bash
# Generate the seed-42 randomized metadata if the fixture is absent.
test -f ../metadata/image_metadata.csv || python3 ../metadata/generate_image_metadata.py
./install.sh ~/pim/upimulator/golang/uPIMulator
for d in 1 2 4 8; do
  python3 run.py sift --dpus "$d" --partition contiguous --query-id 42 --k 5 \
    --min-date 2025-12-15 --min-size 512 --max-size 2048 --all-tags outdoor,people --timeout 420
done
python3 run.py sift --dpus 4 --partition round-robin --query-id 42 --k 5 \
  --min-date 2025-12-15 --min-size 512 --max-size 2048 --all-tags outdoor,people --timeout 420
python3 run.py compare --dpus 4 --query-id 42 --k 5 --min-date 2025-12-25 --timeout 420
mkdir -p build
python3 - <<'PY'
import csv
with open('../metadata/image_metadata.csv', newline='') as source:
    reader = csv.DictReader(source)
    rows, fields = list(reader), reader.fieldnames
dates = sorted(int(row['upload_day']) for row in rows)
with open('build/image_metadata_clustered_dates.csv', 'w', newline='') as output:
    writer = csv.DictWriter(output, fieldnames=fields, lineterminator='\n')
    writer.writeheader()
    for row, day in zip(rows, dates):
        writer.writerow({**row, 'upload_day': day})
PY
python3 run.py compare --dpus 4 --query-id 42 --k 5 --min-date 2025-12-25 \
  --metadata build/image_metadata_clustered_dates.csv --timeout 420
```

The JSON keeps the original raw-artifact paths relative to the VM's
`build/targeted-scaling-selectivity-skew/`. Initial MRAM and WRAM transfer
sizes are logical payloads. Logic and memory-controller cycles, instructions,
and MRAM row-buffer bytes are simulator counters. Process wall time also
includes build or build reuse, host transfers, and readback. These single-query
simulations do not establish hardware speedup or general placement behavior.
