# Resident ANN buffer modes and metadata early stop

[results.json](results.json) consolidates 12 measurements for SIFT-small
(10,000 vectors), synthetic seed-42 metadata, query 42, K=5, four DPUs, and
contiguous partitioning. All runs matched the independent CPU reference.
The Go simulator is revision `870d916334e9ff0b190f555f951a9ec3c4257781`
with 64 KiB WRAM, active stacks, the XOR correction, and WRAM alignment.
The JSON records the installed binary and patch hashes.

## Buffer strategies with early stop disabled

| Filter | Mode | Tasklets | Linked WRAM per DPU (B) | Max completion cycles |
|---|---|---:|---:|---:|
| Date-only | Separate | 8 | 34,736 | 1,230,836 |
| Date-only | Reuse | 8 | 22,568 | 1,287,248 |
| Date-only | Partial | 8 | 30,760 | 1,252,447 |
| Date-only | Reuse | 16 | 43,752 | 1,278,118 |
| Date-only | Partial | 16 | 60,136 | 1,245,529 |
| Combined | Separate | 8 | 34,728 | 473,387 |
| Combined | Reuse | 8 | 22,576 | 621,503 |
| Combined | Partial | 8 | 30,768 | 494,079 |
| Combined | Reuse | 16 | 43,752 | 598,647 |
| Combined | Partial | 16 | 60,136 | 483,979 |

The date-only filter selects 21 records on or after 2025-12-25. The combined
filter selects three records on or after 2025-12-15, with sizes from 512
through 2,048 KiB and both outdoor and people tags. Separate, full reuse,
and partial use 2,048, 528, and 1,552 private buffer/bitmap bytes per tasklet,
respectively. The separate layout exceeds 64 KiB at 16 tasklets.

## Full reuse with the combined filter

| Tasklets | Early stop | Date / size / tag DMA (B) | Reads skipped | Blocks terminated | MRAM read (B) | Max cycles | Issued instructions | Linked WRAM per DPU (B) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 8 | Off | 40,000 / 40,000 / 40,000 | 0 | 0 | 121,536 | 621,503 | 686,797 | 22,576 |
| 8 | On | 40,000 / 19,960 / 9,160 | 129 | 93 | 70,656 | 537,086 | 382,202 | 22,640 |
| 16 | Off | 40,000 / 40,000 / 40,000 | 0 | 0 | 121,536 | 598,647 | 697,726 | 43,752 |
| 16 | On | 40,000 / 18,776 / 8,936 | 191 | 125 | 69,248 | 534,160 | 388,332 | 43,888 |

All four comparisons retained 1,536 vector DMA bytes. Early stop reduced
maximum cycles by 13.6% at eight tasklets and 10.8% at sixteen, and MRAM
read bytes by 41.9% and 43.0%, respectively. The disabled reports have
identical simulator, inputs, and compiled main instructions.

The device counts a terminated block when an enabled column leaves its bitmap
empty and the tasklet bypasses the candidate scan. This includes an empty
bitmap after the last or only enabled column. The skipped-read count covers
only enabled metadata columns still pending. ALL and ANY share the tag DMA
and finish together before the emptiness check. The per-column request counts
in JSON are derived from the independently checked block schedule. The kernel
reports DMA bytes and the simulator separately reports MRAM row-buffer bytes.

Maximum completion cycles are the largest first-quiescent DPU snapshot.
Global issued IPC divides summed instructions by summed per-DPU completion
cycles. Linked WRAM includes active stack reservations and alignment. The
early-stop builds append two words to each DPU result and compile the checks
and counters out of disabled builds. The experiments cover one query at
each setting. They do not measure peak stack usage or physical hardware speed.

## Reproduce

Run from `ann/resident_upimulator_search/` on the VM:

```bash
test -f ../metadata/image_metadata.csv || python3 ../metadata/generate_image_metadata.py
./install.sh ~/pim/upimulator/golang/uPIMulator
python3 run.py early-stop-fixtures --timeout 150

common=(--dpus 4 --partition contiguous --query-id 42 --k 5 --timeout 240)
for pair in separate:8 reuse:8 reuse:16 partial:8 partial:16; do
  mode=(--buffer-mode "${pair%:*}" --tasklets "${pair#*:}")
  python3 run.py sift "${common[@]}" "${mode[@]}" --min-date 2025-12-25
  python3 run.py sift "${common[@]}" "${mode[@]}" --min-date 2025-12-15 \
    --min-size 512 --max-size 2048 --all-tags outdoor,people
done
for t in 8 16; do
  python3 run.py sift "${common[@]}" --buffer-mode reuse --tasklets "$t" \
    --metadata-early-stop --min-date 2025-12-15 --min-size 512 --max-size 2048 \
    --all-tags outdoor,people
done
```

Raw report paths in the JSON are relative to the experiment directory on the
VM. Datasets, raw logs, and binaries are excluded from the research archive.
