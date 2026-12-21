#!/usr/bin/env python3
"""Extract Royal Raceway's big jump ramp from mk64.o2r as a DynOS actor.

The ramp is the long elevated straight that climbs from the lake shore to the
launch over the water (track waypoints ~495-625, just before the jump that lands
near the castle path). In the US course data it is drawn by these packed display
lists (models/tracks/royal_raceway/royal_raceway_displaylists/
d_course_royal_raceway_packed_dl_<offset>):

  road surface      A1A0 2AC8 A648 A210 2B38 2BA0 A278 A6A8  (road_0, texture_648508)
  side walls        8B0 930 9C8                              (texture_645134)
  guard rails       0 130 A8                                 (texture_64F9E8)

The two support pillars under the high end (B78, AB8) are left out.
Every listed DL is checked to lie inside the ramp corridor, so a different
ROM revision fails loudly instead of producing a wrong mesh.

Output (actor folder, consumed by DynOS when the mod loads):
  model.inc.c      textures + vertices + display list `kart64x_ramp_dl`
  geo.inc.c        `kart64x_ramp_geo`
  collision.inc.c  `kart64x_ramp_collision` (all ramp triangles, SURFACE_DEFAULT)
  <texture>.rgba16.png

Model space (docs/kart64x-contracts.md): low edge centred on the origin, ramp rises
toward +Z, base on y = 0, MK64 native units.

Usage: python3 -I extract_ramp.py --o2r mk64.o2r --out-dir actors/kart64x_ramp [--debug-png-dir logs]
"""

import argparse
import math
import struct
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kart64x_common import (  # noqa: E402
    AssetError,
    Canvas,
    O2RArchive,
    RESOURCE_TYPE_DISPLAY_LIST,
    RESOURCE_TYPE_VERTEX,
    TEXTURE_TYPE_RGBA16,
    decode_texture_rgba,
    read_struct,
    read_texture,
    require,
    write_png,
)

PACKED_DL_PREFIX = "models/tracks/royal_raceway/royal_raceway_displaylists/d_course_royal_raceway_packed_dl_"
ROAD_DLS = ["A1A0", "2AC8", "A648", "A210", "2B38", "2BA0", "A278", "A6A8"]
WALL_DLS = ["8B0", "930", "9C8"]
RAIL_DLS = ["0", "130", "A8"]
RAMP_DLS = ROAD_DLS + WALL_DLS + RAIL_DLS

# Sanity corridor in MK64 world space (x, z) and expected size, to reject wrong data.
EXPECTED_LENGTH_RANGE = (2300.0, 2900.0)
EXPECTED_WIDTH_RANGE = (80.0, 140.0)
EXPECTED_HEIGHT_RANGE = (130.0, 220.0)

# GBI opcodes (F3DEX as exported by Torch, plus libultraship's OTR extensions).
OP_TRI1 = 0xBF
OP_TRI2 = 0xB1
OP_ENDDL = 0xB8
OP_SETTILE = 0xF5
OP_SETTEXTUREIMAGE_OTR_HASH = 0x20
OP_DL_OTR_HASH = 0x31
OP_VTX_OTR_HASH = 0x32
OP_MARKER = 0x33
TWO_WORD_OPCODES = {OP_SETTEXTUREIMAGE_OTR_HASH, OP_DL_OTR_HASH, OP_VTX_OTR_HASH, OP_MARKER}
G_DL_PUSH = 0x00
G_DL_NOPUSH = 0x01
RENDER_TILE = 0
VERTEX_BUFFER_SIZE = 64
MAX_DL_DEPTH = 8
VTX_SIZE = 16

ACTOR_NAME = "kart64x_ramp"


class TileState:
    def __init__(self):
        self.cms = 0
        self.cmt = 0
        self.masks = 0
        self.maskt = 0


class Vertex:
    def __init__(self, x, y, z, s, t, color):
        self.x = x
        self.y = y
        self.z = z
        self.s = s
        self.t = t
        self.color = color


class Triangle:
    def __init__(self, source_dl, material, vertices):
        self.source_dl = source_dl
        self.material = material
        self.vertices = vertices


class Material:
    """Texture name plus the render-tile addressing it was drawn with."""

    def __init__(self, texture_name, cms, cmt, masks, maskt):
        self.texture_name = texture_name
        self.cms = cms
        self.cmt = cmt
        self.masks = masks
        self.maskt = maskt

    def key(self):
        return (self.texture_name, self.cms, self.cmt, self.masks, self.maskt)


# ---------------------------------------------------------------- display-list walk


class DisplayListWalker:
    def __init__(self, archive):
        self.archive = archive
        self.vertex_cache = {}
        self.triangles = []

    def load_vertices(self, name):
        if name not in self.vertex_cache:
            _, payload = self.archive.read_resource(name, RESOURCE_TYPE_VERTEX)
            (count,) = read_struct("<I", payload, 0, name)
            vertices = []
            for index in range(count):
                offset = 4 + index * VTX_SIZE
                x, y, z, _flag, s, t, r, g, b, a = read_struct("<hhhHhhBBBB", payload, offset, name)
                vertices.append(Vertex(x, y, z, s, t, (r, g, b, a)))
            self.vertex_cache[name] = vertices
        return self.vertex_cache[name]

    def resolve_hash(self, commands, index, what):
        require(index + 1 < len(commands), f"{what}: two-word command truncated")
        high, low = commands[index + 1]
        resource_hash = (high << 32) | low
        name = self.archive.name_for_hash(resource_hash)
        require(name is not None, f"{what}: unknown resource hash 0x{resource_hash:016X}")
        return name

    def walk(self, dl_name, source_label, state=None, depth=0):
        require(depth < MAX_DL_DEPTH, f"{dl_name}: display list nesting too deep")
        if state is None:
            state = {"texture": None, "tile": TileState(), "buffer": [None] * VERTEX_BUFFER_SIZE}
        _, payload = self.archive.read_resource(dl_name, RESOURCE_TYPE_DISPLAY_LIST)
        # payload: gbi version byte + 7 padding bytes, then 8-byte commands (two little-endian u32 words).
        command_bytes = len(payload) - 8
        require(command_bytes >= 0 and command_bytes % 8 == 0, f"{dl_name}: bad command block size")
        commands = [read_struct("<II", payload, 8 + i * 8, dl_name) for i in range(command_bytes // 8)]

        index = 0
        while index < len(commands):
            w0, w1 = commands[index]
            opcode = w0 >> 24
            if opcode == OP_ENDDL:
                break
            if opcode in TWO_WORD_OPCODES:
                is_branch = self.handle_otr_command(opcode, w0, w1, commands, index, dl_name, source_label,
                                                    state, depth)
                if is_branch:
                    break  # gsSPBranchList: the callee replaces the rest of this list
                index += 2
                continue
            if opcode == OP_SETTILE:
                tile_index = (w1 >> 24) & 0x7
                if tile_index == RENDER_TILE:
                    tile = state["tile"]
                    tile.cmt = (w1 >> 18) & 0x3
                    tile.maskt = (w1 >> 14) & 0xF
                    tile.cms = (w1 >> 8) & 0x3
                    tile.masks = (w1 >> 4) & 0xF
                    shift_s = w1 & 0xF
                    shift_t = (w1 >> 10) & 0xF
                    require(shift_s == 0 and shift_t == 0,
                            f"{dl_name}: render tile uses texture shifts ({shift_s}, {shift_t}); not supported")
            elif opcode == OP_TRI1:
                self.add_triangle(w1, state, dl_name, source_label)
            elif opcode == OP_TRI2:
                self.add_triangle(w0, state, dl_name, source_label)
                self.add_triangle(w1, state, dl_name, source_label)
            index += 1

    def handle_otr_command(self, opcode, w0, w1, commands, index, dl_name, source_label, state, depth):
        """Applies one two-word OTR command; returns True if it was a branch (parent list ends)."""
        if opcode == OP_MARKER:
            return False
        name = self.resolve_hash(commands, index, dl_name)
        if opcode == OP_SETTEXTUREIMAGE_OTR_HASH:
            state["texture"] = name
        elif opcode == OP_VTX_OTR_HASH:
            vertex_count = (w0 >> 12) & 0xFF
            end_slot = (w0 >> 1) & 0x7F
            first_slot = end_slot - vertex_count
            byte_offset = w1
            require(byte_offset % VTX_SIZE == 0, f"{dl_name}: unaligned vertex offset {byte_offset}")
            first_vertex = byte_offset // VTX_SIZE
            vertices = self.load_vertices(name)
            last_vertex = first_vertex + vertex_count
            require(0 <= first_slot and end_slot <= VERTEX_BUFFER_SIZE, f"{dl_name}: vertex slots out of range")
            require(last_vertex <= len(vertices), f"{dl_name}: vertex load past end of {name}")
            for offset in range(vertex_count):
                state["buffer"][first_slot + offset] = vertices[first_vertex + offset]
        elif opcode == OP_DL_OTR_HASH:
            branch_flag = (w0 >> 16) & 0xFF
            require(branch_flag in (G_DL_PUSH, G_DL_NOPUSH), f"{dl_name}: unknown G_DL flag {branch_flag}")
            self.walk(name, source_label, state, depth + 1)
            return branch_flag == G_DL_NOPUSH
        return False

    def add_triangle(self, word, state, dl_name, source_label):
        slots = [((word >> shift) & 0xFF) // 2 for shift in (16, 8, 0)]
        vertices = []
        for slot in slots:
            require(slot < VERTEX_BUFFER_SIZE, f"{dl_name}: triangle index {slot} out of range")
            vertex = state["buffer"][slot]
            require(vertex is not None, f"{dl_name}: triangle uses unloaded vertex slot {slot}")
            vertices.append(vertex)
        require(state["texture"] is not None, f"{dl_name}: triangle drawn with no texture set")
        tile = state["tile"]
        material = Material(state["texture"], tile.cms, tile.cmt, tile.masks, tile.maskt)
        self.triangles.append(Triangle(source_label, material, vertices))


def collect_ramp_triangles(archive):
    walker = DisplayListWalker(archive)
    for label in RAMP_DLS:
        walker.walk(PACKED_DL_PREFIX + label, label)
    unique = {}
    for triangle in walker.triangles:
        positions = tuple(sorted((v.x, v.y, v.z) for v in triangle.vertices))
        unique.setdefault(positions, triangle)
    return list(unique.values())


# ---------------------------------------------------------------- model-space transform


class Frame:
    """Maps MK64 world (x, y, z) to ramp model space by a rotation about Y plus a translation."""

    def __init__(self, axis_x, axis_z, origin_x, origin_z, base_y):
        self.axis_x = axis_x
        self.axis_z = axis_z
        self.origin_x = origin_x
        self.origin_z = origin_z
        self.base_y = base_y

    def along(self, x, z):
        return (x - self.origin_x) * self.axis_x + (z - self.origin_z) * self.axis_z

    def across(self, x, z):
        # (along, across) is a proper rotation of (z, x): det = axis_z^2 + axis_x^2 = 1, so no mirroring.
        return (x - self.origin_x) * self.axis_z - (z - self.origin_z) * self.axis_x

    def apply(self, vertex):
        model_x = self.across(vertex.x, vertex.z)
        model_y = vertex.y - self.base_y
        model_z = self.along(vertex.x, vertex.z)
        return (model_x, model_y, model_z)


def principal_axis(points):
    count = len(points)
    mean_x = sum(p[0] for p in points) / count
    mean_z = sum(p[1] for p in points) / count
    sxx = sum((p[0] - mean_x) ** 2 for p in points) / count
    szz = sum((p[1] - mean_z) ** 2 for p in points) / count
    sxz = sum((p[0] - mean_x) * (p[1] - mean_z) for p in points) / count
    angle = 0.5 * math.atan2(2 * sxz, sxx - szz)
    return math.cos(angle), math.sin(angle)


def build_frame(triangles):
    road_vertices = [v for t in triangles if t.source_dl in ROAD_DLS for v in t.vertices]
    all_vertices = [v for t in triangles for v in t.vertices]
    road_points = [(v.x, v.z) for v in road_vertices]
    axis_x, axis_z = principal_axis(road_points)

    # Point the axis uphill: height must grow along it.
    probe = Frame(axis_x, axis_z, 0.0, 0.0, 0.0)
    mean_along = sum(probe.along(v.x, v.z) for v in road_vertices) / len(road_vertices)
    mean_y = sum(v.y for v in road_vertices) / len(road_vertices)
    covariance = sum((probe.along(v.x, v.z) - mean_along) * (v.y - mean_y) for v in road_vertices)
    if covariance < 0:
        axis_x = -axis_x
        axis_z = -axis_z
        probe = Frame(axis_x, axis_z, 0.0, 0.0, 0.0)

    along_values = [probe.along(v.x, v.z) for v in all_vertices]
    across_values = [probe.across(v.x, v.z) for v in all_vertices]
    min_along = min(along_values)
    across_centre = (min(across_values) + max(across_values)) / 2
    base_y = min(v.y for v in all_vertices)
    # World point at (along = min_along, across = centre).
    origin_x = min_along * axis_x + across_centre * axis_z
    origin_z = min_along * axis_z - across_centre * axis_x
    return Frame(axis_x, axis_z, origin_x, origin_z, base_y)


def model_bounds(model_triangles):
    points = [p for t in model_triangles for p in t[1]]
    mins = [min(p[axis] for p in points) for axis in range(3)]
    maxs = [max(p[axis] for p in points) for axis in range(3)]
    return mins, maxs


# ---------------------------------------------------------------- writers

GBI_WRAP_NAMES = {
    0: "G_TX_WRAP | G_TX_NOMIRROR",
    1: "G_TX_WRAP | G_TX_MIRROR",
    2: "G_TX_CLAMP | G_TX_NOMIRROR",
    3: "G_TX_CLAMP | G_TX_MIRROR",
}
TRIANGLES_PER_LOAD = 5  # 15 vertices per gsSPVertex, safe for every microcode


def texture_symbol(texture_name):
    short_name = texture_name.rsplit("/", 1)[-1]
    return f"{ACTOR_NAME}_{short_name}_rgba16", short_name


def write_textures(archive, materials, out_dir):
    """Writes each texture as PNG; returns {name: (width, height, has_transparent_texels)}."""
    info = {}
    for texture_name in sorted({m.texture_name for m in materials}):
        texture = read_texture(archive, texture_name)
        require(texture.texture_type == TEXTURE_TYPE_RGBA16, f"{texture_name}: expected RGBA16")
        rgba = decode_texture_rgba(texture, what=texture_name)
        _, short_name = texture_symbol(texture_name)
        png_path = out_dir / f"{short_name}.rgba16.png"
        write_png(png_path, texture.width, texture.height, rgba)
        alpha_values = rgba[3::4]
        has_transparent_texels = min(alpha_values) < 255
        info[texture_name] = (texture.width, texture.height, has_transparent_texels)
    return info


def format_vertex(position, vertex):
    x, y, z = (int(round(c)) for c in position)
    r, g, b, a = vertex.color
    return f"    {{{{{{{x}, {y}, {z}}}, 0, {{{vertex.s}, {vertex.t}}}, {{0x{r:02X}, 0x{g:02X}, 0x{b:02X}, 0x{a:02X}}}}}}},"


def emit_groups(groups, keys, texture_info, vtx_prefix, vertex_lines):
    """Vertex arrays go to `vertex_lines`; returns the draw commands for these material groups."""
    draw_lines = []
    for group_index, key in enumerate(keys):
        material, entries = groups[key]
        symbol, _ = texture_symbol(material.texture_name)
        width, height, _ = texture_info[material.texture_name]
        cms_name = GBI_WRAP_NAMES[material.cms]
        cmt_name = GBI_WRAP_NAMES[material.cmt]
        draw_lines.append(
            f"    gsDPLoadTextureBlock({symbol}, G_IM_FMT_RGBA, G_IM_SIZ_16b, {width}, {height}, 0, "
            f"{cms_name}, {cmt_name}, {material.masks}, {material.maskt}, G_TX_NOLOD, G_TX_NOLOD),")
        for chunk_index in range(0, len(entries), TRIANGLES_PER_LOAD):
            chunk = entries[chunk_index:chunk_index + TRIANGLES_PER_LOAD]
            vtx_symbol = f"{vtx_prefix}_{group_index}_{chunk_index // TRIANGLES_PER_LOAD}"
            vertex_count = len(chunk) * 3
            vertex_lines.append(f"Vtx {vtx_symbol}[{vertex_count}] = {{")
            for positions, vertices in chunk:
                for position, vertex in zip(positions, vertices):
                    vertex_lines.append(format_vertex(position, vertex))
            vertex_lines += ["};", ""]
            draw_lines.append(f"    gsSPVertex({vtx_symbol}, {vertex_count}, 0),")
            for pair_start in range(0, len(chunk), 2):
                first = pair_start * 3
                if pair_start + 1 < len(chunk):
                    second = first + 3
                    draw_lines.append(
                        f"    gsSP2Triangles({first}, {first + 1}, {first + 2}, 0x0, "
                        f"{second}, {second + 1}, {second + 2}, 0x0),")
                else:
                    draw_lines.append(f"    gsSP1Triangle({first}, {first + 1}, {first + 2}, 0x0),")
    return draw_lines


def display_list(symbol, combine_mode, draw_lines):
    return [
        f"Gfx {symbol}[] = {{",
        "    gsDPPipeSync(),",
        "    gsSPClearGeometryMode(G_LIGHTING | G_CULL_BACK),",
        f"    gsDPSetCombineMode({combine_mode}, {combine_mode}),",
        "    gsSPTexture(0xFFFF, 0xFFFF, 0, G_TX_RENDERTILE, G_ON),",
        *draw_lines,
        "    gsSPTexture(0xFFFF, 0xFFFF, 0, G_TX_RENDERTILE, G_OFF),",
        "    gsDPPipeSync(),",
        "    gsSPSetGeometryMode(G_LIGHTING | G_CULL_BACK),",
        "    gsDPSetCombineMode(G_CC_SHADE, G_CC_SHADE),",
        "    gsSPEndDisplayList(),",
        "};",
        "",
    ]


OPAQUE_DL = f"{ACTOR_NAME}_dl"
CUTOUT_DL = f"{ACTOR_NAME}_dl_cutout"


def write_model(model_triangles, texture_info, out_path):
    """Opaque materials go in `kart64x_ramp_dl` (LAYER_OPAQUE). Materials whose texture has
    transparent texels (the guard rails) go in `kart64x_ramp_dl_cutout`, drawn on LAYER_ALPHA
    (alpha-tested, G_RM_AA_ZB_TEX_EDGE) with G_CC_MODULATERGBA so their holes stay see-through.
    Returns True if a cutout list was written."""
    groups = {}
    for material, positions, vertices in model_triangles:
        groups.setdefault(material.key(), (material, []))[1].append((positions, vertices))

    def is_cutout(key):
        material = groups[key][0]
        return texture_info[material.texture_name][2]

    opaque_keys = [key for key in sorted(groups) if not is_cutout(key)]
    cutout_keys = [key for key in sorted(groups) if is_cutout(key)]

    lines = [
        "// Royal Raceway jump ramp (Mario Kart 64), generated by tools/extract_ramp.py.",
        "// Derived from the user's ROM: never commit.",
        "",
    ]
    for texture_name in sorted(texture_info):
        symbol, short_name = texture_symbol(texture_name)
        lines += [
            f"Texture {symbol}[] = {{",
            f'    #include "actors/{ACTOR_NAME}/{short_name}.rgba16.inc.c"',
            "};",
            "",
        ]

    vertex_lines = []
    opaque_draw = emit_groups(groups, opaque_keys, texture_info, f"{ACTOR_NAME}_vtx", vertex_lines)
    cutout_draw = emit_groups(groups, cutout_keys, texture_info, f"{ACTOR_NAME}_vtx_cutout", vertex_lines)
    lines += vertex_lines
    lines += display_list(OPAQUE_DL, "G_CC_MODULATERGB", opaque_draw)
    has_cutout = bool(cutout_keys)
    if has_cutout:
        lines += display_list(CUTOUT_DL, "G_CC_MODULATERGBA", cutout_draw)
    out_path.write_text("\n".join(lines))
    return has_cutout


def write_geo(out_path, culling_radius, has_cutout):
    cutout_line = [f"        GEO_DISPLAY_LIST(LAYER_ALPHA, {CUTOUT_DL}),"] if has_cutout else []
    lines = [
        "// Royal Raceway jump ramp, generated by tools/extract_ramp.py.",
        f"const GeoLayout {ACTOR_NAME}_geo[] = {{",
        f"    GEO_CULLING_RADIUS({culling_radius}),",
        "    GEO_OPEN_NODE(),",
        f"        GEO_DISPLAY_LIST(LAYER_OPAQUE, {OPAQUE_DL}),",
        *cutout_line,
        "    GEO_CLOSE_NODE(),",
        "    GEO_END(),",
        "};",
        "",
    ]
    out_path.write_text("\n".join(lines))


def write_collision(model_triangles, dimensions, out_path):
    length, width, height = dimensions
    vertex_index = {}
    vertex_list = []
    triangle_list = []
    for _, positions, _ in model_triangles:
        indices = []
        for position in positions:
            key = tuple(int(round(c)) for c in position)
            if key not in vertex_index:
                vertex_index[key] = len(vertex_list)
                vertex_list.append(key)
            indices.append(vertex_index[key])
        is_degenerate = len(set(indices)) < 3
        if not is_degenerate:
            triangle_list.append(indices)

    lines = [
        "// Royal Raceway jump ramp collision, generated by tools/extract_ramp.py.",
        "// Derived from the user's ROM: never commit.",
        f"// Native size (MK64 units): length (Z) {length:.0f}, width (X) {width:.0f}, height (Y) {height:.0f}.",
        "// Model space: low edge centred on the origin, rises toward +Z, base on y = 0.",
        f"const Collision {ACTOR_NAME}_collision[] = {{",
        "    COL_INIT(),",
        f"    COL_VERTEX_INIT({len(vertex_list)}),",
    ]
    lines += [f"    COL_VERTEX({x}, {y}, {z})," for x, y, z in vertex_list]
    lines.append(f"    COL_TRI_INIT(SURFACE_DEFAULT, {len(triangle_list)}),")
    lines += [f"    COL_TRI({a}, {b}, {c})," for a, b, c in triangle_list]
    lines += ["    COL_TRI_STOP(),", "    COL_END(),", "};", ""]
    out_path.write_text("\n".join(lines))


# ---------------------------------------------------------------- debug renders

DL_COLORS = [
    (230, 25, 75), (60, 180, 75), (255, 225, 25), (0, 130, 200), (245, 130, 48), (145, 30, 180),
    (70, 240, 240), (240, 50, 230), (210, 245, 60), (250, 190, 212), (0, 128, 128), (220, 190, 255),
    (170, 110, 40), (255, 250, 200),
]


def render_debug(model_triangles_with_source, debug_dir, dimensions):
    """Side view (Z vs Y, Y exaggerated x3) above a top view (Z vs X), coloured by source DL."""
    length, width, height = dimensions
    scale = 0.5
    vertical_exaggeration = 3
    margin = 20
    side_height = int(height * scale * vertical_exaggeration) + 2 * margin
    top_height = int(width * scale * 2) + 2 * margin
    canvas = Canvas(int(length * scale) + 2 * margin, side_height + top_height, background=(16, 16, 24, 255))
    for source_dl, positions in model_triangles_with_source:
        color = DL_COLORS[RAMP_DLS.index(source_dl) % len(DL_COLORS)] + (255,)
        side_points = [(margin + p[2] * scale, side_height - margin - p[1] * scale * vertical_exaggeration)
                       for p in positions]
        for corner in range(3):
            start = side_points[corner]
            end = side_points[(corner + 1) % 3]
            canvas.line(int(start[0]), int(start[1]), int(end[0]), int(end[1]), color)
        top_centre = side_height + top_height / 2
        top_points = [(margin + p[2] * scale, top_centre + p[0] * scale * 2) for p in positions]
        canvas.fill_triangle(top_points, color)
    path = Path(debug_dir) / "t5-ramp-side-and-top.png"
    canvas.save(path)
    return path


# ---------------------------------------------------------------- main


def extract_ramp(archive, out_dir, debug_dir=None):
    triangles = collect_ramp_triangles(archive)
    require(len(triangles) > 50, f"only {len(triangles)} ramp triangles found")
    frame = build_frame(triangles)

    model_triangles = [(t.material, [frame.apply(v) for v in t.vertices], t.vertices) for t in triangles]
    mins, maxs = model_bounds(model_triangles)
    width = maxs[0] - mins[0]
    height = maxs[1] - mins[1]
    length = maxs[2] - mins[2]
    dimensions = (length, width, height)
    require(EXPECTED_LENGTH_RANGE[0] <= length <= EXPECTED_LENGTH_RANGE[1], f"ramp length {length:.0f} unexpected")
    require(EXPECTED_WIDTH_RANGE[0] <= width <= EXPECTED_WIDTH_RANGE[1], f"ramp width {width:.0f} unexpected")
    require(EXPECTED_HEIGHT_RANGE[0] <= height <= EXPECTED_HEIGHT_RANGE[1], f"ramp height {height:.0f} unexpected")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    texture_info = write_textures(archive, [m for m, _, _ in model_triangles], out_dir)
    has_cutout = write_model(model_triangles, texture_info, out_dir / "model.inc.c")
    half_diagonal = math.sqrt(length * length + width * width + height * height)
    culling_radius = int(math.ceil(half_diagonal))
    write_geo(out_dir / "geo.inc.c", culling_radius, has_cutout)
    write_collision(model_triangles, dimensions, out_dir / "collision.inc.c")

    debug_path = None
    if debug_dir:
        with_source = [(t.source_dl, [frame.apply(v) for v in t.vertices]) for t in triangles]
        debug_path = render_debug(with_source, debug_dir, dimensions)
    return len(triangles), dimensions, debug_path


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--o2r", required=True, help="path to SpaghettiKart's mk64.o2r")
    parser.add_argument("--out-dir", required=True, help="actor folder to write (…/actors/kart64x_ramp)")
    parser.add_argument("--debug-png-dir", help="optional folder for t5-ramp-side-and-top.png")
    args = parser.parse_args()

    try:
        archive = O2RArchive(args.o2r)
        try:
            triangle_count, dimensions, debug_path = extract_ramp(archive, args.out_dir, args.debug_png_dir)
        finally:
            archive.close()
    except (AssetError, zipfile.BadZipFile, UnicodeDecodeError, OSError) as error:
        sys.exit(f"extract_ramp: {type(error).__name__}: {error}")

    length, width, height = dimensions
    print(f"wrote {args.out_dir}: {triangle_count} triangles, length {length:.0f} x width {width:.0f} x height {height:.0f}")
    if debug_path:
        print(f"wrote {debug_path}")


if __name__ == "__main__":
    main()
