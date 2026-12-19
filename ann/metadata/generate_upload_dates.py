#!/usr/bin/env python3
"""Regenerate the shared SIFT-small upload-date permutation (standard library only)."""

import argparse
import random
from pathlib import Path

VECTOR_COUNT = 10_000
SEED = 42
METADATA_FILE = Path(__file__).resolve().with_name("upload_dates.csv")


def generated_csv() -> str:
    days = list(range(VECTOR_COUNT))
    random.Random(SEED).shuffle(days)
    return "base_id,day_from_2000\n" + "".join(
        f"{base_id},{day}\n" for base_id, day in enumerate(days)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="check without rewriting")
    args = parser.parse_args()
    expected = generated_csv().encode("ascii")
    if args.check:
        if METADATA_FILE.read_bytes() != expected:
            raise SystemExit("Metadata differs from the seed-42 generated permutation")
        print("Seed-42 regeneration: PASS (byte-for-byte)")
    else:
        METADATA_FILE.write_bytes(expected)
        print(f"Wrote {VECTOR_COUNT} records to {METADATA_FILE}")


if __name__ == "__main__":
    main()
