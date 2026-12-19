# Shared synthetic upload dates

`upload_dates.csv` is the single source of synthetic upload metadata for both
SIFT-small experiments. Keep this generated file in version control alongside
its generator; it is outside `ann/datasets/` and is not ignored by Git.
No runtime generation or additional Python packages are required.

The CSV header is `base_id,day_from_2000`. Its 10,000 data rows are in ascending
original-ID order, from 0 to 9999. The second column is a permutation of every
integer from 0 through 9999, interpreted as days after 2000-01-01. Thus dates
still span 2000-01-01 through 2027-05-18, each exactly once. IDs and vectors do
not move; only dates are reassigned. Filtering remains `day >= minimum_day`.

Regenerate and check from the repository root with Python 3 (standard library):

```bash
python3 ann/metadata/generate_upload_dates.py
python3 ann/metadata/generate_upload_dates.py --check
python3 ann/metadata/test_metadata.py
```

The generator creates `list(range(10000))`, shuffles it using
`random.Random(42).shuffle(days)`, then writes `ID,days[ID]` with ASCII encoding
and LF newlines. The checked-in CSV is authoritative, so C++ and Go need no
matching RNG implementations. Regeneration was verified with Python 3.12;
`--check` detects any different output from another Python version.

## How each implementation reads it

- C++: `generate_upload_metadata()` loads and validates this CSV instead of
  assigning `day = ID`. The Makefile embeds its absolute source-tree path, so
  running the compiled binary from another directory still works. Rebuild if
  the checkout moves. `UploadMetadata` and `FilteredCandidates` are retained;
  filtering retains the original IDs and the separately timed
  `pack_candidate_vectors()` packs `base.row(record.base_id)` in the same order.
- Go: `install.sh` copies this file byte for byte to the simulator root as
  `sift_upload_dates.csv`. The runner sets `UPIMULATOR_METADATA_CSV` to that
  path. `readSiftUploadDays()` returns dates indexed by original ID; the adapter
  scans base IDs in ascending order, checks the actual date, and takes the
  first one or two eligible vectors. Rerun installation after regeneration.
- Python: the same runner passes the installed CSV path to `decode_result.py`
  through `--metadata-file`. Its independent loader reads actual dates before
  selecting candidates and recomputing float32 squared L2 from the SIFT files.

Each loader validates the header, ascending IDs, 10,000 records, and unique
in-range dates. These experiments require the complete 10,000-vector base.
The CSV is loaded at runtime; a missing or invalid file produces an error.

## Expected examples and counts

| Original ID | Day | Upload date |
|---:|---:|---|
| 0 | 3771 | 2010-04-29 |
| 1 | 6672 | 2018-04-08 |
| 2 | 7261 | 2019-11-18 |
| 2383 | 9998 | 2027-05-17 |
| 7573 | 9999 | 2027-05-18 |

| Minimum date (inclusive) | Eligible count | First eligible original IDs |
|---|---:|---|
| 2027-05-01 | 18 | 1265, 1329, 1840, 2325, 2383, 3070, 3285, 4005 |
| 2026-01-01 | 503 | 112, 155, 160, 164, 173, 188, 213, 244 |
| 2027-05-19 | 0 | none |
| 2027-05-17 | 2 | 2383, 7573 |

Counts come from scanning the CSV, not from ID ranges. The permutation keeps
counts unchanged while selecting scattered original IDs. It remains synthetic
metadata and does not model real upload history or other correlations.

## Tests and review order

Both simulator regression scripts run `test_metadata.py` first. It checks the
ID and date permutations, byte-for-byte seed-42 reproduction, date endpoints,
nonidentity mapping, threshold counts, and gaps between eligible IDs.
The functional suite additionally runs `verify_result.py` against each DPU
result. That verifier reads the CSV and original `.fvecs` directly, recomputes
float32 squared L2, and checks result count, original IDs, ranking, and distance.
The cycle-level verifier continues to decode actual DPU output independently.

For a line-by-line review, start with `generated_csv()`, then
`generate_upload_metadata()`, `filter_by_minimum_date()` and
`pack_candidate_vectors()` in the C++ source,
then `readSiftUploadDays()` and the selection loop in Go `Init()`, and finally
Python `read_upload_days()` and its candidate-selection comprehension. No DPU
kernel or distance algorithm changes are needed for the new metadata.

## Validation in the Linux VM (2026-12-19)

- `python3 ann/metadata/test_metadata.py`: both metadata tests passed; separate
  generator `--check` processes also matched the CSV byte for byte.
- `make -C ann/metadata_dpu_search test`: all five functional cases passed the
  C++ and independent Python checks. Counts were 18, 503, 0, 2, and 18.
- `ann/metadata_upimulator_search/test_cycle_level.sh
  /home/vboxuser/pim/upimulator/golang/uPIMulator`: float diagnostic (10 cases),
  one-candidate ANN, and two-candidate ANN all passed.

For query 42 with minimum date 2027-05-17:

| Candidates | Selected IDs | Top-1 ID | Squared L2 | Logic cycles | Instructions |
|---:|---|---:|---:|---:|---:|
| 1 | 2383 | 2383 | 346803 | 383420 | 34786 |
| 2 | 2383, 7573 | 7573 | 153624 | 773278 | 70194 |

The DPU and CPU float32 result bits matched exactly in both cycle-level runs.
An independent byte comparison also confirmed all 1544 MRAM input bytes in the
two-candidate run: original float32 query 42, original SIFT vectors 2383 and
7573, and their original uint32 IDs. Cycle and instruction counters were
present and positive. These are simulator counters, not hardware measurements.

The installed CSV matched SHA-256
`3d042d4f4372baf782f0be0451ceaa6001f40deb6e92d378817196ae272a1dc4`.
Both ANN kernels and the saved XOR patch retained their original hashes.
Every tracked file in the separate uPIMulator checkout retained its pre-install
hash, preserving the XOR implementation and other local simulator changes.
The existing CMake compiler-identification/ABI-probe and unused-variable
messages appeared during the supported builds; compilation and regressions
completed successfully without compatibility changes.
