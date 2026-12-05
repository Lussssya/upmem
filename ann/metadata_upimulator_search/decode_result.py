#!/usr/bin/env python3
"""Decode actual uPIMulator output and independently verify SIFT squared L2."""

from __future__ import annotations

import argparse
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


def read_actual_output(path: Path) -> tuple[int, int, float]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) != 8:
        raise ValueError(f"expected exactly 8 output bytes, found {len(lines)}")
    values: list[int] = []
    for line in lines:
        value = int(line, 10)
        if not 0 <= value <= 255:
            raise ValueError(f"invalid output byte: {value}")
        values.append(value)
    result_id, distance_bits = struct.unpack("<II", bytes(values))
    distance = struct.unpack("<f", struct.pack("<I", distance_bits))[0]
    return result_id, distance_bits, distance


def squared_l2(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    distance = f32(0.0)
    for left_value, right_value in zip(left, right, strict=True):
        difference = f32(left_value - right_value)
        product = f32(difference * difference)
        distance = f32(distance + product)
    return distance


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actual-output", type=Path, required=True)
    parser.add_argument("--dataset-dir", type=Path, required=True)
    parser.add_argument("--query-id", type=int, required=True)
    parser.add_argument("--minimum-day", type=int, required=True)
    parser.add_argument("--candidate-limit", type=int, choices=(1, 2), required=True)
    args = parser.parse_args()

    base = read_fvecs(args.dataset_dir / "siftsmall_base.fvecs")
    queries = read_fvecs(args.dataset_dir / "siftsmall_query.fvecs")
    if not 0 <= args.query_id < len(queries):
        raise ValueError("query ID is out of range")

    candidate_ids = [
        vector_id
        for vector_id in range(len(base))
        if vector_id >= args.minimum_day
    ][: args.candidate_limit]
    if not candidate_ids:
        raise ValueError("metadata filter selected no candidates")

    reference = [
        (squared_l2(queries[args.query_id], base[vector_id]), vector_id)
        for vector_id in candidate_ids
    ]
    reference.sort(key=lambda item: (item[0], item[1]))
    expected_distance, expected_id = reference[0]
    expected_bits = struct.unpack("<I", struct.pack("<f", expected_distance))[0]

    actual_id, actual_bits, actual_distance = read_actual_output(args.actual_output)
    tolerance = ABS_TOLERANCE + REL_TOLERANCE * abs(expected_distance)
    passed = actual_id == expected_id and abs(actual_distance - expected_distance) <= tolerance

    print(f"Metadata-eligible original IDs: {candidate_ids}")
    print(
        f"DPU result: id={actual_id} squared_l2={actual_distance:.4f} "
        f"bits=0x{actual_bits:08x}"
    )
    print(
        f"CPU reference: id={expected_id} squared_l2={expected_distance:.4f} "
        f"bits=0x{expected_bits:08x}"
    )
    print(f"Distance tolerance: {ABS_TOLERANCE} + {REL_TOLERANCE} * abs(reference)")
    print(f"Correctness: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
