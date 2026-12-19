#!/usr/bin/env python3
"""Measure one child command on the real host, independently of simulated counters."""

import argparse
import json
import os
import resource
import subprocess
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--phase", required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command is required")
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter_ns()
    completed = subprocess.run(command, check=False)
    wall_ms = (time.perf_counter_ns() - start) / 1_000_000
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    timings = json.loads(args.output.read_text()) if args.output.exists() else {}
    timings[args.phase] = {
        "wall_ms": wall_ms,
        "user_cpu_ms": 1000 * (after.ru_utime - before.ru_utime),
        "system_cpu_ms": 1000 * (after.ru_stime - before.ru_stime),
        "exit_status": completed.returncode,
        "command": command,
        "working_directory": os.getcwd(),
        "source": "time.perf_counter_ns around subprocess.run; resource.getrusage(RUSAGE_CHILDREN) deltas",
    }
    args.output.write_text(json.dumps(timings, indent=2) + "\n")
    return completed.returncode if completed.returncode >= 0 else 128 - completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
