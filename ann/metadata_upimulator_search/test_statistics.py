#!/usr/bin/env python3
"""Unit checks for missing counters, plus validation of real run JSON artifacts."""

import hashlib
import json
import math
import sys
import unittest
from pathlib import Path

from decode_result import read_upload_days
from report_statistics import summarize_counters


class CounterSemanticsTest(unittest.TestCase):
    def test_absent_is_unavailable_and_explicit_zero_stays_zero(self):
        metrics, ipc = summarize_counters({"RowBuffer[0_0_0]_read_bytes": 0})
        self.assertIsNone(ipc)
        self.assertIsNone(metrics["Logic[0_0_0]_logic_cycle"]["value"])
        self.assertEqual(metrics["RowBuffer[0_0_0]_read_bytes"]["value"], 0)
        self.assertIsNone(metrics["RowBuffer[0_0_0]_write_bytes"]["value"])

    def test_ipc_uses_issue_count_and_logic_domain(self):
        metrics, ipc = summarize_counters({
            "Logic[0_0_0]_logic_cycle": 100,
            "Logic[0_0_0]_num_instructions": 25,
            "MemoryController[0_0_0]_memory_cycle": 600,
        })
        self.assertEqual(ipc, 0.25)
        self.assertIn("not retirement", metrics["Logic[0_0_0]_num_instructions"]["meaning"])
        self.assertEqual(metrics["MemoryController[0_0_0]_memory_cycle"]["clock_domain"], "memory controller")


def verify_run(path):
    result = json.loads(path.read_text())
    assert result["correctness"] == "PASS"
    search = result["search"]
    assert search["actual_id"] == search["expected_id"]
    assert search["actual_bits"] == search["expected_bits"]
    days = read_upload_days(path.parent / "upload_dates.csv", search["base_vectors"])
    eligible = [i for i, day in enumerate(days) if day >= search["minimum_day"]]
    assert len(eligible) == search["eligible_count"]
    assert eligible[:search["candidate_limit"]] == search["selected_ids"]
    assert len(search["selected_ids"]) == search["searched_count"]
    assert result["metadata"]["sha256"] == hashlib.sha256((path.parent / "upload_dates.csv").read_bytes()).hexdigest()
    raw = result["raw_counters"]
    cycles = raw["Logic[0_0_0]_logic_cycle"]
    instructions = raw["Logic[0_0_0]_num_instructions"]
    assert cycles > 0 and instructions > 0
    assert math.isclose(result["issued_ipc"]["value"], instructions / cycles)
    assert result["retired_instructions"]["value"] is None
    assert result["dma_command_count"]["value"] is None
    payload = result["payload"]
    assert payload["logical_useful_h2d_bytes"] == 4 + 512 + search["searched_count"] * 516
    assert payload["transferred_h2d_bytes_including_padding"] == 1548
    assert payload["d2h_output_bytes"] == 8
    for key, metric in result["simulated_counters"].items():
        assert metric["value"] == raw.get(key)
        assert metric["source"] and metric["unit"] and metric["clock_domain"]
    for phase in ["go_build", "dpu_build", "simulator_process", "python_verification"]:
        measurement = result["host_timings"][phase]
        assert measurement["exit_status"] == 0
        assert all(math.isfinite(measurement[k]) and measurement[k] >= 0
                   for k in ["wall_ms", "user_cpu_ms", "system_cpu_ms"])
    assert (path.parent / "log.txt").stat().st_size > 0
    assert (path.parent / "simulator_stdout.log").stat().st_size > 0
    assert (path.parent / "options.txt").stat().st_size > 0
    print(f"Statistics artifact validation: PASS ({path})")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--result":
        verify_run(Path(sys.argv[2]))
    else:
        unittest.main()
