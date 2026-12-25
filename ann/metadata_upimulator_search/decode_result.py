#!/usr/bin/env python3
"""Decode actual uPIMulator output and independently verify SIFT squared L2."""

from __future__ import annotations

import argparse
import csv
import json
import struct
from pathlib import Path


DIMENSIONS = 128
ABS_TOLERANCE = 1.0e-3
REL_TOLERANCE = 1.0e-6


def f32(value: float) -> float:
    return struct.unpack("<f", struct.pack("<f", value))[0]


def read_fvecs(path: Path) -> list[tuple[float, ...]]:
    data = path.read_bytes()
    if len(data) < 4:
        raise ValueError(f"empty or truncated fvecs file: {path}")
    dimensions = struct.unpack_from("<I", data)[0]
    if dimensions != DIMENSIONS:
        raise ValueError(f"{path} has dimension {dimensions}, expected {DIMENSIONS}")
    record_bytes = 4 * (dimensions + 1)
    if len(data) % record_bytes:
        raise ValueError(f"malformed fvecs file: {path}")

    vectors: list[tuple[float, ...]] = []
    for offset in range(0, len(data), record_bytes):
        row_dimensions = struct.unpack_from("<I", data, offset)[0]
        if row_dimensions != dimensions:
            raise ValueError(f"inconsistent dimension at byte offset {offset}")
        vectors.append(struct.unpack_from(f"<{dimensions}f", data, offset + 4))
    return vectors


def read_upload_days(path: Path, vector_count: int) -> list[int]:
    if vector_count != 10_000:
        raise ValueError("shared metadata requires 10000 SIFT-small base vectors")
    with path.open(encoding="ascii", newline="") as source:
        reader = csv.reader(source)
        if next(reader, None) != ["base_id", "day_from_2000"]:
            raise ValueError("invalid shared metadata CSV header")
        rows = list(reader)
    if len(rows) != vector_count or any(len(row) != 2 for row in rows):
        raise ValueError("metadata requires exactly 10000 ID,day records")
    ids = [int(row[0]) for row in rows]
    days = [int(row[1]) for row in rows]
    if ids != list(range(vector_count)) or sorted(days) != list(range(vector_count)):
        raise ValueError("metadata must contain ascending IDs and unique days in 0..9999")
    return days


def read_actual_output(path: Path) -> tuple[int, int, float]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) not in (8, 16):
        raise ValueError(f"expected 8 performance or 16 diagnostic bytes, found {len(lines)}")
    values: list[int] = []
    for line in lines:
        value = int(line, 10)
        if not 0 <= value <= 255:
            raise ValueError(f"invalid output byte: {value}")
        values.append(value)
    result_position, distance_bits = struct.unpack("<II", bytes(values[:8]))
    distance = struct.unpack("<f", struct.pack("<I", distance_bits))[0]
    return result_position, distance_bits, distance


def original_id_for_position(position: int, candidate_ids: list[int]) -> int:
    if not 0 <= position < len(candidate_ids):
        raise ValueError(f"DPU packed position {position} is outside [0, {len(candidate_ids)})")
    return candidate_ids[position]


def squared_l2(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    distance = f32(0.0)
    for left_value, right_value in zip(left, right, strict=True):
        difference = f32(left_value - right_value)
        product = f32(difference * difference)
        distance = f32(distance + product)
    return distance


def diagnostic_counts(query, vectors, interval):
    if interval == 0:
        return 0, len(vectors) * DIMENSIONS
    best = f32(3.4028234663852886e38)
    pruned, dimensions = 0, 0
    for candidate, vector in enumerate(vectors):
        distance = f32(0)
        stopped = False
        for block in range(0, DIMENSIONS, interval):
            for dimension in range(block, block + interval):
                difference = f32(query[dimension] - vector[dimension])
                distance = f32(distance + f32(difference * difference))
            dimensions += interval
            if block + interval < DIMENSIONS and candidate > 0 and distance > best:
                pruned += 1
                stopped = True
                break
        if not stopped and distance < best:
            best = distance
    return pruned, dimensions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prune-interval", type=int, choices=(0,1,4,8,16,32), default=0)
    parser.add_argument("--prune-counters", type=int, choices=(0,1), default=0)
    parser.add_argument("--result-json", type=Path)
    parser.add_argument("--actual-output", type=Path, required=True)
    parser.add_argument("--dataset-dir", type=Path, required=True)
    parser.add_argument("--metadata-file", type=Path, required=True)
    parser.add_argument("--query-id", type=int, required=True)
    parser.add_argument("--minimum-day", type=int, required=True)
    parser.add_argument("--candidate-limit", type=int, choices=(1, 2), required=True)
    args = parser.parse_args()

    base = read_fvecs(args.dataset_dir / "siftsmall_base.fvecs")
    queries = read_fvecs(args.dataset_dir / "siftsmall_query.fvecs")
    if not 0 <= args.query_id < len(queries):
        raise ValueError("query ID is out of range")

    upload_days = read_upload_days(args.metadata_file, len(base))
    eligible_ids = [
        vector_id
        for vector_id in range(len(base))
        if upload_days[vector_id] >= args.minimum_day
    ]
    candidate_ids = eligible_ids[: args.candidate_limit]
    if not candidate_ids:
        raise ValueError("metadata filter selected no candidates")

    reference = [
        (squared_l2(queries[args.query_id], base[vector_id]), vector_id)
        for vector_id in candidate_ids
    ]
    reference.sort(key=lambda item: (item[0], item[1]))
    expected_distance, expected_id = reference[0]
    expected_position = candidate_ids.index(expected_id)
    expected_bits = struct.unpack("<I", struct.pack("<f", expected_distance))[0]

    output_bytes = bytes(int(line) for line in args.actual_output.read_text().splitlines())
    if len(output_bytes) != 8 + 8 * args.prune_counters:
        raise ValueError("output size does not match the selected instrumentation build")
    pruned, dimensions = None, None
    if args.prune_counters:
        pruned, dimensions = struct.unpack_from("<II", output_bytes, 8)
        expected_counts = diagnostic_counts(queries[args.query_id], [base[i] for i in candidate_ids], args.prune_interval)
        if (pruned, dimensions) != expected_counts:
            raise ValueError(f"DPU diagnostic counts {(pruned, dimensions)} != independent counts {expected_counts}")
    actual_position, actual_bits, actual_distance = read_actual_output(args.actual_output)
    actual_id = original_id_for_position(actual_position, candidate_ids)
    tolerance = ABS_TOLERANCE + REL_TOLERANCE * abs(expected_distance)
    passed = actual_position == expected_position and actual_id == expected_id and abs(actual_distance - expected_distance) <= tolerance

    print(f"Pruning interval={args.prune_interval} counters={args.prune_counters} pruned={pruned if pruned is not None else 'N/A'} dimensions={dimensions if dimensions is not None else 'N/A'}")
    print(f"Metadata-eligible original IDs: {candidate_ids}")
    print(
        f"DPU result: position={actual_position} id={actual_id} squared_l2={actual_distance:.4f} "
        f"bits=0x{actual_bits:08x}"
    )
    print(
        f"CPU reference: position={expected_position} id={expected_id} squared_l2={expected_distance:.4f} "
        f"bits=0x{expected_bits:08x}"
    )
    print(f"Distance tolerance: {ABS_TOLERANCE} + {REL_TOLERANCE} * abs(reference)")
    print(f"Correctness: {'PASS' if passed else 'FAIL'}")
    if args.result_json:
        args.result_json.write_text(json.dumps({
            "pruning": {"interval": args.prune_interval, "instrumented": bool(args.prune_counters),
                        "pruned_candidates": pruned, "dimensions_evaluated": dimensions,
                        "source": "DPU output diagnostic counters; null when compiled out"},
            "correctness": "PASS" if passed else "FAIL",
            "dataset": str(args.dataset_dir.resolve()),
            "base_vectors": len(base), "query_vectors": len(queries),
            "dimensions": DIMENSIONS, "query_id": args.query_id,
            "minimum_day": args.minimum_day,
            "eligible_count": len(eligible_ids),
            "candidate_limit": args.candidate_limit,
            "searched_count": len(candidate_ids), "selected_ids": candidate_ids,
            "k": 1, "dpus": 1, "tasklets": 1,
            "output_semantics": "packed candidate position and float32 squared-L2 bits",
            "actual_position": actual_position, "expected_position": expected_position,
            "actual_id": actual_id, "actual_distance": actual_distance,
            "actual_bits": actual_bits, "expected_id": expected_id,
            "expected_distance": expected_distance, "expected_bits": expected_bits,
        }, indent=2) + "\n")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
