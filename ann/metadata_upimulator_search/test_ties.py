#!/usr/bin/env python3
"""Run the actual two-candidate DPU on a temporary equal-distance SIFT fixture."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from decode_result import read_upload_days
from test_statistics import verify_run


def main():
    root = Path(sys.argv[1]).resolve()
    source = Path(__file__).resolve().parent
    dataset = source.parent / "datasets/siftsmall"
    days = read_upload_days(source.parent / "metadata/upload_dates.csv", 10000)
    ids = [i for i, day in enumerate(days) if day >= 9998][:2]
    with tempfile.TemporaryDirectory(prefix="sift-position-tie-") as temporary:
        fixture = Path(temporary)
        base = bytearray((dataset / "siftsmall_base.fvecs").read_bytes())
        # Duplicate just the second qualifying vector. Original files stay untouched.
        base[ids[1]*516+4:(ids[1]+1)*516] = base[ids[0]*516+4:(ids[0]+1)*516]
        (fixture / "siftsmall_base.fvecs").write_bytes(base)
        shutil.copy2(dataset / "siftsmall_query.fvecs", fixture)
        environment = dict(os.environ, SIFT_DATASET_DIR=str(fixture))
        completed = subprocess.run([str(root / "run_sift_metadata_search.sh"),
            "--query-id", "42", "--min-date", "2027-05-17", "--candidates", "2"],
            env=environment, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        print(completed.stdout)
        completed.check_returncode()
        report = Path(next(line.split(": ", 1)[1] for line in completed.stdout.splitlines()
                           if line.startswith("Statistics JSON: ")))
        verify_run(report)
        result = json.loads(report.read_text())["search"]
        assert result["actual_position"] == 0 and result["actual_id"] == min(ids)
        assert result["actual_bits"] == result["expected_bits"]
        print("Cycle-level packed-position tie test: PASS")


if __name__ == "__main__":
    main()
