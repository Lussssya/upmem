#!/usr/bin/env python3
"""Check the shared permutation and date-filter invariants without a simulator."""

import csv
import unittest
from datetime import date, timedelta

from generate_upload_dates import METADATA_FILE, VECTOR_COUNT, generated_csv


class MetadataTest(unittest.TestCase):
    def test_permutation_and_reproducibility(self):
        with METADATA_FILE.open(encoding="ascii", newline="") as source:
            reader = csv.reader(source)
            self.assertEqual(next(reader), ["base_id", "day_from_2000"])
            rows = [(int(base_id), int(day)) for base_id, day in reader]
        self.assertEqual(len(rows), VECTOR_COUNT)
        ids, days = zip(*rows)
        self.assertEqual(list(ids), list(range(VECTOR_COUNT)))
        self.assertEqual(sorted(days), list(range(VECTOR_COUNT)))
        self.assertNotEqual(list(days), list(ids))
        self.assertEqual(METADATA_FILE.read_bytes(), generated_csv().encode("ascii"))
        self.assertEqual(generated_csv(), generated_csv())
        self.assertEqual(date(2000, 1, 1) + timedelta(days=max(days)), date(2027, 5, 18))

    def test_filter_counts_and_scattered_ids(self):
        with METADATA_FILE.open(encoding="ascii", newline="") as source:
            rows = list(csv.DictReader(source))
        for threshold, expected in [
            ("2027-05-01", 18), ("2026-01-01", 503),
            ("2027-05-19", 0), ("2027-05-17", 2),
        ]:
            with self.subTest(threshold=threshold):
                minimum_day = (date.fromisoformat(threshold) - date(2000, 1, 1)).days
                eligible = [int(row["base_id"]) for row in rows
                            if int(row["day_from_2000"]) >= minimum_day]
                self.assertEqual(len(eligible), expected)
                if eligible:
                    self.assertTrue(any(b - a > 1 for a, b in zip(eligible, eligible[1:])))
                print(f"{threshold}: {len(eligible)} eligible; first IDs {eligible[:8]}")


if __name__ == "__main__":
    unittest.main()
