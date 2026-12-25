#!/usr/bin/env python3
"""Verify printed functional-DPU results from original fvecs and shared metadata."""

import argparse
import csv
import re
import struct
import sys
from datetime import date
from pathlib import Path


def f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def read_fvecs(path):
    data = path.read_bytes()
    record_bytes = 4 * 129
    if len(data) % record_bytes:
        raise ValueError(f"truncated fvecs file: {path}")
    rows = []
    for offset in range(0, len(data), record_bytes):
        if struct.unpack_from("<I", data, offset)[0] != 128:
            raise ValueError(f"expected 128 dimensions: {path}")
        rows.append(struct.unpack_from("<128f", data, offset + 4))
    return rows


def squared_l2(query, vector):
    distance = f32(0)
    for left, right in zip(query, vector, strict=True):
        difference = f32(left - right)
        distance = f32(distance + f32(difference * difference))
    return distance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stats-file", type=Path, required=True)
    parser.add_argument("--dataset-dir", type=Path, required=True)
    args = parser.parse_args()
    output = sys.stdin.read()
    query_id = int(re.search(r"^Query ID: (\d+)$", output, re.M)[1])
    k = int(re.search(r"^K: (\d+)$", output, re.M)[1])
    threshold = re.search(r"^Filter: upload_date >= (\S+)$", output, re.M)[1]
    minimum_day = (date.fromisoformat(threshold) - date(2000, 1, 1)).days
    metadata_file = Path(__file__).resolve().parent.parent / "metadata/upload_dates.csv"
    with metadata_file.open(encoding="ascii", newline="") as source:
        eligible = [int(row["base_id"]) for row in csv.DictReader(source)
                    if int(row["day_from_2000"]) >= minimum_day]
    count = int(re.search(r"^Eligible candidates: (\d+)$", output, re.M)[1])
    if count != len(eligible):
        raise ValueError("filtered candidate count differs from CSV reference")
    base = read_fvecs(args.dataset_dir / "siftsmall_base.fvecs")
    query = read_fvecs(args.dataset_dir / "siftsmall_query.fvecs")[query_id]
    expected = sorted((squared_l2(query, base[i]), i) for i in eligible)[:k]
    dpu_table = output.split("DPU neighbors:\n", 1)[1].split("CPU reference neighbors:", 1)[0]
    actual = re.findall(r"rank (\d+): id=(\d+), squared_l2=([0-9.eE+-]+)", dpu_table)
    if len(actual) != len(expected):
        raise ValueError("DPU result count differs from independent reference")
    for rank, ((distance, base_id), (actual_rank, actual_id, actual_distance)) in enumerate(zip(expected, actual), 1):
        if int(actual_rank) != rank or int(actual_id) != base_id:
            raise ValueError(f"DPU original ID/ranking mismatch at rank {rank}")
        if abs(float(actual_distance) - distance) > 1e-3 + 1e-6 * abs(distance):
            raise ValueError(f"DPU distance mismatch at rank {rank}")
    pipeline = "execution_mode: asynchronous_pipeline" in output
    if not pipeline:
        position_table = output.split("DPU packed positions:\n", 1)[1].split("DPU neighbors:", 1)[0]
        positions = re.findall(r"rank (\d+): position=(\d+), squared_l2=([0-9.eE+-]+)", position_table)
        if len(positions) != len(expected):
            raise ValueError("DPU packed-position result count mismatch")
        for rank, ((distance, base_id), (actual_rank, position, actual_distance)) in enumerate(zip(expected, positions), 1):
            position = int(position)
            if not 0 <= position < len(eligible):
                raise ValueError("DPU returned an out-of-range packed position")
            if int(actual_rank) != rank or eligible[position] != base_id:
                raise ValueError("DPU packed position maps to an incorrect original ID")
            if abs(float(actual_distance) - distance) > 1e-3 + 1e-6 * abs(distance):
                raise ValueError("DPU packed-position distance mismatch")
    with args.stats_file.open(newline="") as source:
        records = list(csv.DictReader(source))
    metrics = {row["metric"]: row for row in records}
    if len(metrics) != len(records) or any(not row["source"] for row in records):
        raise ValueError("statistics require unique names and metric sources")
    def number(name):
        return float(metrics[name]["value"])
    stages = ["dataset_loading", "metadata_loading", "metadata_filtering",
              "candidate_vector_packing", "cpu_exact_search", "dpu_allocation_and_load",
              "host_to_dpu_transfer", "dpu_launch_execution", "dpu_to_host_transfer",
              "cpu_result_verification", "dpu_release", "host_position_mapping"]
    if pipeline:
        stages.remove("dpu_launch_execution")
        stages += ["dpu_launch_submission", "synchronization_wait", "batch_position_mapping", "global_topk_merge"]
    if any(number(name) < 0 for name in stages):
        raise ValueError("negative wall-clock duration")
    if number("total_execution") + 0.001 < sum(number(name) for name in stages):
        raise ValueError("total execution is smaller than its measured stages")
    output_bytes = 56 if number("pruning_counters") else 48
    checks = {"query_id": query_id, "k": k, "eligible_candidates": count,
              "searched_candidates": count, "config_bytes": 8, "query_bytes": 512,
              "candidate_vector_bytes": count * 512, "original_id_bytes": 0, "host_original_id_mapping_bytes": count * 8,
              "host_to_dpu_bytes": 520 + count * 512, "dpu_to_host_bytes": output_bytes}
    if pipeline:
        size = int(number("batch_size"))
        batches = (count + size - 1) // size
        checks.update({"config_bytes": 8*batches, "host_to_dpu_bytes": 512 + 8*batches + count*512,
                       "dpu_to_host_bytes": output_bytes*batches, "batch_count": batches,
                       "synchronization_count": batches, "dpu_allocation_count": 1, "dpu_program_load_count": 1})
    if any(number(name) != expected for name, expected in checks.items()):
        raise ValueError("statistics context or payload disagrees with independent reference")
    if metrics["correctness"]["value"] != "PASS":
        raise ValueError("statistics correctness must match the validated DPU result")
    if metrics["host_cpu_cycles"]["value"] == "N/A" and not metrics["host_cpu_cycles_status"]["value"]:
        raise ValueError("unavailable hardware cycles require a reason")
    print("Independent Python CSV/fvecs reference and statistics: PASS")


if __name__ == "__main__":
    main()
