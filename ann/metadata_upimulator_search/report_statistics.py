#!/usr/bin/env python3
"""Report existing Go uPIMulator counters with their actual source semantics."""

import argparse
import hashlib
import json
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path

# raw key, unit, domain, source function, meaning
COUNTERS = [
    ("Logic_logic_cycle", "cycles", "DPU logic", "logic/logic.go:Logic.Cycle", "One increment per logic Cycle call; includes SDK/runtime execution"),
    ("Logic_num_instructions", "issued instructions", "DPU logic", "logic/logic.go:Logic.ServiceThreadScheduler", "Increment after scheduling/pipeline insertion; DMA completion is later; not retirement"),
    ("ThreadScheduler_breakdown_run", "scheduling calls", "DPU logic", "logic/thread_scheduler.go:ThreadScheduler.Schedule", "A runnable thread was selected"),
    ("ThreadScheduler_breakdown_dma", "scheduling calls", "DPU logic", "logic/thread_scheduler.go:ThreadScheduler.Schedule", "No issue; at least one issue-age-eligible thread was BLOCKed"),
    ("ThreadScheduler_breakdown_etc", "scheduling calls", "DPU logic", "logic/thread_scheduler.go:ThreadScheduler.Schedule", "No issue and no such blocked thread; includes revolver delay and idle states"),
    ("Logic_backpressure", "cycles", "DPU logic", "logic/logic.go:Logic.ServiceThreadScheduler", "Pipeline/cycle-rule/wait-queue admission failed; scheduler not called"),
    ("Logic_active_tasklets_0", "samples", "DPU logic", "logic/logic.go:Logic.ServiceThreadScheduler", "Zero RUNNABLE threads after scheduling, or backpressure"),
    ("Logic_active_tasklets_1", "samples", "DPU logic", "logic/logic.go:Logic.ServiceThreadScheduler", "One RUNNABLE thread after scheduling; not busy-cycle utilization"),
    ("CycleRule_cycle_rule", "summed extra delay cycles", "DPU logic", "logic/cycle_rule.go:CycleRule.ServiceInputQ", "Sum of CalculateExtraCycles register-bank delays; not additive elapsed time"),
    ("MemoryController_memory_cycle", "cycles", "memory controller", "dram/memory_controller.go:MemoryController.Cycle", "One increment per memory-controller Cycle call"),
    ("MemoryScheduler_num_fr", "selections", "memory controller", "dram/memory_scheduler.go:MemoryScheduler.ReorderFr", "Open-row match selected from non-head reorder-buffer position"),
    ("MemoryScheduler_num_fcfs", "selections", "memory controller", "dram/memory_scheduler.go:MemoryScheduler.ReorderFr", "Open-row match selected from head; not every memory command"),
    ("RowBuffer_num_reads", "read commands", "memory controller", "dram/row_buffer.go:RowBuffer.ServiceBusQ", "Completed row-buffer READ commands, split at min_access_granularity/row boundaries"),
    ("RowBuffer_read_bytes", "bytes", "memory controller", "dram/row_buffer.go:RowBuffer.ServiceBusQ", "Sum of completed READ command sizes; not full activated row bytes"),
    ("RowBuffer_num_writes", "write commands", "memory controller", "dram/row_buffer.go:RowBuffer.ServiceBusQ", "Completed row-buffer WRITE commands"),
    ("RowBuffer_write_bytes", "bytes", "memory controller", "dram/row_buffer.go:RowBuffer.ServiceBusQ", "Sum of completed WRITE command sizes"),
    ("RowBuffer_num_activations", "row activations", "memory controller", "dram/row_buffer.go:RowBuffer.ServiceActivationQ", "Activation commands moved to ready queue"),
    ("RowBuffer_num_precharges", "row precharges", "memory controller", "dram/row_buffer.go:RowBuffer.ServicePrechargeQ", "Precharge commands moved to ready queue; excludes uncounted flush work"),
]


def read_counters(path):
    counters = {}
    for line in path.read_text().splitlines():
        if ": " in line:
            name, value = line.rsplit(": ", 1)
            counters[name] = int(value)
    return counters


def counter_key(short_name):
    component, suffix = short_name.split("_", 1)
    return f"{component}[0_0_0]_{suffix}"


def summarize_counters(raw):
    metrics = {}
    for short_name, unit, domain, source, meaning in COUNTERS:
        key = counter_key(short_name)
        metrics[key] = {"value": raw.get(key), "unit": unit, "clock_domain": domain,
                        "source": "src/simulator/dpu/" + source, "meaning": meaning}
    cycles = raw.get("Logic[0_0_0]_logic_cycle")
    instructions = raw.get("Logic[0_0_0]_num_instructions")
    ipc = instructions / cycles if instructions is not None and cycles else None
    return metrics, ipc


def display(value):
    if value is None:
        return "N/A"
    return f"{value:.6f}" if isinstance(value, float) else str(value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--metadata-file", type=Path, required=True)
    parser.add_argument("--simulator-status", type=int, required=True)
    parser.add_argument("--decoder-status", type=int, required=True)
    args = parser.parse_args()
    run_dir = args.run_dir
    # Keep independent raw artifacts before the next run reuses bin/sift_metadata_search.
    for name in ["log.txt", "options.txt", "args.txt", "values.txt", "actual_output.bin",
                 "input_dpu_mram_heap_pointer_name_0_0_0.bin", "input_search_config_0_0.bin"]:
        path = args.bin_dir / name
        if path.exists():
            shutil.copy2(path, run_dir / name)
    shutil.copy2(args.metadata_file, run_dir / "upload_dates.csv")
    raw = read_counters(run_dir / "log.txt") if (run_dir / "log.txt").exists() else {}
    metrics, ipc = summarize_counters(raw)
    search_file = run_dir / "verification.json"
    search = json.loads(search_file.read_text()) if search_file.exists() else {}
    host = json.loads((run_dir / "host_timings.json").read_text())
    options = {}
    options_path = run_dir / "options.txt"
    if options_path.exists():
        for line in options_path.read_text().splitlines():
            if "  -->  " in line:
                key, value = line.split("  -->  ", 1)
                options[key] = value
    searched = search.get("searched_count")
    def stream_bytes(name):
        path = run_dir / name
        return len(path.read_text().splitlines()) if path.exists() else None
    mram_bytes = stream_bytes("input_dpu_mram_heap_pointer_name_0_0_0.bin")
    config_bytes = stream_bytes("input_search_config_0_0.bin")
    payload = {
        "query_bytes": 128 * 4,
        "useful_candidate_vector_bytes": searched * 128 * 4 if searched is not None else None,
        "useful_original_id_bytes": 0,
        "configuration_bytes": config_bytes,
        "logical_useful_h2d_bytes": config_bytes + 512 + searched * 512 if searched is not None and config_bytes is not None else None,
        "transferred_mram_input_bytes_including_padding": mram_bytes,
        "candidate_vector_slot_bytes_including_padding": mram_bytes - 512 if mram_bytes is not None else None,
        "original_id_slot_bytes_including_padding": 0,
        "transferred_h2d_bytes_including_padding": mram_bytes + config_bytes if mram_bytes is not None and config_bytes is not None else None,
        "d2h_output_bytes": stream_bytes("actual_output.bin"),
        "source": "host.go InputDpuMramHeapPointerName/InputDpuHost query plus selected vectors; original IDs remain on host; generated input/output byte-stream line counts; excludes executable and runtime initialization",
    }
    provenance = {}
    for relative in ["src/simulator/dpu/dpu.go", "src/simulator/dpu/logic/logic.go",
                     "src/simulator/dpu/logic/thread_scheduler.go", "src/simulator/dpu/logic/cycle_rule.go",
                     "src/simulator/dpu/dram/memory_controller.go", "src/simulator/dpu/dram/memory_scheduler.go",
                     "src/simulator/dpu/dram/row_buffer.go", "src/assembler/prim/sift_metadata_search.go",
                     "benchmark/SIFT_METADATA_SEARCH/dpu/task.c",
                     "benchmark/SIFT_METADATA_SEARCH/dpu/pruning_config.h",
                     "benchmark/SIFT_METADATA_SEARCH/dpu/CMakeLists.txt"]:
        provenance[relative] = hashlib.sha256((args.root / relative).read_bytes()).hexdigest()
    passed = args.simulator_status == 0 and args.decoder_status == 0 and search.get("correctness") == "PASS"
    result = {
        "schema_version": 3, "backend": "Go-uPIMulator-cycle-level",
        "correctness": "PASS" if passed else "FAIL", "search": search,
        "pruning": search.get("pruning"),
        "output_semantics": search.get("output_semantics"),
        "filter_date": str(date(2000, 1, 1) + timedelta(days=search["minimum_day"])) if "minimum_day" in search else None,
        "metadata": {"source": str(args.metadata_file.resolve()), "seed": 42,
                     "generation": "Python random.Random(42).shuffle(list(range(10000)))",
                     "sha256": hashlib.sha256(args.metadata_file.read_bytes()).hexdigest()},
        "host_timings": host,
        "host_cpu_cycles": {"value": None, "source": "not collected by child-process timing wrapper; never estimated"},
        "simulated_counters": metrics,
        "issued_ipc": {"value": ipc, "unit": "issued instructions / logic cycle",
                       "source": "Logic[0_0_0]_num_instructions / Logic[0_0_0]_logic_cycle"},
        "retired_instructions": {"value": None, "source": "no retirement counter in existing simulator statistics"},
        "dma_command_count": {"value": None, "source": "not exported; row-buffer reads are split commands, not DMA requests"},
        "payload": payload, "raw_counters": raw, "simulator_options": options,
        "simulator_source_sha256": provenance,
        "simulator_revision": subprocess.check_output(["git", "-C", str(args.root), "rev-parse", "HEAD"], text=True).strip(),
        "raw_log": str((run_dir / "log.txt").resolve()),
        "limitations": "Host ms are real process measurements; logic and memory cycles are separate simulated domains. No physical speedup is implied. Missing counters are null/N/A, never inferred zero. Host simulator phase includes preparation, assembly/link, simulation and validation, not just kernel execution.",
    }
    (run_dir / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print("\nExecution statistics: Go uPIMulator cycle-level model")
    print(f"  dataset={search.get('dataset', 'N/A')} query_id={search.get('query_id', 'N/A')} filter_date={result['filter_date']}")
    print(f"  metadata={result['metadata']['source']} seed=42 sha256={result['metadata']['sha256']}")
    print(f"  eligible={search.get('eligible_count', 'N/A')} searched={search.get('searched_count', 'N/A')} k={search.get('k', 'N/A')} dpus=1 tasklets=1 correctness={result['correctness']}")
    print(f"  logic_frequency={options.get('logic_frequency', 'N/A')} MHz memory_frequency={options.get('memory_frequency', 'N/A')} MHz (configured domains)")
    for key, metric in metrics.items():
        print(f"  {key}: {display(metric['value'])} {metric['unit']} [{metric['clock_domain']}]")
    print(f"  issued_IPC: {display(ipc)} issued instructions / logic cycle")
    print("  retired_instructions: N/A; DMA command count: N/A; host hardware CPU cycles: N/A")
    print(f"Pruning: {result['pruning']}")
    print("Logical payload and transport (separate from row-buffer traffic):")
    for key, value in payload.items():
        if key != "source":
            print(f"  {key}: {display(value)} bytes")
    print("Real host process measurements (not simulated time):")
    for phase, timing in host.items():
        print(f"  {phase}: wall={timing['wall_ms']:.6f} ms user_CPU={timing['user_cpu_ms']:.6f} ms system_CPU={timing['system_cpu_ms']:.6f} ms")
    print(f"SUMMARY: backend=Go-uPIMulator-cycle-level query_id={search.get('query_id', 'N/A')} candidates={display(searched)} k={search.get('k', 'N/A')} logic_cycles={display(raw.get('Logic[0_0_0]_logic_cycle'))} issued_instructions={display(raw.get('Logic[0_0_0]_num_instructions'))} issued_ipc={display(ipc)}")
    print(f"Statistics JSON: {run_dir / 'result.json'}")
    print(f"Preserved raw statistics: {run_dir / 'log.txt'}")
    # Correctness is independent of counter availability, which remains visible as N/A.
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
