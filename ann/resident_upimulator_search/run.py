#!/usr/bin/env python3
"""Run and independently verify one-query resident Go uPIMulator searches."""

import argparse
import csv
import hashlib
import json
import os
import re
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
TASKLET_COUNTS = (1, 2, 4, 8, 16)
DMA_BYTES_PER_TASKLET = {"separate": 2048, "reuse": 512, "partial": 1536}
BUFFER_MODES = tuple(DMA_BYTES_PER_TASKLET)
TASKLET_STATS = struct.Struct("<8I")
TASKLET_FIELDS = (
    "assigned", "examined", "eligible", "distance_computations",
    "day_dma_bytes", "size_dma_bytes", "tag_dma_bytes", "vector_dma_bytes",
)
PARTITIONS = ("contiguous", "round-robin")
OUTPUT = struct.Struct("<7I5f6I")
EARLY_STOP_STATS = struct.Struct("<2I")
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


def reference_output(vectors, metadata, query, filters, k, metadata_bytes):
    neighbors = reference_neighbors(vectors, metadata, query, filters)
    eligible = len(neighbors)
    top = neighbors[:k]
    distances = [distance for distance, _ in top] + [FLT_MAX] * (5 - len(top))
    positions = [position for _, position in top] + [UINT32_MAX] * (5 - len(top))
    return OUTPUT.pack(
        len(top), 0, *positions, *distances, len(metadata), eligible,
        *metadata_bytes, eligible * VECTOR.size,
    )


def tasklet_ranges(count, tasklets):
    # Tile the partition in DMA-aligned pairs before distributing it.
    boundaries = [min(count, 2 * shard.start) for shard in
                  partitions((count + 1) // 2, tasklets, "contiguous")]
    return [range(start, end) for start, end in zip(boundaries, boundaries[1:] + [count])]


def reference_metadata_traffic(metadata, filters, tasklets, early_stop):
    # Model the reads with filtered row lists, independently of the device bitmap.
    stages = (
        Filters(day=filters.day) if filters.day != (None, None) else None,
        Filters(size=filters.size) if filters.size != (None, None) else None,
        Filters(all_tags=filters.all_tags, any_tags=filters.any_tags)
        if filters.all_tags or filters.any_tags else None,
    )
    active = [(column, stage) for column, stage in enumerate(stages) if stage is not None]
    traffic = []
    for ids in tasklet_ranges(len(metadata), tasklets):
        metadata_bytes, reads = [0] * 3, [0] * 3
        skipped = terminated = 0
        for start in range(ids.start, ids.stop, 128):
            rows = metadata[start:min(ids.stop, start + 128)]
            size = 4 * ((len(rows) + 1) & ~1)
            for step, (column, stage) in enumerate(active):
                metadata_bytes[column] += size
                reads[column] += 1
                if early_stop:
                    rows = [row for row in rows if stage.accepts(*row[1:])]
                    if not rows:
                        skipped += len(active) - step - 1
                        terminated += 1
                        break
        traffic.append((metadata_bytes, reads, skipped, terminated))
    return traffic


def reference_tasklets(metadata, filters, tasklets, traffic):
    output = bytearray()
    for ids, (metadata_bytes, _, _, _) in zip(tasklet_ranges(len(metadata), tasklets), traffic):
        eligible = sum(filters.accepts(*metadata[i][1:]) for i in ids)
        output.extend(TASKLET_STATS.pack(
            len(ids), len(ids), eligible, eligible, *metadata_bytes,
            eligible * VECTOR.size,
        ))
    return bytes(output)


def check_tasklet_build(root, tasklets):
    for component in ("benchmark", "sdk"):
        cache = root / component / "build/CMakeCache.txt"
        counts = [line.split("=", 1)[1] for line in cache.read_text().splitlines()
                  if line.startswith("NR_TASKLETS:")]
        if counts != [str(tasklets)]:
            raise RuntimeError(f"{component} was not compiled for {tasklets} tasklets")


def simulator_configuration(simulator):
    build = simulator / "build"
    manifest = build / "resident-simulator.json"
    if not manifest.is_file():
        raise RuntimeError("run install.sh to install the WRAM patches and build the simulator")
    config = json.loads(manifest.read_text())
    binary = build / "resident-uPIMulator"
    if hashlib.sha256(binary.read_bytes()).hexdigest() != config["simulator_binary_sha256"]:
        raise RuntimeError("resident simulator differs from its manifest; rerun install.sh")
    return config


class WramLinkError(RuntimeError):
    """The linker rejected a program larger than the configured WRAM."""


def wram_usage(folder, tasklets, config, buffer_mode):
    values = read_counters(folder / "values.txt")
    if values["NR_TASKLETS"] != tasklets:
        raise RuntimeError("simulator link tasklet count does not match the requested count")
    base, capacity = config["wram_base_address"], config["wram_capacity_bytes"]
    total = values["__sys_heap_pointer_reset"] - base
    stacks = sum(value for key, value in values.items() if key.startswith("STACK_SIZE_TASKLET_"))
    data = values["__sys_stack_thread_0"] - base
    if not 0 < data + stacks <= total <= capacity:
        raise RuntimeError("invalid linked WRAM layout")
    if stacks != tasklets * config["stack_bytes_per_active_tasklet"]:
        raise RuntimeError("linked stack reservation differs from the active-tasklet policy")
    return {
        "linked_bytes": total, "capacity_bytes": capacity, "remaining_bytes": capacity - total,
        "static_data_bytes": data, "reserved_stack_bytes": stacks,
        "non_stack_linked_bytes": total - stacks,
        "runtime_alignment_and_cache_bytes": total - data - stacks,
        "dma_buffer_bytes": DMA_BYTES_PER_TASKLET[buffer_mode] * tasklets,
        "bitmap_bytes": (16 if buffer_mode != "separate" else 0) * tasklets,
        "stack_high_water_bytes": None,
    }


def stage_build(simulator, root):
    # Each DPU/tasklet/diagnostic configuration gets an isolated build directory.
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


def check_dma_layout(folder, config, tasklets, buffer_mode, partitions):
    addresses = read_counters(folder / "addresses.txt")
    values = read_counters(folder / "values.txt")
    static_end = values["__sys_stack_thread_0"]
    wram_base = config["wram_base_address"]
    if buffer_mode != "separate":
        symbol = {"reuse": "scratch_buffers", "partial": "partial_buffers"}[buffer_mode]
        dma_symbols = {symbol: DMA_BYTES_PER_TASKLET[buffer_mode] * tasklets}
        bitmap_symbols = {"eligibility_maps": 16 * tasklets}
    elif tasklets == 1:
        dma_symbols = dict.fromkeys(("days", "sizes", "tags", "vector"), 512)
        bitmap_symbols = {}
    else:
        dma_symbols = {"buffers": 2048 * tasklets}
        bitmap_symbols = {}
    all_layout_symbols = {
        "buffers", "days", "sizes", "tags", "vector", "scratch_buffers",
        "partial_buffers", "eligibility_maps",
    }
    forbidden = all_layout_symbols - dma_symbols.keys() - bitmap_symbols.keys()
    assembly = (folder / "main.S").read_text(errors="replace")
    if forbidden.intersection(addresses):
        raise RuntimeError("the binary linked incompatible DMA buffer layouts")
    for symbol, size in {**dma_symbols, **bitmap_symbols}.items():
        found = re.search(r"^\s*\.size\s+" + symbol + r",\s*(\d+)\s*$", assembly, re.M)
        if not found or int(found.group(1)) != size:
            raise RuntimeError(f"unexpected compiled allocation size for {symbol}")
        start = addresses[symbol]
        alignment = 8 if symbol in dma_symbols else 4
        if start % alignment or not wram_base <= start <= static_end - size:
            raise RuntimeError(f"invalid linked WRAM allocation for {symbol}: {start:#x}, {size} B")

    mram_start = values["__sys_used_mram_end"]
    mram_end = (512 + 64 * 1024) * 1024
    for ids in partitions:
        count = len(ids)
        column_size = 4 * ((count + 1) & ~1)
        vector_start = mram_start + 3 * column_size
        if (mram_start % 8 or vector_start % 8 or
                not 512 * 1024 <= mram_start <= vector_start <= mram_end - count * VECTOR.size):
            raise RuntimeError("invalid linked MRAM database range")
        for records in tasklet_ranges(count, tasklets):
            for start in range(records.start, records.stop, 128):
                length = min(128, records.stop - start)
                size = 4 * ((length + 1) & ~1)
                if start * 4 % 8 or not 8 <= size <= 512 or start * 4 + size > column_size:
                    raise RuntimeError("invalid metadata DMA block")
    return {"wram_dma_addresses": {symbol: addresses[symbol] for symbol in dma_symbols},
            "mram_heap_address": mram_start}


def decode_dpu(folder, dpu, ids, expected, raw, tasklets, wram, early_stop):
    actual = (folder / f"dpu-{dpu}" / "actual.bin").read_bytes()
    if actual != expected:
        raise RuntimeError(f"DPU {dpu}: expected {expected.hex()}, got {actual.hex()}")
    count, _, *values = OUTPUT.unpack_from(actual)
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
    diagnostics_offset = OUTPUT.size
    skipped = terminated = 0
    if early_stop:
        skipped, terminated = EARLY_STOP_STATS.unpack_from(actual, diagnostics_offset)
        diagnostics_offset += EARLY_STOP_STATS.size
    report["metadata_column_reads_skipped"] = skipped
    report["metadata_blocks_terminated_early"] = terminated
    report["tasklet_count"] = tasklets
    report["wram"] = wram
    report["scheduler_raw_lockstep"] = {
        key: value for key, value in raw.items()
        if key.startswith(f"ThreadScheduler{tag}_") or key.startswith(f"Logic{tag}_active_tasklets_")
    }
    report["issued_ipc"] = report["issued_instructions"] / report["logic_cycles"]
    if tasklets == 1:
        tasklet_values = [(
            len(ids), report["examined"], report["eligible"], report["eligible"],
            report["day_dma_bytes"], report["size_dma_bytes"],
            report["tag_dma_bytes"], report["vector_dma_bytes"],
        )]
        stats_source = "single-tasklet DPU counters"
    elif len(actual) > diagnostics_offset:
        tasklet_values = list(TASKLET_STATS.iter_unpack(actual[diagnostics_offset:]))
        stats_source = "DPU tasklet diagnostics"
    else:
        tasklet_values = [(len(records), *(None,) * 7)
                          for records in tasklet_ranges(len(ids), tasklets)]
        stats_source = "assignment only (diagnostics disabled)"
    report["tasklet_stats_source"] = stats_source
    report["tasklets"] = [
        {"tasklet": i, **dict(zip(TASKLET_FIELDS, values)), "completion_cycles": None}
        for i, values in enumerate(tasklet_values)
    ]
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
             expected_eligible=None, *, dpus=1, strategy="contiguous", timeout=300,
             tasklets=1, diagnostics=False, buffer_mode="separate", early_stop=False):
    if tasklets not in TASKLET_COUNTS:
        raise ValueError("unsupported tasklet count")
    diagnostics = diagnostics and tasklets > 1
    if buffer_mode not in BUFFER_MODES:
        raise ValueError("unsupported DMA buffer mode")
    if early_stop and buffer_mode != "reuse":
        raise ValueError("metadata early stop requires the reuse buffer mode")
    config = simulator_configuration(simulator)
    folder = artifacts / name
    folder.mkdir()
    if not 1 <= len(vectors) <= 10_000 or [row[0] for row in metadata] != list(range(len(vectors))):
        raise ValueError("expected 1–10,000 vectors with metadata in original ID order")
    query_payload = filters.config(k) + query
    (folder / "query.bin").write_bytes(query_payload)

    ids_per_dpu = partitions(len(vectors), dpus, strategy)
    reference_outputs = []
    requests = []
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
        traffic = reference_metadata_traffic(local_metadata, filters, tasklets, early_stop)
        metadata_bytes = [sum(column) for column in zip(*(item[0] for item in traffic))]
        requests.append([sum(column) for column in zip(*(item[1] for item in traffic))])
        expected = reference_output(local_vectors, local_metadata, query, filters, k, metadata_bytes)
        if early_stop:
            expected += EARLY_STOP_STATS.pack(
                sum(item[2] for item in traffic), sum(item[3] for item in traffic),
            )
        if diagnostics:
            expected += reference_tasklets(local_metadata, filters, tasklets, traffic)
        reference_outputs.append(expected)
        (local / "expected.bin").write_bytes(expected)

    fingerprint = config["simulator_binary_sha256"][:16]
    flavor = "diagnostic" if diagnostics else "perf"
    root = artifacts / f"simulator-{fingerprint}-{dpus}d-{tasklets}t-{flavor}-{buffer_mode}"
    if early_stop:
        root = root.with_name(root.name + "-early-stop")
    stage_build(simulator, root)
    env = dict(os.environ, UPIMULATOR_RESIDENT_INPUT=str(folder),
               UPIMULATOR_RESIDENT_OUTPUT_DIR=str(folder),
               RESIDENT_TASKLET_DIAGNOSTICS=str(int(diagnostics)),
               RESIDENT_BUFFER_MODE=buffer_mode,
               RESIDENT_METADATA_EARLY_STOP=str(int(early_stop)))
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
        "--num_dpus_per_rank", str(dpus), "--num_tasklets", str(tasklets),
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
        overflow = re.search(r"linked WRAM requires (\d+) bytes, capacity is (\d+) bytes",
                             log.read_text())
        if overflow:
            required, capacity = map(int, overflow.groups())
            stacks = tasklets * config["stack_bytes_per_active_tasklet"]
            rejected = {
                "dpu_count": dpus, "tasklet_count": tasklets, "partition": strategy,
                "filters": vars(filters), "k": k, "tasklet_diagnostics": diagnostics,
                "buffer_mode": buffer_mode, "metadata_early_stop": early_stop,
                "status": "wram_link_rejected", "cpu_reference_correct": None,
                "simulator_configuration": config,
                "simulator_process_wall_seconds": wall_seconds,
                "wram": {
                    "required_bytes": required, "capacity_bytes": capacity,
                    "reserved_stack_bytes": stacks, "non_stack_linked_bytes": required - stacks,
                    "remaining_bytes": capacity - required, "stack_high_water_bytes": None,
                },
            }
            (folder / "report.json").write_text(json.dumps(rejected, indent=2) + "\n")
            raise WramLinkError(f"{name}: {overflow.group()}. See {log}")
        raise RuntimeError(f"{name}: simulator exited {status.returncode}. See {log}")

    check_tasklet_build(root, tasklets)
    counters = read_counters(folder / "log.txt")
    wram = wram_usage(folder, tasklets, config, buffer_mode)
    alignment = check_dma_layout(folder, config, tasklets, buffer_mode, ids_per_dpu)
    per_dpu = [
        decode_dpu(folder, dpu, ids, expected, counters, tasklets, wram, early_stop)
        for dpu, (ids, expected) in enumerate(zip(ids_per_dpu, reference_outputs))
    ]
    for entry, (day, size, tags) in zip(per_dpu, requests):
        entry["kernel_dma_requests_derived"] = {
            "day": day, "size": size, "tags": tags, "vector": entry["eligible"],
        }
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
        "dpu_count": dpus, "tasklet_count": tasklets, "partition": strategy,
        "k": k, "filters": vars(filters), "tasklet_diagnostics": diagnostics,
        "cpu_reference_correct": True, "simulator_configuration": config,
        "buffer_mode": buffer_mode, "metadata_early_stop": early_stop, "dma_alignment": alignment,
        "simulator_process_wall_seconds": wall_seconds,
        "logical_host_payload_bytes": {
            "initial_database": database_bytes,
            "query": dpus * (len(query_payload) + PARTITION_CONFIG.size),
            "output": sum(map(len, reference_outputs)),
        },
        "global": {
            "eligible": eligible,
            "max_logic_cycles": max(cycles), "mean_logic_cycles": sum(cycles) / dpus,
            "min_logic_cycles": min(cycles),
            "issued_instructions": sum(entry["issued_instructions"] for entry in per_dpu),
            "load_balancing_efficiency": sum(cycles) / (dpus * max(cycles)),
            "completion_weighted_issued_ipc": (
                sum(entry["issued_instructions"] for entry in per_dpu) / sum(cycles)
            ),
            "mram_read_bytes": sum(entry["mram_read_bytes"] for entry in per_dpu),
            "metadata_column_reads_skipped": sum(d["metadata_column_reads_skipped"] for d in per_dpu),
            "metadata_blocks_terminated_early": sum(d["metadata_blocks_terminated_early"] for d in per_dpu),
            "wram_linked_bytes_per_dpu": wram["linked_bytes"],
        },
        "per_dpu": per_dpu,
        "neighbors": [{"base_id": base_id, "squared_l2": distance} for distance, base_id in merged],
    }
    (folder / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"{name}: PASS, {eligible} eligible, neighbors {report['neighbors']}", flush=True)
    return report


def run_fixtures(simulator, artifacts, timeout, buffer_mode, early_stop):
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
                 eligible, dpus=dpus, strategy=strategy, timeout=timeout, buffer_mode=buffer_mode, early_stop=early_stop)
    run_case(simulator, artifacts, "disabled", vectors[:5], metadata[:5],
             query, Filters(), 4, 5, dpus=8, strategy="contiguous", timeout=timeout, buffer_mode=buffer_mode, early_stop=early_stop)


def run_tasklet_fixtures(simulator, artifacts, timeout, buffer_mode, early_stop):
    vectors = [VECTOR.pack(2, *([0] * 127))] * 263
    good = {0, 2, 130, 133, 260, 261}
    metadata = [(i, 20, 200, 3) if i in good else (i, 99, 99, 0)
                for i in range(len(vectors))]
    query = bytes(VECTOR.size)
    combined = Filters(day=(20, 20), size=(100, 200), all_tags=2, any_tags=1)
    for name, dpus, tasklets, strategy, count, filters, eligible in (
        ("single-baseline", 1, 1, "contiguous", 263, combined, 6),
        ("unaligned-tail", 1, 2, "contiguous", 263, combined, 6),
        ("cross-dpu-ties", 2, 4, "round-robin", 263, combined, 6),
        ("more-tasklets-than-records", 2, 8, "contiguous", 3, combined, 2),
        ("empty-dpu-and-no-matches", 2, 16, "contiguous", 1, Filters(size=(300, None)), 0),
    ):
        try:
            run_case(simulator, artifacts, name, vectors[:count], metadata[:count], query,
                     filters, 5, eligible, dpus=dpus, strategy=strategy, timeout=timeout,
                     tasklets=tasklets, diagnostics=True, buffer_mode=buffer_mode, early_stop=early_stop)
        except WramLinkError as error:
            if tasklets != 16 or buffer_mode != "separate":
                raise
            print(f"{error} (fixture could not execute)", flush=True)

    if buffer_mode != "separate":
        # Date rejects the full block, but both remaining active columns are read.
        run_case(simulator, artifacts, "empty-bitmap-all-columns", vectors[:131],
                 metadata[:131], query,
                 Filters(day=(1, 1), size=(100, 200), all_tags=2, any_tags=1),
                 5, 0, tasklets=16, diagnostics=True, buffer_mode=buffer_mode,
                 timeout=timeout, early_stop=early_stop)
        run_case(simulator, artifacts, f"{buffer_mode}-16-nonempty", vectors, metadata, query,
                 combined, 5, 6, dpus=2, tasklets=16, strategy="round-robin",
                 diagnostics=True, buffer_mode=buffer_mode, timeout=timeout, early_stop=early_stop)


def run_early_stop_fixtures(simulator, artifacts, timeout):
    # Two tasklets cover ranges of 132 and 131 rows (four blocks altogether).
    passing = {0, 2, 130, 133, 260, 261}
    metadata = [(i, 20, 200, 3) if i in passing else (i, 1, 1, 0)
                for i in range(263)]
    # These records pass date and size but fail one of the two tag groups.
    metadata[17] = (17, 20, 200, 1)
    metadata[143] = (143, 20, 200, 2)
    vectors = [VECTOR.pack(2, *([0] * 127))] * len(metadata)
    query = bytes(VECTOR.size)
    for name, count, tasklets, filters, eligible, skipped, terminated in (
        ("date-rejects", 263, 2, Filters(day=(30, None), size=(1, None), all_tags=1), 0, 8, 4),
        ("size-rejects", 263, 2, Filters(day=(1, None), size=(300, None), all_tags=1), 0, 4, 4),
        ("some-remain", 263, 2, Filters(day=(20, 20), size=(200, 200),
                                       all_tags=2, any_tags=1), 6, 0, 0),
        ("tags-reject", 263, 2, Filters(day=(1, None), size=(1, None),
                                       all_tags=2, any_tags=4), 0, 0, 4),
        ("single-filter", 5, 1, Filters(size=(300, None)), 0, 0, 1),
        ("no-filters", 5, 1, Filters(), 5, 0, 0),
    ):
        report = run_case(simulator, artifacts, name, vectors[:count], metadata[:count],
                          query, filters, 5, eligible, tasklets=tasklets, buffer_mode="reuse",
                          early_stop=True, diagnostics=True, timeout=timeout)
        global_stats = report["global"]
        if (global_stats["metadata_column_reads_skipped"],
            global_stats["metadata_blocks_terminated_early"]) != (skipped, terminated):
            raise RuntimeError(f"{name}: unexpected early-stop counters")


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
    parser.add_argument("mode", choices=("fixtures", "tasklet-fixtures", "early-stop-fixtures", "sift", "compare"))
    parser.add_argument("--simulator", type=Path, default=Path.home() / "pim/upimulator/golang/uPIMulator")
    parser.add_argument("--dataset", type=Path, default=HERE.parent / "datasets/siftsmall")
    parser.add_argument("--metadata", type=Path, default=HERE.parent / "metadata/image_metadata.csv")
    parser.add_argument("--dpus", type=int, choices=DPU_COUNTS,
                        help="default: 1 for sift, 4 for compare")
    parser.add_argument("--tasklets", type=int, choices=TASKLET_COUNTS, default=1)
    parser.add_argument("--tasklet-diagnostics", action="store_true")
    parser.add_argument("--buffer-mode", choices=BUFFER_MODES, default="separate")
    parser.add_argument("--metadata-early-stop", action="store_true",
                        help="stop reading metadata after an empty bitmap (reuse only)")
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
    if args.metadata_early_stop and args.buffer_mode != "reuse":
        parser.error("--metadata-early-stop requires --buffer-mode reuse")
    simulator = args.simulator.resolve()
    results = HERE / "build"
    results.mkdir(exist_ok=True)
    artifacts = Path(tempfile.mkdtemp(prefix=f"{args.mode}-", dir=results))
    if args.mode == "fixtures":
        run_fixtures(simulator, artifacts, args.timeout, args.buffer_mode, args.metadata_early_stop)
    elif args.mode == "tasklet-fixtures":
        run_tasklet_fixtures(simulator, artifacts, args.timeout, args.buffer_mode, args.metadata_early_stop)
    elif args.mode == "early-stop-fixtures":
        run_early_stop_fixtures(simulator, artifacts, args.timeout)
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
                tasklets=args.tasklets, diagnostics=args.tasklet_diagnostics, buffer_mode=args.buffer_mode,
                early_stop=args.metadata_early_stop,
            )
        if args.mode == "compare":
            if reports["contiguous"]["neighbors"] != reports["round-robin"]["neighbors"]:
                raise RuntimeError("partition strategies returned different global results")
            (artifacts / "comparison.json").write_text(json.dumps(reports, indent=2) + "\n")


if __name__ == "__main__":
    main()
