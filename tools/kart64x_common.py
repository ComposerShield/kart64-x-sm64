"""Shared helpers for the kart64x asset extractors.

Reads Torch-built `.o2r` archives (a zip of resources, each with a 64-byte
header), decodes N64 texture formats, and writes PNG files. Python 3 stdlib only.

The archive is untrusted input: every read is bounds-checked and raises
`AssetError` on malformed data instead of reading past the end of a buffer.
"""

import struct
import zipfile
import zlib
from pathlib import Path

RESOURCE_HEADER_SIZE = 0x40

RESOURCE_TYPE_DISPLAY_LIST = 0x4F444C54  # 'ODLT'
RESOURCE_TYPE_TEXTURE = 0x4F544558  # 'OTEX'
RESOURCE_TYPE_VERTEX = 0x4F565458  # 'OVTX'

TEXTURE_TYPE_RGBA32 = 1
TEXTURE_TYPE_RGBA16 = 2
TEXTURE_TYPE_CI4 = 3
TEXTURE_TYPE_CI8 = 4
TEXTURE_TYPE_I4 = 5
TEXTURE_TYPE_I8 = 6
TEXTURE_TYPE_IA4 = 7
TEXTURE_TYPE_IA8 = 8
TEXTURE_TYPE_IA16 = 9

MAX_RESOURCE_BYTES = 64 * 1024 * 1024


class AssetError(Exception):
    """Raised when an archive entry is missing or malformed."""


def require(condition, message):
    if not condition:
        raise AssetError(message)


def read_struct(fmt, buffer, offset, what):
    """struct.unpack_from with a bounds check that names the field."""
    size = struct.calcsize(fmt)
    end = offset + size
    require(0 <= offset and end <= len(buffer), f"{what}: read of {size} bytes at {offset} past end ({len(buffer)})")
    return struct.unpack_from(fmt, buffer, offset)


def read_bytes(buffer, offset, length, what):
    end = offset + length
    require(0 <= offset and 0 <= length and end <= len(buffer), f"{what}: {length} bytes at {offset} past end ({len(buffer)})")
    return bytes(buffer[offset:end])


# ---------------------------------------------------------------- CRC64 (Torch / libultraship resource hashes)

CRC64_POLY = 0x42F0E1EBA9EA3693
MASK64 = 0xFFFFFFFFFFFFFFFF


def _make_crc64_table():
    table = []
    for index in range(256):
        crc = index << 56
        for _ in range(8):
            top_bit_set = crc & (1 << 63)
            crc = ((crc << 1) ^ CRC64_POLY) if top_bit_set else (crc << 1)
            crc &= MASK64
        table.append(crc)
    return table


CRC64_TABLE = _make_crc64_table()


def crc64_path(path):
    """Torch's CRC64(const char*): init all ones, no final xor."""
    crc = MASK64
    for byte in path.encode("utf-8"):
        table_index = ((crc >> 56) ^ byte) & 0xFF
        crc = CRC64_TABLE[table_index] ^ ((crc << 8) & MASK64)
    return crc


# ---------------------------------------------------------------- archive


class O2RArchive:
    def __init__(self, path):
        self.path = Path(path)
        require(self.path.is_file(), f"archive not found: {self.path}")
        self.zip = zipfile.ZipFile(self.path)
        self.names = set(self.zip.namelist())
        self._hash_to_name = None

    def close(self):
        self.zip.close()

    def has(self, name):
        return name in self.names

    def read_raw(self, name):
        require(name in self.names, f"missing archive entry: {name}")
        info = self.zip.getinfo(name)
        require(info.file_size <= MAX_RESOURCE_BYTES, f"entry too large: {name}")
        return self.zip.read(name)

    def read_resource(self, name, expected_type=None):
        """Returns (resource_type, payload after the 64-byte header)."""
        data = self.read_raw(name)
        require(len(data) >= RESOURCE_HEADER_SIZE, f"{name}: shorter than resource header")
        (resource_type,) = read_struct("<I", data, 4, name)
        if expected_type is not None:
            require(resource_type == expected_type, f"{name}: type 0x{resource_type:08X}, expected 0x{expected_type:08X}")
        return resource_type, data[RESOURCE_HEADER_SIZE:]

    def name_for_hash(self, resource_hash):
        if self._hash_to_name is None:
            self._hash_to_name = {crc64_path(name): name for name in self.names}
        return self._hash_to_name.get(resource_hash)


# ---------------------------------------------------------------- textures


class Texture:
    def __init__(self, texture_type, width, height, data):
        self.texture_type = texture_type
        self.width = width
        self.height = height
        self.data = data


def read_texture(archive, name):
    _, payload = archive.read_resource(name, RESOURCE_TYPE_TEXTURE)
    texture_type, width, height, data_size = read_struct("<IIII", payload, 0, name)
    require(0 < width <= 4096 and 0 < height <= 4096, f"{name}: bad size {width}x{height}")
    data = read_bytes(payload, 16, data_size, name)
    return Texture(texture_type, width, height, data)


def rgba5551_to_rgba8888(value):
    red = (value >> 11) & 0x1F
    green = (value >> 6) & 0x1F
    blue = (value >> 1) & 0x1F
    alpha = 255 if (value & 1) else 0
    return ((red << 3) | (red >> 2), (green << 3) | (green >> 2), (blue << 3) | (blue >> 2), alpha)


def decode_palette(data, color_count, what):
    """Big-endian RGBA5551 TLUT -> list of RGBA tuples."""
    byte_count = color_count * 2
    raw = read_bytes(data, 0, byte_count, what)
    values = struct.unpack(f">{color_count}H", raw)
    return [rgba5551_to_rgba8888(value) for value in values]


def _texel_indices(data, width, height, bits, what):
    texel_count = width * height
    byte_count = (texel_count * bits + 7) // 8
    raw = read_bytes(data, 0, byte_count, what)
    if bits == 8:
        return list(raw)
    if bits == 4:
        indices = []
        for byte in raw:
            indices.append(byte >> 4)
            indices.append(byte & 0x0F)
        return indices[:texel_count]
    raise AssetError(f"{what}: unsupported index depth {bits}")


def decode_texture_rgba(texture, palette=None, what="texture"):
    """Decodes an N64 texture to a flat bytearray of RGBA8888, row-major, top row first."""
    width = texture.width
    height = texture.height
    texel_count = width * height
    out = bytearray(texel_count * 4)
    texture_type = texture.texture_type
    data = texture.data

    if texture_type in (TEXTURE_TYPE_CI4, TEXTURE_TYPE_CI8):
        require(palette is not None, f"{what}: CI texture needs a palette")
        bits = 4 if texture_type == TEXTURE_TYPE_CI4 else 8
        indices = _texel_indices(data, width, height, bits, what)
        for texel, color_index in enumerate(indices):
            require(color_index < len(palette), f"{what}: palette index {color_index} out of range")
            out[texel * 4:texel * 4 + 4] = bytes(palette[color_index])
        return out

    if texture_type == TEXTURE_TYPE_RGBA16:
        raw = read_bytes(data, 0, texel_count * 2, what)
        values = struct.unpack(f">{texel_count}H", raw)
        for texel, value in enumerate(values):
            out[texel * 4:texel * 4 + 4] = bytes(rgba5551_to_rgba8888(value))
        return out

    if texture_type == TEXTURE_TYPE_RGBA32:
        return bytearray(read_bytes(data, 0, texel_count * 4, what))

    if texture_type in (TEXTURE_TYPE_I4, TEXTURE_TYPE_I8):
        bits = 4 if texture_type == TEXTURE_TYPE_I4 else 8
        values = _texel_indices(data, width, height, bits, what)
        scale = 17 if bits == 4 else 1
        for texel, value in enumerate(values):
            intensity = value * scale
            out[texel * 4:texel * 4 + 4] = bytes((intensity, intensity, intensity, intensity))
        return out

    if texture_type == TEXTURE_TYPE_IA4:
        values = _texel_indices(data, width, height, 4, what)
        for texel, value in enumerate(values):
            intensity = ((value >> 1) & 0x7) * 255 // 7
            alpha = 255 if (value & 1) else 0
            out[texel * 4:texel * 4 + 4] = bytes((intensity, intensity, intensity, alpha))
        return out

    if texture_type == TEXTURE_TYPE_IA8:
        raw = read_bytes(data, 0, texel_count, what)
        for texel, value in enumerate(raw):
            intensity = (value >> 4) * 17
            alpha = (value & 0x0F) * 17
            out[texel * 4:texel * 4 + 4] = bytes((intensity, intensity, intensity, alpha))
        return out

    if texture_type == TEXTURE_TYPE_IA16:
        raw = read_bytes(data, 0, texel_count * 2, what)
        for texel in range(texel_count):
            intensity = raw[texel * 2]
            alpha = raw[texel * 2 + 1]
            out[texel * 4:texel * 4 + 4] = bytes((intensity, intensity, intensity, alpha))
        return out

    raise AssetError(f"{what}: unsupported texture type {texture_type}")


# ---------------------------------------------------------------- PNG


def _png_chunk(chunk_type, payload):
    length = struct.pack(">I", len(payload))
    crc_value = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    crc = struct.pack(">I", crc_value)
    return length + chunk_type + payload + crc


def encode_png_rgba(width, height, rgba):
    """Minimal RGBA8888 PNG encoder (filter 0 on every row)."""
    row_bytes = width * 4
    require(len(rgba) == row_bytes * height, "PNG: pixel buffer size mismatch")
    scanlines = bytearray()
    for row in range(height):
        row_start = row * row_bytes
        scanlines.append(0)
        scanlines += rgba[row_start:row_start + row_bytes]
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    compressed = zlib.compress(bytes(scanlines), 9)
    signature = b"\x89PNG\r\n\x1a\n"
    return signature + _png_chunk(b"IHDR", header) + _png_chunk(b"IDAT", compressed) + _png_chunk(b"IEND", b"")


def write_png(path, width, height, rgba):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_png_rgba(width, height, rgba))


class Canvas:
    """A tiny RGBA raster for debug renders."""

    def __init__(self, width, height, background=(0, 0, 0, 255)):
        self.width = width
        self.height = height
        self.pixels = bytearray(bytes(background) * (width * height))

    def set(self, x, y, color):
        if 0 <= x < self.width and 0 <= y < self.height:
            offset = (y * self.width + x) * 4
            self.pixels[offset:offset + 4] = bytes(color)

    def blit(self, left, top, width, height, rgba, background=None):
        for row in range(height):
            for column in range(width):
                source = (row * width + column) * 4
                pixel = rgba[source:source + 4]
                if pixel[3] == 0 and background is not None:
                    pixel = bytes(background)
                elif pixel[3] == 0:
                    continue
                self.set(left + column, top + row, pixel)

    def line(self, x0, y0, x1, y1, color):
        steps = max(abs(x1 - x0), abs(y1 - y0), 1)
        for step in range(steps + 1):
            fraction = step / steps
            x = round(x0 + (x1 - x0) * fraction)
            y = round(y0 + (y1 - y0) * fraction)
            self.set(x, y, color)

    def fill_triangle(self, points, color):
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        min_x = max(int(min(xs)), 0)
        max_x = min(int(max(xs)) + 1, self.width - 1)
        min_y = max(int(min(ys)), 0)
        max_y = min(int(max(ys)) + 1, self.height - 1)
        (ax, ay), (bx, by), (cx, cy) = points
        area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if area == 0:
            return
        for y in range(min_y, max_y + 1):
            for x in range(min_x, max_x + 1):
                px = x + 0.5
                py = y + 0.5
                w0 = (bx - px) * (cy - py) - (by - py) * (cx - px)
                w1 = (cx - px) * (ay - py) - (cy - py) * (ax - px)
                w2 = (ax - px) * (by - py) - (ay - py) * (bx - px)
                inside = (w0 >= 0 and w1 >= 0 and w2 >= 0) or (w0 <= 0 and w1 <= 0 and w2 <= 0)
                if inside:
                    self.set(x, y, color)

    def save(self, path):
        write_png(path, self.width, self.height, self.pixels)

