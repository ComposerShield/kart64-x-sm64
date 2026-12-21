#!/usr/bin/env python3
"""Extract Mario's MK64 kart sprites from mk64.o2r into a `.k64s` file.

Output format (see docs/kart64x-contracts.md): little-endian header
`K64S`, version 1, frame count, wheel variants, width, height, reserved, then for
each frame and wheel variant `width*height` RGBA8888 pixels, top row first.

How MK64 colours a kart frame (src/kart_dma.c, src/render_player.c):
  * each frame is a 64x64 CI8 texture, `mario_kart_frameNNN_wheelW`
    (frames 289-320 are the tumble frames and have one texture, no wheel variants);
  * the 256-entry TLUT is Mario's body palette (`mario_kart_palette`,
    192 RGBA5551 colours, indices 0-191) followed by a 64-colour wheel palette
    copied to index 0xC0 (`update_wheel_palette` -> `mario_kart_NNN_tlut_wheel_W`);
  * the wheel palette index the game picks for (group, frameId, tyreSpeed>>8) is
    always the texture's own frame number NNN and wheel W, matching the
    `tlut_wheel` entries in yamls/us/textures/karts/mario_kart.yml. Tumble frames
    keep wheel palette 000_W (the yml lists `000_tlut_wheel_0`).
  * rendering uses G_RM_AA_ZB_TEX_EDGE, so the RGBA5551 alpha bit is the
    transparency.

Also extracts MK64's kart shadow (`textures/other_textures/kart_shadow`, a 64x64 I8
texture drawn black with the intensity as alpha by render_player_shadow) into a
`.k64i` file: `K64I`, u16 version 1, width, height, format (1 = I8), then
`width*height` intensity bytes, top row first.

Usage: python3 -I extract_kart_sprites.py --o2r mk64.o2r --out sprites.k64s [--shadow-out shadow.k64i] [--sheet sheet.png]
"""

import argparse
import struct
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kart64x_common import (  # noqa: E402
    AssetError,
    Canvas,
    O2RArchive,
    TEXTURE_TYPE_CI8,
    TEXTURE_TYPE_I8,
    decode_palette,
    decode_texture_rgba,
    read_texture,
    require,
)

KART_DIR = "textures/karts/mario_kart"
FRAME_COUNT = 321
FIRST_TUMBLE_FRAME = 289
WHEEL_VARIANTS = 4
SPRITE_SIZE = 64
BODY_COLORS = 192
WHEEL_COLORS = 64
WHEEL_PALETTE_START = 0xC0
FORMAT_VERSION = 1

SHADOW_TEXTURE = "textures/other_textures/kart_shadow"
SHADOW_SIZE = 64
SHADOW_FORMAT_VERSION = 1
SHADOW_FORMAT_I8 = 1


def frame_texture_name(frame, wheel):
    is_tumble = frame >= FIRST_TUMBLE_FRAME
    suffix = "" if is_tumble else f"_wheel{wheel}"
    return f"{KART_DIR}/mario_kart_frame{frame:03}{suffix}"


def wheel_palette_name(frame, wheel):
    is_tumble = frame >= FIRST_TUMBLE_FRAME
    palette_frame = 0 if is_tumble else frame
    return f"{KART_DIR}/mario_kart_{palette_frame:03}_tlut_wheel_{wheel}"


def load_palette(archive, name, color_count):
    texture = read_texture(archive, name)
    texel_count = texture.width * texture.height
    require(texel_count >= color_count, f"{name}: palette has {texel_count} colours, need {color_count}")
    return decode_palette(texture.data, color_count, name)


def decode_frame(archive, body_palette, frame, wheel):
    texture_name = frame_texture_name(frame, wheel)
    texture = read_texture(archive, texture_name)
    require(texture.texture_type == TEXTURE_TYPE_CI8, f"{texture_name}: expected CI8")
    require(texture.width == SPRITE_SIZE and texture.height == SPRITE_SIZE, f"{texture_name}: expected 64x64")
    wheel_palette = load_palette(archive, wheel_palette_name(frame, wheel), WHEEL_COLORS)
    full_palette = body_palette[:WHEEL_PALETTE_START] + wheel_palette
    return decode_texture_rgba(texture, full_palette, texture_name)


def extract_sprites(archive):
    """Returns frames[frame][wheel] -> RGBA8888 bytearray."""
    body_palette = load_palette(archive, f"{KART_DIR}/mario_kart_palette", BODY_COLORS)
    frames = []
    for frame in range(FRAME_COUNT):
        wheels = [decode_frame(archive, body_palette, frame, wheel) for wheel in range(WHEEL_VARIANTS)]
        frames.append(wheels)
    return frames


def write_k64s(path, frames):
    header = struct.pack("<4sHHHHHH", b"K64S", FORMAT_VERSION, len(frames), WHEEL_VARIANTS,
                         SPRITE_SIZE, SPRITE_SIZE, 0)
    body = bytearray()
    for wheels in frames:
        for pixels in wheels:
            body += pixels
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + bytes(body))


def extract_shadow(archive):
    """Returns the kart shadow's 64x64 intensity bytes, top row first."""
    texture = read_texture(archive, SHADOW_TEXTURE)
    require(texture.texture_type == TEXTURE_TYPE_I8, f"{SHADOW_TEXTURE}: type {texture.texture_type}, expected I8")
    require(texture.width == SHADOW_SIZE and texture.height == SHADOW_SIZE,
            f"{SHADOW_TEXTURE}: size {texture.width}x{texture.height}, expected {SHADOW_SIZE}x{SHADOW_SIZE}")
    texel_count = SHADOW_SIZE * SHADOW_SIZE
    require(len(texture.data) >= texel_count, f"{SHADOW_TEXTURE}: {len(texture.data)} bytes, expected {texel_count}")
    return bytes(texture.data[:texel_count])


def write_k64i(path, intensities):
    header = struct.pack("<4sHHHH", b"K64I", SHADOW_FORMAT_VERSION, SHADOW_SIZE, SHADOW_SIZE, SHADOW_FORMAT_I8)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + intensities)


def write_contact_sheet(path, frames):
    """Every 4th frame (wheel 0) plus all 4 wheels of frame 0, on a checkerboard-free grey."""
    sample_frames = list(range(0, len(frames), 4))
    columns = 16
    cell = SPRITE_SIZE + 4
    sample_rows = (len(sample_frames) + columns - 1) // columns
    total_rows = sample_rows + 1
    canvas = Canvas(columns * cell, total_rows * cell, background=(96, 96, 112, 255))
    for slot, frame in enumerate(sample_frames):
        left = (slot % columns) * cell + 2
        top = (slot // columns) * cell + 2
        canvas.blit(left, top, SPRITE_SIZE, SPRITE_SIZE, frames[frame][0])
    wheel_row_top = sample_rows * cell + 2
    for wheel in range(WHEEL_VARIANTS):
        left = wheel * cell + 2
        canvas.blit(left, wheel_row_top, SPRITE_SIZE, SPRITE_SIZE, frames[0][wheel])
    canvas.save(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--o2r", required=True, help="path to SpaghettiKart's mk64.o2r")
    parser.add_argument("--out", required=True, help="output .k64s path")
    parser.add_argument("--shadow-out", help="optional kart shadow .k64i path")
    parser.add_argument("--sheet", help="optional contact sheet PNG path")
    args = parser.parse_args()

    try:
        archive = O2RArchive(args.o2r)
        try:
            frames = extract_sprites(archive)
            shadow = extract_shadow(archive) if args.shadow_out else None
        finally:
            archive.close()
        write_k64s(args.out, frames)
        if shadow is not None:
            write_k64i(args.shadow_out, shadow)
        if args.sheet:
            write_contact_sheet(args.sheet, frames)
    except (AssetError, zipfile.BadZipFile, UnicodeDecodeError, OSError) as error:
        sys.exit(f"extract_kart_sprites: {type(error).__name__}: {error}")

    print(f"wrote {args.out}: {len(frames)} frames x {WHEEL_VARIANTS} wheels")
    if args.shadow_out:
        print(f"wrote {args.shadow_out}")
    if args.sheet:
        print(f"wrote {args.sheet}")


if __name__ == "__main__":
    main()
