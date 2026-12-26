#!/usr/bin/env python3
"""Run and independently verify one-query resident Go uPIMulator searches."""

import argparse
import csv
import json
import os
import struct
import subprocess
import sys
import tempfile
from time import perf_counter
from dataclasses import dataclass
from datetime import date
from heapq import merge
from itertools import islice
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "metadata"))
from generate_image_metadata import TAGS

BENCHMARK = "SIFT_RESIDENT_SEARCH"
DIMENSIONS = 128
VECTOR = struct.Struct("<128f")
FVEC = struct.Struct("<I512s")
QUERY_CONFIG = struct.Struct("<8I")
PARTITION_CONFIG = struct.Struct("<I")
DPU_COUNTS = (1, 2, 4, 8)
PARTITIONS = ("contiguous", "round-robin")
OUTPUT = struct.Struct("<7I5f6I")
UINT32_MAX = (1 << 32) - 1
FLT_MAX = struct.unpack("<f", bytes.fromhex("ffff7f7f"))[0]
EPOCH = date(2000, 1, 1)


@dataclass(frozen=True)
class Filters:
    day: tuple = (None, None)
    size: tuple = (None, None)
    all_tags: int = 0
    any_tags: int = 0

    def config(self, k):
        day_active = any(value is not None for value in self.day)
        size_active = any(value is not None for value in self.size)
        flags = (day_active | (size_active << 1) |
                 (bool(self.all_tags) << 2) | (bool(self.any_tags) << 3))
        day_min, day_max = checked_bounds(self.day)
        size_min, size_max = checked_bounds(self.size)
        return QUERY_CONFIG.pack(k, flags, day_min, day_max, size_min,
                                 size_max, self.all_tags, self.any_tags)

    def accepts(self, day, size, mask):
        for value, (minimum, maximum) in ((day, self.day), (size, self.size)):
            if minimum is not None and value < minimum:
                return False
            if maximum is not None and value > maximum:
                return False
        return ((mask & self.all_tags) == self.all_tags and
                (self.any_tags == 0 or bool(mask & self.any_tags)))


def checked_bounds(bounds):
    minimum, maximum = bounds
    minimum = 0 if minimum is None else minimum
    maximum = UINT32_MAX if maximum is None else maximum
    if not 0 <= minimum <= maximum <= UINT32_MAX:
        raise ValueError(f"invalid inclusive range {bounds}")
    return minimum, maximum


def load_fvecs(path):
    vectors = []
    for dimensions, vector in FVEC.iter_unpack(path.read_bytes()):
        if dimensions != DIMENSIONS:
            raise ValueError(f"{path} must contain 128-dimensional vectors")
        vectors.append(vector)
    return vectors


def load_sift(dataset, metadata_path, query_id):
    base = load_fvecs(dataset / "siftsmall_base.fvecs")
    queries = load_fvecs(dataset / "siftsmall_query.fvecs")
    with metadata_path.open(newline="") as source:
        reader = csv.reader(source)
        if next(reader) != ["base_id", "upload_day", "file_size_kib", "tags_mask"]:
            raise ValueError("unexpected image metadata CSV header")
        metadata = [tuple(map(int, row)) for row in reader]
    if len(base) != 10_000 or len(metadata) != len(base):
        raise ValueError("expected 10,000 SIFT-small base vectors and metadata rows")
    if not 0 <= query_id < len(queries):
        raise ValueError("query ID is out of range")
    return base, metadata, queries[query_id]


def partitions(count, dpus, strategy):
    if strategy == "round-robin":
        return [range(dpu, count, dpus) for dpu in range(dpus)]
    width, remainder = divmod(count, dpus)
    return [
        range(dpu * width + min(dpu, remainder),
              (dpu + 1) * width + min(dpu + 1, remainder))
        for dpu in range(dpus)
    ]


def pack_database(vectors, metadata):
    count = len(metadata)
    padding = bytes(4 * (count % 2))
    columns = [
        struct.pack(f"<{count}I", *(row[field] for row in metadata)) + padding
        for field in (1, 2, 3)
    ]
    return b"".join([*columns, *vectors])


def f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def reference_neighbors(vectors, metadata, query, filters):
    """Scan the original inputs, round each arithmetic operation, and sort."""
    q = VECTOR.unpack(query)
    neighbors = []
    for position, (_, day, size, mask) in enumerate(metadata):
        if filters.accepts(day, size, mask):
            distance = 0.0
            for left, right in zip(q, VECTOR.unpack(vectors[position])):
                delta = f32(left - right)
                distance = f32(distance + f32(delta * delta))
            neighbors.append((distance, position))
    return sorted(neighbors)


def reference_output(vectors, metadata, query, filters, k):
    neighbors = reference_neighbors(vectors, metadata, query, filters)
    eligible = len(neighbors)
    top = neighbors[:k]
    distances = [distance for distance, _ in top] + [FLT_MAX] * (5 - len(top))
    positions = [position for _, position in top] + [UINT32_MAX] * (5 - len(top))
    column_bytes = 4 * ((len(metadata) + 1) & ~1)
    return OUTPUT.pack(
        len(top), 0, *positions, *distances, len(metadata), eligible,
        column_bytes if filters.day != (None, None) else 0,
        column_bytes if filters.size != (None, None) else 0,
        column_bytes if filters.all_tags or filters.any_tags else 0,
        eligible * VECTOR.size,
    )


def stage_build(simulator, root):
    # Each DPU count gets a private build directory shared by runs in this suite.
    if root.exists():
        return
    for directory, names in (
        ("benchmark", ("CMakeLists.txt",)),
        ("sdk", ("CMakeLists.txt", "misc", "stdlib", "syslib")),
    ):
        target = root / directory
        target.mkdir(parents=True)
        for name in names:
            (target / name).symlink_to(simulator / directory / name)
        (target / "original_build.py").symlink_to(simulator / directory / "build.py")
        (target / "build.py").symlink_to(HERE / "reuse_build.py")
    (root / "benchmark" / BENCHMARK).symlink_to(HERE / "benchmark")


def read_counters(path):
    return {
        key: int(value) for key, value in
        (line.rsplit(": ", 1) for line in path.read_text().splitlines())
    }


def decode_dpu(folder, dpu, ids, expected, raw):
    actual = (folder / f"dpu-{dpu}" / "actual.bin").read_bytes()
    if actual != expected:
        raise RuntimeError(f"DPU {dpu}: expected {expected.hex()}, got {actual.hex()}")
    count, _, *values = OUTPUT.unpack(actual)
    positions, distances = values[:5], values[5:10]
    tag = f"[0_0_{dpu}]"
    report = {
        "dpu": dpu, "stored_vectors": len(ids),
        **dict(zip(("examined", "eligible", "day_dma_bytes", "size_dma_bytes",
                    "tag_dma_bytes", "vector_dma_bytes"), values[10:])),
        "logic_cycles": raw[f"DPU0-0-{dpu}_completion_logic_cycles"],
        "issued_instructions": raw[f"Logic{tag}_num_instructions"],
        "memory_controller_cycles": raw[f"DPU0-0-{dpu}_completion_memory_cycles"],
        "mram_read_bytes": raw.get(f"RowBuffer{tag}_read_bytes", 0),
        "lockstep_logic_cycles": raw[f"Logic{tag}_logic_cycle"],
        "lockstep_memory_cycles": raw[f"MemoryController{tag}_memory_cycle"],
        "neighbors": [
            {"position": position, "base_id": ids[position], "squared_l2": distance}
            for position, distance in zip(positions[:count], distances[:count])
        ],
    }
    dma = sum(report[field] for field in (
        "day_dma_bytes", "size_dma_bytes", "tag_dma_bytes", "vector_dma_bytes"
    ))
    if report["mram_read_bytes"] != dma:
        raise RuntimeError(f"DPU {dpu}: instrumented DMA differs from simulated MRAM reads")
    if not (0 < report["logic_cycles"] <= report["lockstep_logic_cycles"]
            and 0 < report["memory_controller_cycles"] <= report["lockstep_memory_cycles"]):
        raise RuntimeError(f"DPU {dpu}: invalid completion cycle counters")
    return report


def merge_neighbors(per_dpu, k):
    local_rankings = [
        [(neighbor["squared_l2"], neighbor["base_id"]) for neighbor in entry["neighbors"]]
        for entry in per_dpu
    ]
    return list(islice(merge(*local_rankings), k))


def run_case(simulator, artifacts, name, vectors, metadata, query, filters, k,
             expected_eligible=None, *, dpus=1, strategy="contiguous", timeout=300):
    folder = artifacts / name
    folder.mkdir()
    if not 1 <= len(vectors) <= 10_000 or [row[0] for row in metadata] != list(range(len(vectors))):
        raise ValueError("expected 1–10,000 vectors with metadata in original ID order")
    query_payload = filters.config(k) + query
    (folder / "query.bin").write_bytes(query_payload)

    ids_per_dpu = partitions(len(vectors), dpus, strategy)
    reference_outputs = []
    database_bytes = 0
    for dpu, ids in enumerate(ids_per_dpu):
        local = folder / f"dpu-{dpu}"
        local.mkdir()
        local_vectors = [vectors[i] for i in ids]
        local_metadata = [metadata[i] for i in ids]
        database = pack_database(local_vectors, local_metadata)
        (local / "database.bin").write_bytes(database)
        (local / "count.bin").write_bytes(PARTITION_CONFIG.pack(len(ids)))
        database_bytes += len(database)

        # The simulator compares its reads to this separate reference stream.
        expected = reference_output(local_vectors, local_metadata, query, filters, k)
        reference_outputs.append(expected)
        (local / "expected.bin").write_bytes(expected)

    root = artifacts / f"simulator-{dpus}"
    stage_build(simulator, root)
    env = dict(os.environ, UPIMULATOR_RESIDENT_INPUT=str(folder),
               UPIMULATOR_RESIDENT_OUTPUT_DIR=str(folder))
    executable = simulator / "build" / "resident-uPIMulator"
    if not executable.is_file():
        raise ValueError("run install.sh before run.py")
    sdk_path = Path(os.environ.get("UPMEM_SDK_DIR", Path.home() / "pim/upmem-sdk"))
    command = [
        "bash", "-c",
        'if ! command -v dpu-upmem-dpurte-clang >/dev/null; then '
        'source "$1" simulator >/dev/null || exit; fi; shift; exec "$@"',
        "resident", str(sdk_path / "upmem_env.sh"), str(executable),
        "--root_dirpath", str(root), "--bin_dirpath", str(folder),
        "--benchmark", BENCHMARK, "--num_simulation_threads", "2",
        "--num_channels", "1", "--num_ranks_per_channel", "1",
        "--num_dpus_per_rank", str(dpus), "--num_tasklets", "1",
    ]
    log = folder / "simulator.log"
    print(f"{name}: running in {folder}", flush=True)
    start = perf_counter()
    with log.open("w") as output:
        try:
            status = subprocess.run(command, env=env, stdout=output, stderr=subprocess.STDOUT,
                                    timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(f"{name}: timed out after {timeout}s. See {log}") from error
    wall_seconds = perf_counter() - start
    if status.returncode:
        raise RuntimeError(f"{name}: simulator exited {status.returncode}. See {log}")

    counters = read_counters(folder / "log.txt")
    per_dpu = [
        decode_dpu(folder, dpu, ids, expected, counters)
        for dpu, (ids, expected) in enumerate(zip(ids_per_dpu, reference_outputs))
    ]
    merged = merge_neighbors(per_dpu, k)
    eligible = sum(entry["eligible"] for entry in per_dpu)
    reference = reference_neighbors(vectors, metadata, query, filters)
    if merged != reference[:k] or eligible != len(reference):
        raise RuntimeError(f"{name}: global top-K or eligible count differs from the CPU reference")
    if expected_eligible is not None and eligible != expected_eligible:
        raise RuntimeError(f"{name}: expected {expected_eligible} eligible, got {eligible}")
    cycles = [entry["logic_cycles"] for entry in per_dpu]
    lockstep = {entry["lockstep_logic_cycles"] for entry in per_dpu}
    if lockstep != {max(cycles)}:
        raise RuntimeError(f"{name}: DPU counters do not share a common launch-to-completion timeline")

    report = {
        "dpu_count": dpus, "partition": strategy, "k": k, "filters": vars(filters),
        "simulator_process_wall_seconds": wall_seconds,
        "logical_host_payload_bytes": {
            "initial_database": database_bytes,
            "query": dpus * (len(query_payload) + PARTITION_CONFIG.size),
            "output": dpus * OUTPUT.size,
        },
        "global": {
            "eligible": eligible,
            "max_logic_cycles": max(cycles), "mean_logic_cycles": sum(cycles) / dpus,
            "min_logic_cycles": min(cycles),
            "issued_instructions": sum(entry["issued_instructions"] for entry in per_dpu),
            "load_balancing_efficiency": sum(cycles) / (dpus * max(cycles)),
        },
        "per_dpu": per_dpu,
        "neighbors": [{"base_id": base_id, "squared_l2": distance} for distance, base_id in merged],
    }
    (folder / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"{name}: PASS, {eligible} eligible, neighbors {report['neighbors']}", flush=True)
    return report


def run_fixtures(simulator, artifacts, timeout):
    vectors = [VECTOR.pack(10, *([0] * 127))] * 131
    metadata = [(i, 99, 99, 0) for i in range(len(vectors))]
    for i, day, size, tags, coordinate in (
        (0, 10, 100, 1, 2), (1, 20, 200, 2, -2), (2, 15, 150, 3, 1),
        (128, 15, 200, 3, -1), (130, 20, 100, 0, 3),
    ):
        vectors[i] = VECTOR.pack(coordinate, *([0] * 127))
        metadata[i] = (i, day, size, tags)
    query = bytes(VECTOR.size)
    for name, filters, k, eligible, dpus, strategy in (
        ("date", Filters(day=(10, 20)), 5, 5, 1, "contiguous"),
        ("size", Filters(size=(100, 200)), 2, 5, 2, "contiguous"),
        ("single-tag", Filters(all_tags=1), 1, 3, 2, "round-robin"),
        ("tag-and", Filters(all_tags=3), 5, 2, 4, "contiguous"),
        ("tag-or", Filters(any_tags=3), 3, 4, 4, "round-robin"),
        ("combined", Filters(day=(15, 20), size=(200, 200), all_tags=2, any_tags=1),
         5, 1, 4, "round-robin"),
        ("zero", Filters(size=(201, None)), 5, 0, 4, "contiguous"),
    ):
        run_case(simulator, artifacts, name, vectors, metadata, query, filters, k,
                 eligible, dpus=dpus, strategy=strategy, timeout=timeout)
    run_case(simulator, artifacts, "disabled", vectors[:5], metadata[:5],
             query, Filters(), 4, 5, dpus=8, strategy="contiguous", timeout=timeout)


def tag_mask(names):
    mask = 0
    for name in names.split(","):
        if name not in TAGS:
            raise argparse.ArgumentTypeError(f"unknown image tag: {name}")
        mask |= 1 << TAGS[name][0]
    return mask


def upload_day(value):
    return (date.fromisoformat(value) - EPOCH).days


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("fixtures", "sift", "compare"))
    parser.add_argument("--simulator", type=Path, default=Path.home() / "pim/upimulator/golang/uPIMulator")
    parser.add_argument("--dataset", type=Path, default=HERE.parent / "datasets/siftsmall")
    parser.add_argument("--metadata", type=Path, default=HERE.parent / "metadata/image_metadata.csv")
    parser.add_argument("--dpus", type=int, choices=DPU_COUNTS,
                        help="default: 1 for sift, 4 for compare")
    parser.add_argument("--partition", choices=PARTITIONS, default="contiguous",
                        help="strategy for sift mode")
    parser.add_argument("--timeout", type=int, default=300, metavar="SECONDS")
    parser.add_argument("--query-id", type=int, default=42)
    parser.add_argument("--k", type=int, choices=range(1, 6), default=5)
    parser.add_argument("--min-date", type=upload_day, metavar="YYYY-MM-DD")
    parser.add_argument("--max-date", type=upload_day, metavar="YYYY-MM-DD")
    parser.add_argument("--min-size", type=int)
    parser.add_argument("--max-size", type=int)
    parser.add_argument("--all-tags", type=tag_mask, default=0, metavar="TAG[,TAG...]")
    parser.add_argument("--any-tags", type=tag_mask, default=0, metavar="TAG[,TAG...]")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    simulator = args.simulator.resolve()
    results = HERE / "build"
    results.mkdir(exist_ok=True)
    artifacts = Path(tempfile.mkdtemp(prefix=f"{args.mode}-", dir=results))
    if args.mode == "fixtures":
        run_fixtures(simulator, artifacts, args.timeout)
    else:
        filters = Filters((args.min_date, args.max_date), (args.min_size, args.max_size),
                          args.all_tags, args.any_tags)
        vectors, metadata, query = load_sift(args.dataset, args.metadata, args.query_id)
        strategies = PARTITIONS if args.mode == "compare" else (args.partition,)
        dpus = args.dpus or (4 if args.mode == "compare" else 1)
        reports = {}
        for strategy in strategies:
            reports[strategy] = run_case(
                simulator, artifacts, strategy, vectors, metadata, query, filters, args.k,
                dpus=dpus, strategy=strategy, timeout=args.timeout,
            )
        if args.mode == "compare":
            if reports["contiguous"]["neighbors"] != reports["round-robin"]["neighbors"]:
                raise RuntimeError("partition strategies returned different global results")
            (artifacts / "comparison.json").write_text(json.dumps(reports, indent=2) + "\n")


if __name__ == "__main__":
    main()
