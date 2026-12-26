#!/usr/bin/env python3
"""Generate deterministic synthetic image metadata for the SIFT-small base."""

import argparse
import random
from datetime import date
from pathlib import Path

VECTOR_COUNT = 10_000
DEFAULT_SEED = 42
METADATA_FILE = Path(__file__).resolve().with_name("image_metadata.csv")

EPOCH = date(2000, 1, 1)
MIN_UPLOAD_DAY = (date(2020, 1, 1) - EPOCH).days
MAX_UPLOAD_DAY = (date(2025, 12, 31) - EPOCH).days
MIN_SIZE_KIB = 64
MAX_SIZE_KIB = 8192
SIZE_MODE_KIB = 512

# Each entry is (bit position, independent probability of inclusion).
TAGS = {
    "outdoor": (0, 0.60),
    "people": (1, 0.42),
    "architecture": (2, 0.27),
    "landscape": (3, 0.24),
    "water": (4, 0.18),
    "vegetation": (5, 0.15),
    "vehicles": (6, 0.12),
    "animals": (7, 0.09),
    "food": (8, 0.06),
    "night": (9, 0.04),
    "sports": (10, 0.025),
    "snow": (11, 0.015),
}


def generated_csv(seed: int = DEFAULT_SEED) -> str:
    rng = random.Random(seed)
    rows = ["base_id,upload_day,file_size_kib,tags_mask\n"]
    for base_id in range(VECTOR_COUNT):
        upload_day = rng.randint(MIN_UPLOAD_DAY, MAX_UPLOAD_DAY)
        file_size_kib = round(rng.triangular(MIN_SIZE_KIB, MAX_SIZE_KIB, SIZE_MODE_KIB))
        tags_mask = 0
        for bit, probability in TAGS.values():
            if rng.random() < probability:
                tags_mask |= 1 << bit
        rows.append(f"{base_id},{upload_day},{file_size_kib},{tags_mask}\n")
    return "".join(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="random seed (default: 42)")
    parser.add_argument("--output", type=Path, default=METADATA_FILE, help="CSV path")
    parser.add_argument("--check", action="store_true", help="check without rewriting")
    args = parser.parse_args()
    expected = generated_csv(args.seed).encode("ascii")
    if args.check:
        if args.output.read_bytes() != expected:
            raise SystemExit(f"{args.output} differs from generation with seed {args.seed}")
        print(f"Seed-{args.seed} CSV matches byte for byte")
    else:
        args.output.write_bytes(expected)
        print(f"Wrote {VECTOR_COUNT} records to {args.output}")


if __name__ == "__main__":
    main()
