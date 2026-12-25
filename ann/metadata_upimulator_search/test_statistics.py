#!/usr/bin/env python3
"""Unit checks for missing counters, plus validation of real run JSON artifacts."""

import hashlib
import json
import math
import sys
import unittest
from pathlib import Path

from decode_result import read_upload_days, original_id_for_position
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


class PackedPositionTest(unittest.TestCase):
    def test_bounds(self):
        self.assertEqual(original_id_for_position(1, [2383, 7573]), 7573)
        for position in [-1, 2, 0xffffffff]:
            with self.assertRaises(ValueError):
                original_id_for_position(position, [2383, 7573])
        with self.assertRaises(ValueError):
            original_id_for_position(0, [])

    def test_kernels_have_only_vector_dma(self):
        directory = Path(__file__).resolve().parent
        for path in [directory / "benchmark/dpu/task.c",
                     directory.parent / "metadata_dpu_search/dpu/search.c"]:
            source = path.read_text()
            for removed in ["mram_candidate_ids", "id_buffer", "IDS_OFFSET"]:
                self.assertNotIn(removed, source)
            self.assertEqual(source.count("mram_read("), 2)


def verify_run(path):
    result = json.loads(path.read_text())
    assert result["correctness"] == "PASS"
    search = result["search"]
    schema = result["schema_version"]
    assert schema in (2, 3)
    if schema == 2:
        assert search["actual_position"] == search["expected_position"]
        assert search["selected_ids"][search["actual_position"]] == search["actual_id"]
        assert search["actual_id"] == search["expected_id"]
        assert search["actual_bits"] == search["expected_bits"]
    else:
        neighbors = search["actual_neighbors"]
        assert len(neighbors) == min(search["k"], search["searched_count"])
        assert neighbors == search["expected_neighbors"]
        for neighbor in neighbors:
            position = neighbor["position"]
            assert 0 <= position < search["searched_count"]
            assert search["selected_ids"][position] == neighbor["id"]
        assert neighbors == sorted(neighbors, key=lambda n: (n["distance"], n["id"]))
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
    vector_bytes = 512 * search["searched_count"]
    config_bytes = 8 if schema == 3 else 4
    mram_bytes = 512 + vector_bytes if schema == 3 else 1536
    assert payload["configuration_bytes"] == config_bytes
    assert payload["logical_useful_h2d_bytes"] == config_bytes + 512 + vector_bytes
    assert payload["transferred_h2d_bytes_including_padding"] == config_bytes + mram_bytes
    output_bytes = 48 if schema == 3 else 8
    assert payload["d2h_output_bytes"] == output_bytes + 8 * int(search.get("pruning", {}).get("instrumented", False))
    assert payload["useful_original_id_bytes"] == 0
    assert payload["original_id_slot_bytes_including_padding"] == 0
    assert payload["transferred_mram_input_bytes_including_padding"] == mram_bytes
    dataset = Path(search["dataset"])
    base = (dataset / "siftsmall_base.fvecs").read_bytes()
    queries = (dataset / "siftsmall_query.fvecs").read_bytes()
    def vector(data, i):
        return data[i * 516 + 4:(i + 1) * 516]
    expected_input = vector(queries, search["query_id"])
    expected_input += b"".join(vector(base, i) for i in search["selected_ids"])
    if schema == 2:
        expected_input += bytes((2 - search["searched_count"]) * 512)
    actual_input = bytes(int(line) for line in (path.parent / "input_dpu_mram_heap_pointer_name_0_0_0.bin").read_text().splitlines())
    assert actual_input == expected_input, "MRAM stream does not match the expected query and candidate layout"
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
