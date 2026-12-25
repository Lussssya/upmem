#!/usr/bin/env python3
"""Compare synchronous and asynchronous SIFT runs, including independent verification."""
import csv
import json
import os
import re
import subprocess
from pathlib import Path


def main():
    directory = Path(__file__).resolve().parent
    output_dir = directory / "build/pipeline_validation"
    output_dir.mkdir(parents=True, exist_ok=True)
    host = Path(os.environ.get("METADATA_SEARCH_HOST", str(directory / "build/metadata_dpu_search")))
    dataset = directory.parent / "datasets/siftsmall"
    env = dict(os.environ, UPMEM_HOME=os.environ.get("UPMEM_HOME", "/home/vboxuser/pim/upmem-sdk"), UPMEM_PROFILE_BASE="backend=simulator")
    records = []
    for query, threshold, k in [(0,"2027-05-01",5), (17,"2026-01-01",5),
                                (0,"2027-05-19",5), (42,"2027-05-17",5), (99,"2027-05-01",3)]:
        baseline = None
        for batch in [0, 1, 7, 128, 10000]:
            name = f"q{query}-{threshold}-b{batch}"
            csv_path = output_dir / (name + ".csv")
            command = [str(host), "--dataset-dir", str(dataset), "--query-id", str(query),
                       "--min-date", threshold, "--k", str(k), "--stats-file", str(csv_path)]
            if batch: command += ["--pipeline", "--batch-size", str(batch)]
            run = subprocess.run(command, env=env, text=True, capture_output=True)
            (output_dir / (name + ".log")).write_text(run.stdout + run.stderr)
            if run.returncode: raise RuntimeError(run.stderr)
            subprocess.run(["python3", str(directory / "verify_result.py"), "--dataset-dir", str(dataset),
                            "--stats-file", str(csv_path)], input=run.stdout, env=env, text=True, check=True)
            table = run.stdout.split("DPU neighbors:\n", 1)[1].split("CPU reference neighbors:", 1)[0]
            neighbors = re.findall(r"rank (\d+): id=(\d+), squared_l2=([0-9.]+)", table)
            if baseline is None: baseline = neighbors
            assert neighbors == baseline, "pipeline changed global ranking/IDs/distances"
            metrics = {row["metric"]:row["value"] for row in csv.DictReader(csv_path.open())}
            records.append({"query":query,"filter_date":threshold,"batch_size":batch,"metrics":metrics})
            print(name, "PASS", "total_ms=" + metrics["total_execution"])
    for invalid in ["0", "10001", "-1"]:
        run = subprocess.run([str(host), "--pipeline", "--batch-size", invalid], env=env, capture_output=True)
        assert run.returncode != 0
    (output_dir / "summary.json").write_text(json.dumps(records, indent=2) + "\n")
    print("Pipeline regression: PASS (5 synchronous + 20 asynchronous runs, invalid batch sizes)")


if __name__ == "__main__":
    main()
