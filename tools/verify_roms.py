#!/usr/bin/env python3
"""Check that roms/ holds the US dumps both ports require."""
import hashlib
import sys
from pathlib import Path

ROMS_DIR = Path(__file__).resolve().parent.parent / "roms"
REQUIRED = {
    "mk64.us.z64": ("Mario Kart 64 (USA)", "579c48e211ae952530ffc8738709f078d5dd215e"),
    "sm64.us.z64": ("Super Mario 64 (USA)", "9bef1128717f958171a4afac3ed78ee2bb4e86ce"),
}
Z64_MAGIC = b"\x80\x37\x12\x40"


def check(file_name: str, title: str, expected_sha1: str) -> bool:
    path = ROMS_DIR / file_name
    if not path.exists():
        print(f"MISSING  {file_name}: need {title}")
        return False
    data = path.read_bytes()
    if data[:4] != Z64_MAGIC:
        print(f"BADORDER {file_name}: not big-endian; run tools/rom_to_z64.py on it")
        return False
    actual_sha1 = hashlib.sha1(data).hexdigest()
    if actual_sha1 != expected_sha1:
        region = chr(data[0x3E])
        print(f"WRONG    {file_name}: sha1 {actual_sha1} (region '{region}'), need {expected_sha1}")
        return False
    print(f"OK       {file_name}")
    return True


def main() -> int:
    results = [check(name, *info) for name, info in REQUIRED.items()]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
