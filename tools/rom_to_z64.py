#!/usr/bin/env python3
"""Convert an N64 ROM in any byte order (.z64 / .v64 / .n64) to big-endian .z64."""
import sys
from pathlib import Path

Z64_MAGIC = b"\x80\x37\x12\x40"  # big-endian (native)
V64_MAGIC = b"\x37\x80\x40\x12"  # 16-bit byte-swapped
N64_MAGIC = b"\x40\x12\x37\x80"  # 32-bit little-endian


def swap_every(data: bytes, width: int) -> bytes:
    chunks = (data[i:i + width][::-1] for i in range(0, len(data), width))
    return b"".join(chunks)


def to_z64(data: bytes) -> bytes:
    magic = data[:4]
    if magic == Z64_MAGIC:
        return data
    if magic == V64_MAGIC:
        return swap_every(data, 2)
    if magic == N64_MAGIC:
        return swap_every(data, 4)
    raise ValueError(f"not an N64 ROM (header {magic.hex()})")


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: rom_to_z64.py <input> <output.z64>", file=sys.stderr)
        return 2
    source = Path(sys.argv[1])
    destination = Path(sys.argv[2])
    converted = to_z64(source.read_bytes())
    destination.write_bytes(converted)
    print(f"wrote {destination} ({len(converted)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
