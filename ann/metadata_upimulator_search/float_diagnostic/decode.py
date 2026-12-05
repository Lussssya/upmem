#!/usr/bin/env python3
import argparse
import struct
from pathlib import Path


CASES = (
    ("0 - 43", -43.0),
    ("11 - 100", -89.0),
    ("11 + (-100)", -89.0),
    ("-3 * 4", -12.0),
    ("3 * 4", 12.0),
    ("3 + 4", 7.0),
    ("100 - 11", 89.0),
    ("0 + (-43)", -43.0),
    ("0 * 43", 0.0),
    ("FLT_MAX + 1", 3.4028234663852886e38),
)


def bits(value: float) -> int:
    return struct.unpack("<I", struct.pack("<f", value))[0]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    byte_values = [int(line) for line in args.output.read_text().splitlines()]
    if len(byte_values) != 4 * len(CASES) or any(not 0 <= value <= 255 for value in byte_values):
        raise ValueError("malformed FLOAT_DIAGNOSTIC output")
    actual = struct.unpack(f"<{len(CASES)}I", bytes(byte_values))
    passed = True
    for (name, expected_value), actual_bits in zip(CASES, actual, strict=True):
        expected_bits = bits(expected_value)
        actual_value = struct.unpack("<f", struct.pack("<I", actual_bits))[0]
        status = "PASS" if actual_bits == expected_bits else "FAIL"
        passed &= status == "PASS"
        print(f"{name:14s} expected={expected_value:g} actual={actual_value:g} "
              f"bits=0x{actual_bits:08x} {status}")
    print(f"FLOAT_DIAGNOSTIC: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
