#!/usr/bin/env python3
"""Generate every ROM-derived kart64x asset into a mod folder.

Writes, under --mod-dir (paths fixed by docs/kart64x-contracts.md):
  kart/mario_kart_sprites.k64s   Mario's kart sprites      (extract_kart_sprites.py)
  kart/kart_shadow.k64i          MK64's kart shadow        (extract_kart_sprites.py)
  actors/kart64x_ramp/           Royal Raceway jump ramp   (extract_ramp.py)
  sound/kart64x_engine.aiff      Mario's engine loop       (extract_engine_sound.py)

and eyeball-check PNGs into --logs-dir (default: <repo>/logs).

These files derive from the user's Mario Kart 64 ROM: never commit them.

Usage: python3 -I tools/extract_all.py --mod-dir <sm64coopdx>/mods/kart64x [--o2r mk64.o2r]
"""

import argparse
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS_DIR))

import extract_engine_sound  # noqa: E402
import extract_kart_sprites  # noqa: E402
import extract_ramp  # noqa: E402
from kart64x_common import AssetError, O2RArchive  # noqa: E402

REPO_ROOT = TOOLS_DIR.parent
DEFAULT_O2R = REPO_ROOT / "external" / "SpaghettiKart" / "build-cmake" / "mk64.o2r"
DEFAULT_LOGS = REPO_ROOT / "logs"

SPRITES_RELATIVE = Path("kart") / "mario_kart_sprites.k64s"
SHADOW_RELATIVE = Path("kart") / "kart_shadow.k64i"
RAMP_RELATIVE = Path("actors") / "kart64x_ramp"
ENGINE_RELATIVE = Path("sound") / "kart64x_engine.aiff"


def run(mod_dir, o2r_path, logs_dir):
    mod_dir = Path(mod_dir)
    logs_dir = Path(logs_dir)
    archive = O2RArchive(o2r_path)
    try:
        frames = extract_kart_sprites.extract_sprites(archive)
        sprites_path = mod_dir / SPRITES_RELATIVE
        extract_kart_sprites.write_k64s(sprites_path, frames)
        sheet_path = logs_dir / "t5-sprites-sheet.png"
        extract_kart_sprites.write_contact_sheet(sheet_path, frames)
        print(f"sprites: {sprites_path} ({len(frames)} frames x {extract_kart_sprites.WHEEL_VARIANTS} wheels)")

        shadow_path = mod_dir / SHADOW_RELATIVE
        extract_kart_sprites.write_k64i(shadow_path, extract_kart_sprites.extract_shadow(archive))
        print(f"shadow: {shadow_path}")

        ramp_dir = mod_dir / RAMP_RELATIVE
        triangle_count, dimensions, debug_path = extract_ramp.extract_ramp(archive, ramp_dir, logs_dir)
        length, width, height = dimensions
        print(f"ramp: {ramp_dir} ({triangle_count} triangles; length {length:.0f}, width {width:.0f}, "
              f"height {height:.0f}; debug {debug_path})")

        engine_path = mod_dir / ENGINE_RELATIVE
        info = extract_engine_sound.extract_engine_sound(archive, engine_path)
        print(f"engine: {engine_path} ({info['sample']}, {info['playback_rate']:.0f} Hz, "
              f"loop {info['loop_start']}..{info['loop_end']})")
    finally:
        archive.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mod-dir", required=True, help="kart64x mod folder to write into")
    parser.add_argument("--o2r", default=str(DEFAULT_O2R), help=f"mk64.o2r (default {DEFAULT_O2R})")
    parser.add_argument("--logs-dir", default=str(DEFAULT_LOGS), help="folder for eyeball-check PNGs")
    args = parser.parse_args()
    try:
        run(args.mod_dir, args.o2r, args.logs_dir)
    except AssetError as error:
        sys.exit(f"extract_all: {error}")
    except Exception as error:  # surface IO / archive failures with context
        sys.exit(f"extract_all: {type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
