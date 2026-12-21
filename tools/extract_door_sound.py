#!/usr/bin/env python3
"""Render SM64's wood-door opening sound (SOUND_GENERAL_OPEN_WOOD_DOOR) from the US ROM as a WAV.

When Mario goes through a warp door (Peach's Castle front door), act_going_through_door
sets the door's interact status 0x10000/0x20000, so the door runs action 1/2, whose
play_door_open_noise plays this sound on the door's first frame (oTimer 0,
src/game/behaviors/door.inc.c). Its close sound at oTimer 70 never plays: the warp
finishes first. MK64 plays the WAV verbatim at the handoff door
(docs/kart64x-contracts.md).

How the game turns the sound ID into audio (US version; sm64coopdx src/audio/):
  * the sound is bank 3 (SOUND_BANK_GENERAL), index 0x04. The sound player
    (sequence 0) starts channel 3 for that bank; its script sets a dynamic table
    (`chan_setdyntable`) and `chan_dyncall`s entry 0x04;
  * that entry selects a sound bank (`chan_setbank`, an index into sequence 0's
    bank set, counted from the back), an instrument (`chan_setinstr`) and starts
    a layer whose script plays notes (large-note mode: `layer_note1`), possibly
    switching instrument between notes (`layer_setinstr`: that note then uses the
    new instrument's sample, envelope and release rate);
  * the instrument (ctl) holds the ADSR envelope, release rate and the sample
    with its tuning; the sample data (tbl) is VADPCM.

Rendering mirrors the US synthesis path, so plain playback at 32000 Hz matches
the game: 240 audio updates per second; the sequence ticks when its tempo
accumulator passes gTempoInternalToExternal; each note reads its sample at
gNoteFrequencies[note] * tuning samples per output sample; per update its
volume is the masked `targetVol` of note_set_vel_pan_reverb, from velocity**2,
channel volume, the ADSR level squared and a centred stereo pan, ramped linearly
within the update. A note that the layer moves past decays at
`releaseRate * 24` per update. Reverb (the castle's echo) is not rendered.

ROM layout (US, verified by parsing before use): the sequence table, the
sequence bank sets (gAlBankSets) and the ctl/tbl sound data. ctl/tbl offsets are
sm64coopdx's assets.json "@sound ctl us" / "@sound tbl us"; the sequence table
and bank sets follow the decomp's US ROM layout.

Usage: python3 -I tools/extract_door_sound.py [--rom roms/sm64.us.z64]
           [--out build/kart64x/sm64-door-open.wav] [--waveform-png out.png]
"""

import argparse
import math
import struct
import sys
import wave
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS_DIR))

from extract_engine_sound import Sample, decode_vadpcm  # noqa: E402
from kart64x_common import AssetError, Canvas, read_bytes, read_struct, require  # noqa: E402

REPO_ROOT = TOOLS_DIR.parent
DEFAULT_ROM = REPO_ROOT / "roms" / "sm64.us.z64"
DEFAULT_OUT = REPO_ROOT / "build" / "kart64x" / "sm64-door-open.wav"

SOUND_BANK_GENERAL = 3
SOUND_INDEX_OPEN_WOOD_DOOR = 0x04
SOUND_PLAYER_SEQUENCE = 0

# US ROM layout.
SEQUENCE_TABLE_OFFSET = 0x7B0860
SEQUENCE_TABLE_MAGIC = 3
SEQUENCE_COUNT = 35
BANK_SETS_OFFSET = 0x7CC620
CTL_OFFSET = 0x57B720
CTL_SIZE = 97856
CTL_MAGIC = 1
TBL_OFFSET = 0x593560
TBL_SIZE = 2216704
TBL_MAGIC = 2
CTL_BANK_HEADER_SIZE = 16

# US audio engine constants.
OUTPUT_RATE = 32000
UPDATES_PER_SECOND = 240  # 4 updates per 60 Hz frame (heap.c: samplesPerFrameTarget / 160 + 1)
TEMPO_BPM = 120  # seq_settempo in the sound player; also the default
TATUMS_PER_BEAT = 48
UPDATES_PER_FRAME = 4
TEMPO_INTERNAL_TO_EXTERNAL = int(UPDATES_PER_FRAME * 2880000.0 / TATUMS_PER_BEAT / 16.713)  # 14360
NOTE_FREQUENCY_UNITY_INDEX = 39
FIRST_HALVED_NOTE_FREQUENCY = 117
FREQUENCY_CAP = 3.99992
ADSR_VOLUME_SCALE = 4.3498e-5  # process_notes: scale *= 4.3498e-5 (~1 / 23000)
RELEASE_RATE_MULTIPLIER = 24  # seq_channel_layer_decay_release_internal (US)
ADSR_DISABLE_THRESHOLD = 100
TARGET_VOLUME_MASK = 0x7F00  # note_set_vel_pan_reverb: & ~0x80FF
MIXER_FULL_SCALE = 32768.0  # aEnvMixer multiplies by vol >> 15; master gVolume is 0x7FFF
# gStereoPanVolume for a centred sound (pan 0.5 -> index 63; right uses 127 - 63).
STEREO_PAN_VOLUME_LEFT = 0.711614
STEREO_PAN_VOLUME_RIGHT = 0.695866
CHANNEL_VOLUME = 1.0  # get_sound_volume() for a sound next to the camera
CHANNEL_FREQ_SCALE = 1.0  # get_sound_freq_scale() for a sound next to the camera

VADPCM_FRAME_BYTES = 9
MAX_SCRIPT_STEPS = 256
TRIM_THRESHOLD = 2  # trailing samples quieter than this (16-bit LSBs) are dropped
LANCZOS_LOBES = 6

# ---------------------------------------------------------------- ROM tables


def parse_seqfile(rom, base, size, magic, what):
    """ctl / tbl / sequence table header: u16 magic, u16 count, then (u32 offset, u32 length)."""
    table = read_bytes(rom, base, size, what)
    found_magic, count = read_struct(">HH", table, 0, what)
    require(found_magic == magic, f"{what}: magic {found_magic}, expected {magic} (wrong ROM offset?)")
    require(0 < count <= 256, f"{what}: bad entry count {count}")
    entries = []
    for index in range(count):
        entry_position = 4 + index * 8
        offset, length = read_struct(">II", table, entry_position, what)
        entry_end = offset + length
        require(entry_end <= size, f"{what}: entry {index} past end")
        entries.append((offset, length))
    first_data = (4 + count * 8 + 15) & ~15
    require(entries[0][0] == first_data, f"{what}: first entry at 0x{entries[0][0]:X}, expected 0x{first_data:X}")
    return table, entries


def load_sound_player(rom):
    available = len(rom) - SEQUENCE_TABLE_OFFSET
    _, entries = parse_seqfile(rom, SEQUENCE_TABLE_OFFSET, available, SEQUENCE_TABLE_MAGIC, "sequence table")
    require(len(entries) == SEQUENCE_COUNT, f"sequence table: {len(entries)} sequences, expected {SEQUENCE_COUNT}")
    offset, length = entries[SOUND_PLAYER_SEQUENCE]
    start = SEQUENCE_TABLE_OFFSET + offset
    return read_bytes(rom, start, length, "sound player sequence")


def resolve_set_bank(rom, sequence_id, bank_slot):
    """chan_setbank: index from the back of the sequence's bank set (seqplayer.c, case 0xc6)."""
    (first_offset,) = read_struct(">H", rom, BANK_SETS_OFFSET, "bank sets")
    require(first_offset == SEQUENCE_COUNT * 2, f"bank sets: first offset 0x{first_offset:X} (wrong ROM offset?)")
    set_pointer = BANK_SETS_OFFSET + sequence_id * 2
    (set_offset,) = read_struct(">H", rom, set_pointer, "bank sets")
    set_start = BANK_SETS_OFFSET + set_offset
    (bank_count,) = read_struct(">B", rom, set_start, "bank set")
    require(0 < bank_count <= 16 and bank_slot < bank_count, f"bank set: slot {bank_slot} of {bank_count}")
    banks_start = set_start + 1
    banks_reversed = read_bytes(rom, banks_start, bank_count, "bank set")
    bank_position = set_start + bank_count - bank_slot
    (bank,) = read_struct(">B", rom, bank_position, "bank set")
    banks_in_json_order = list(reversed(banks_reversed))
    return bank, banks_in_json_order


# ---------------------------------------------------------------- sequence scripts (US semantics)


class Script:
    def __init__(self, data):
        self.data = data

    def u8(self, offset):
        return read_struct(">B", self.data, offset, "sequence")[0]

    def s8(self, offset):
        return read_struct(">b", self.data, offset, "sequence")[0]

    def u16(self, offset):
        return read_struct(">H", self.data, offset, "sequence")[0]

    def var_length(self, offset):
        """m64_read_compressed_u16: returns (value, bytes consumed)."""
        first = self.u8(offset)
        if first & 0x80:
            second = self.u8(offset + 1)
            return ((first & 0x7F) << 8) | second, 2
        return first, 1


# Sequence-level commands that can precede seq_startchannel in the sound player header.
SEQ_OP_LENGTHS = {0xD3: 2, 0xD5: 2, 0xD7: 3, 0xD6: 3}
SEQ_OP_SETVOL = 0xDB
SEQ_OP_SETTEMPO = 0xDD
SEQ_FULL_VOLUME = 127
SEQ_OP_TRANSPOSE = 0xDF
SEQ_OP_TRANSPOSE_RELATIVE = 0xDE
SEQ_OP_START_CHANNEL = 0x90


def find_channel_script(script, channel):
    """Linear walk of the sequence header to `seq_startchannel <channel>`: (offset, transposition)."""
    transposition = 0
    offset = 0
    for _ in range(MAX_SCRIPT_STEPS):
        opcode = script.u8(offset)
        if opcode == SEQ_OP_START_CHANNEL + channel:
            return script.u16(offset + 1), transposition
        if SEQ_OP_START_CHANNEL <= opcode < SEQ_OP_START_CHANNEL + 16:
            offset += 3
        elif opcode == SEQ_OP_TRANSPOSE:
            transposition = script.s8(offset + 1)
            offset += 2
        elif opcode == SEQ_OP_SETTEMPO:
            tempo = script.u8(offset + 1)
            require(tempo == TEMPO_BPM, f"seq header: tempo {tempo} BPM, the render assumes {TEMPO_BPM}")
            offset += 2
        elif opcode == SEQ_OP_SETVOL:
            volume = script.u8(offset + 1)
            require(volume == SEQ_FULL_VOLUME, f"seq header: volume {volume}, the render assumes {SEQ_FULL_VOLUME}")
            offset += 2
        elif opcode == SEQ_OP_TRANSPOSE_RELATIVE:
            transposition += script.s8(offset + 1)
            offset += 2
        else:
            require(opcode in SEQ_OP_LENGTHS, f"seq header: unexpected opcode 0x{opcode:02X} at 0x{offset:X}")
            offset += SEQ_OP_LENGTHS[opcode]
    raise AssetError(f"seq header: no startchannel {channel}")


# Channel commands (seqplayer.c, sequence_channel_process_script, US).
CHAN_OP_SETINSTR = 0xC1
CHAN_OP_SETDYNTABLE = 0xC2
CHAN_OP_SETBANK = 0xC6
CHAN_OP_LARGENOTESOFF = 0xC3
CHAN_OP_LARGENOTESON = 0xC4
CHAN_OP_TRANSPOSE = 0xDB
CHAN_OP_DYNCALL = 0xE4
CHAN_OP_JUMP = 0xFB
CHAN_OP_END = 0xFF
# 0xDF chan_setvol is skipped: update_game_sound (external.c) overwrites the channel volume every frame.
CHAN_OP_LENGTHS = {0xC8: 2, 0xDF: 2, 0xC9: 2, 0xCA: 2, 0xCC: 2, 0xD0: 2, 0xD4: 2, 0xDC: 2, 0xDD: 2,
                   0xE9: 2, 0xF5: 3, 0xF9: 3, 0xFA: 3, 0xFE: 1}
# Channel commands that would change pitch or the envelope; not modelled, so refuse them.
CHAN_OPS_UNSUPPORTED = {0xD3: "pitch bend", 0xD7: "vibrato", 0xD8: "vibrato", 0xD9: "decay/release",
                        0xDA: "envelope", 0xDE: "freq scale", 0xE0: "volume scale", 0xE1: "vibrato",
                        0xE2: "vibrato", 0xE3: "vibrato delay"}
# Low commands (< 0xC0) by high nibble: 0x0X testlayer, 0x6X priority/ioread, 0x7X iowrite, 0x8X ioread,
# 0x9X setlayer, 0xAX freelayer, ...
CHAN_LOW_OP_LENGTHS = {0x00: 1, 0x10: 3, 0x20: 1, 0x30: 2, 0x40: 2, 0x50: 1, 0x60: 1, 0x70: 1, 0x80: 1,
                       0x90: 3, 0xA0: 1, 0xB0: 1}
CHAN_OP_SETLAYER_NIBBLE = 0x90


def channel_op_length(opcode, offset, what):
    if opcode < 0xC0:
        return CHAN_LOW_OP_LENGTHS[opcode & 0xF0]
    require(opcode not in CHAN_OPS_UNSUPPORTED,
            f"{what}: {CHAN_OPS_UNSUPPORTED.get(opcode)} command 0x{opcode:02X} at 0x{offset:X} is not modelled")
    require(opcode in CHAN_OP_LENGTHS, f"{what}: unexpected opcode 0x{opcode:02X} at 0x{offset:X}")
    return CHAN_OP_LENGTHS[opcode]



class ChannelState:
    def __init__(self):
        self.dyntable = None
        self.transposition = 0
        self.large_notes = False  # seqplayer.c: channels start in short-note mode
        self.bank_slot = None
        self.instrument = None
        self.layer = None


def walk_channel(script, offset, state, what, stop_at_dyncall):
    """Follows a channel script (unconditional jumps taken, conditional branches not) until
    `chan_dyncall` (stop_at_dyncall) or `chan_end`, recording the state the sound depends on."""
    for _ in range(MAX_SCRIPT_STEPS):
        opcode = script.u8(offset)
        if opcode == CHAN_OP_DYNCALL and stop_at_dyncall:
            require(state.dyntable is not None, f"{what}: dyncall before setdyntable")
            return
        if opcode == CHAN_OP_END:
            require(not stop_at_dyncall, f"{what}: ended before dyncall")
            return
        if opcode == CHAN_OP_JUMP:
            offset = script.u16(offset + 1)
        elif opcode == CHAN_OP_SETDYNTABLE:
            state.dyntable = script.u16(offset + 1)
            offset += 3
        elif opcode == CHAN_OP_SETINSTR:
            state.instrument = script.u8(offset + 1)
            offset += 2
        elif opcode == CHAN_OP_SETBANK:
            state.bank_slot = script.u8(offset + 1)
            offset += 2
        elif opcode == CHAN_OP_TRANSPOSE:
            state.transposition = script.s8(offset + 1)
            offset += 2
        elif opcode in (CHAN_OP_LARGENOTESOFF, CHAN_OP_LARGENOTESON):
            state.large_notes = opcode == CHAN_OP_LARGENOTESON
            offset += 1
        elif (opcode & 0xF0) == CHAN_OP_SETLAYER_NIBBLE and not stop_at_dyncall:
            layer_index = opcode & 0x0F
            require(layer_index == 0 and state.layer is None, f"{what}: only a single layer 0 is modelled")
            state.layer = script.u16(offset + 1)
            offset += 3
        else:
            offset += channel_op_length(opcode, offset, what)
    raise AssetError(f"{what}: script too long")


# Layer commands (seqplayer.c, seq_channel_layer_process_script, large-note mode).
LAYER_OP_DELAY = 0xC0
LAYER_OP_TRANSPOSE = 0xC2
LAYER_OP_SETINSTR = 0xC6
LAYER_OP_SETPAN = 0xCA
LAYER_OP_END = 0xFF
NOTE_KIND_MASK = 0xC0
NOTE_KIND_NOTE0 = 0x00
NOTE_KIND_NOTE1 = 0x40
NOTE_KIND_NOTE2 = 0x80


class NoteEvent:
    def __init__(self, start_tick, length_ticks, semitone, velocity, instrument):
        self.start_tick = start_tick
        self.length_ticks = length_ticks
        self.semitone = semitone
        self.velocity = velocity
        self.instrument = instrument


def read_layer_notes(script, offset, base_transposition, channel_instrument):
    """Returns the layer's notes. Each note plays from its tick until the layer's next command
    runs `length_ticks` later (noteDuration 0: no early release)."""
    notes = []
    tick = 0
    transposition = 0
    instrument = channel_instrument
    play_percentage = None
    for _ in range(MAX_SCRIPT_STEPS):
        opcode = script.u8(offset)
        if opcode == LAYER_OP_END:
            return notes, tick
        if opcode == LAYER_OP_DELAY:
            delay, consumed = script.var_length(offset + 1)
            tick += delay
            offset += 1 + consumed
            continue
        if opcode == LAYER_OP_TRANSPOSE:
            transposition = script.s8(offset + 1)
            offset += 2
            continue
        if opcode == LAYER_OP_SETINSTR:
            # US: layer_setinstr loads the instrument and its envelope/release into the layer, so
            # later notes use them (note_init / decay prefer the layer's ADSR when its release != 0).
            # Values >= 127 (drums, synthetic waves) leave it unchanged; not modelled.
            layer_instrument = script.u8(offset + 1)
            require(layer_instrument < 0x7F, f"layer script: setinstr 0x{layer_instrument:02X} is not modelled")
            instrument = layer_instrument
            offset += 2
            continue
        if opcode == LAYER_OP_SETPAN:
            offset += 2  # the sound is rendered centred
            continue
        require(opcode < 0xC0, f"layer script: unsupported opcode 0x{opcode:02X} at 0x{offset:X}")
        kind = opcode & NOTE_KIND_MASK
        semitone = opcode - kind + base_transposition + transposition
        if kind == NOTE_KIND_NOTE2:
            require(play_percentage is not None, "layer script: note2 before any play percentage")
            velocity, note_duration = read_struct(">BB", script.data, offset + 1, "layer note2")
            offset += 3
        else:
            play_percentage, consumed = script.var_length(offset + 1)
            velocity_offset = offset + 1 + consumed
            velocity = script.u8(velocity_offset)
            has_duration = kind == NOTE_KIND_NOTE0
            note_duration = script.u8(velocity_offset + 1) if has_duration else 0
            offset = velocity_offset + (2 if has_duration else 1)
        require(note_duration == 0, "layer script: notes with an early-release duration are not modelled")
        # gNoteFrequencies[117..127] are stored at half value (data.c); the render uses 2**((n-39)/12).
        require(0 <= semitone < FIRST_HALVED_NOTE_FREQUENCY, f"layer script: semitone {semitone} out of range")
        notes.append(NoteEvent(tick, play_percentage, semitone, velocity, instrument))
        tick += play_percentage
    raise AssetError("layer script: too long")


def locate_sound(sequence, bank, index):
    script = Script(sequence)
    channel_offset, seq_transposition = find_channel_script(script, bank)
    channel = ChannelState()
    walk_channel(script, channel_offset, channel, "channel script", stop_at_dyncall=True)
    entry_offset = channel.dyntable + 2 * index
    sound_offset = script.u16(entry_offset)
    walk_channel(script, sound_offset, channel, "sound script", stop_at_dyncall=False)
    require(channel.bank_slot is not None, "sound script: no setbank")
    require(channel.instrument is not None and channel.instrument < 0x7F, "sound script: no instrument")
    require(channel.layer is not None, "sound script: no setlayer")
    require(channel.large_notes, "channel: short-note mode is not modelled (the layer is parsed as large notes)")
    base_transposition = seq_transposition + channel.transposition
    notes, end_tick = read_layer_notes(script, channel.layer, base_transposition, channel.instrument)
    require(notes, "layer script: no notes")
    return {
        "channel_script": channel_offset,
        "dyntable": channel.dyntable,
        "sound_script": sound_offset,
        "layer_script": channel.layer,
        "bank_slot": channel.bank_slot,
        "notes": notes,
        "end_tick": end_tick,
    }


# ---------------------------------------------------------------- ctl / tbl


class Instrument:
    def __init__(self, range_lo, range_hi, release_rate, envelope, sounds):
        self.range_lo = range_lo
        self.range_hi = range_hi
        self.release_rate = release_rate
        self.envelope = envelope
        self.sounds = sounds  # [low, normal, high]: (sample address, tuning) or None

    def sound_for(self, semitone):
        """US: below range -> low, up to range_hi -> normal, else high."""
        slot = 0 if semitone < self.range_lo else (1 if semitone <= self.range_hi else 2)
        sound = self.sounds[slot]
        require(sound is not None, f"instrument has no sound for semitone {semitone}")
        return sound


ADSR_DISABLE = 0
ADSR_HANG = -1
ADSR_GOTO = -2
ADSR_RESTART = -3
ADSR_TERMINATORS = (ADSR_DISABLE, ADSR_HANG, ADSR_GOTO, ADSR_RESTART)
MAX_ENVELOPE_POINTS = 32


def parse_envelope(bank_data, address):
    points = []
    for index in range(MAX_ENVELOPE_POINTS):
        point_address = address + index * 4
        delay, argument = read_struct(">hH", bank_data, point_address, "envelope")
        points.append((delay, argument))
        if delay in ADSR_TERMINATORS:
            return points
    raise AssetError("envelope: no terminator")


class SoundBank:
    def __init__(self, rom, bank_index):
        ctl, ctl_entries = parse_seqfile(rom, CTL_OFFSET, CTL_SIZE, CTL_MAGIC, "ctl")
        _, tbl_entries = parse_seqfile(rom, TBL_OFFSET, TBL_SIZE, TBL_MAGIC, "tbl")
        require(len(ctl_entries) == len(tbl_entries), "ctl and tbl bank counts differ")
        require(bank_index < len(ctl_entries), f"ctl: no bank {bank_index}")
        ctl_offset, ctl_length = ctl_entries[bank_index]
        entry = read_bytes(ctl, ctl_offset, ctl_length, "ctl bank")
        self.instrument_count, self.drum_count, _shared = read_struct(">III", entry, 0, "ctl bank header")
        require(self.instrument_count <= 128, "ctl bank: bad instrument count")
        self.data = entry[CTL_BANK_HEADER_SIZE:]
        tbl_offset, tbl_length = tbl_entries[bank_index]
        self.samples = read_bytes(rom, TBL_OFFSET + tbl_offset, tbl_length, "tbl bank")
        self.index = bank_index
        self.bank_count = len(ctl_entries)

    def instrument(self, index):
        require(index < self.instrument_count, f"bank {self.index}: no instrument {index}")
        pointer_address = 4 + index * 4
        (address,) = read_struct(">I", self.data, pointer_address, "instrument list")
        require(address != 0, f"bank {self.index}: instrument {index} is empty")
        _loaded, range_lo, range_hi, release_rate, envelope_address = read_struct(">BBBBI", self.data, address,
                                                                                  "instrument")
        sounds = []
        for slot in range(3):
            sound_address = address + 8 + slot * 8
            sample_address, tuning = read_struct(">If", self.data, sound_address, "instrument sound")
            sounds.append((sample_address, tuning) if sample_address != 0 else None)
        envelope = parse_envelope(self.data, envelope_address)
        return Instrument(range_lo, range_hi, release_rate, envelope, sounds)

    def sample(self, sample_address):
        """US sample header: u32 zero, u32 tbl address, u32 loop, u32 book, u32 size."""
        zero, address, loop_address, book_address, size = read_struct(">IIIII", self.data, sample_address, "sample")
        require(zero == 0 and loop_address != 0 and book_address != 0, "sample: bad header")
        loop_start, loop_end, loop_count, _pad = read_struct(">IIiI", self.data, loop_address, "loop")
        loop_state = list(read_struct(">16h", self.data, loop_address + 16, "loop state")) if loop_count else []
        order, predictor_count = read_struct(">ii", self.data, book_address, "book")
        require(1 <= order <= 8 and 1 <= predictor_count <= 16, f"book: bad shape {order}x{predictor_count}")
        table_count = order * predictor_count * 8
        table_address = book_address + 8
        book = list(read_struct(f">{table_count}h", self.data, table_address, "book"))
        whole_frames = size - (size % VADPCM_FRAME_BYTES)  # the stored size may carry one pad byte
        data = read_bytes(self.samples, address, whole_frames, "sample data")
        label = f"bank 0x{self.index:02X} sample @tbl+0x{address:X}"
        sample = Sample(loop_start, loop_end, loop_count, loop_state, order, predictor_count, book, data, label)
        sample.tbl_address = address
        return sample


# ---------------------------------------------------------------- US ADSR (effects.c adsr_update)

ADSR_STATE_DISABLED = 0
ADSR_STATE_INITIAL = 1
ADSR_STATE_START_LOOP = 2
ADSR_STATE_LOOP = 3
ADSR_STATE_FADE = 4
ADSR_STATE_HANG = 5
ADSR_STATE_DECAY = 6
ADSR_STATE_RELEASE = 7
ADSR_STATE_SUSTAIN = 8
ADSR_ACTION_DECAY = 0x20


def c_div(numerator, denominator):
    """C integer division (truncates toward zero)."""
    quotient = abs(numerator) // abs(denominator)
    same_sign = (numerator >= 0) == (denominator > 0)
    return quotient if same_sign else -quotient


class Adsr:
    """Integer US ADSR. update() returns the level (0..32767) used for this audio update."""

    def __init__(self, envelope):
        self.envelope = envelope
        self.state = ADSR_STATE_INITIAL
        self.action = 0
        self.current = 0
        self.current_hi_res = 0
        self.velocity = 0
        self.delay = 0
        self.env_index = 0
        self.fade_out_velocity = 0

    def decay(self, release_rate):
        self.action |= ADSR_ACTION_DECAY
        self.fade_out_velocity = release_rate * RELEASE_RATE_MULTIPLIER  # channel sustain is 0

    def update(self):
        if self.state == ADSR_STATE_DISABLED:
            return 0
        if self.state == ADSR_STATE_INITIAL:
            self.current = 0
            self.state = ADSR_STATE_START_LOOP
        if self.state == ADSR_STATE_START_LOOP:
            self.env_index = 0
            self.current_hi_res = self.current << 16
            self.state = ADSR_STATE_LOOP
        if self.state == ADSR_STATE_LOOP:
            delay, argument = self.envelope[self.env_index]
            if delay == ADSR_DISABLE:
                self.state = ADSR_STATE_DISABLED
            elif delay == ADSR_HANG:
                self.state = ADSR_STATE_HANG
            elif delay == ADSR_GOTO:
                self.env_index = argument
            elif delay == ADSR_RESTART:
                self.state = ADSR_STATE_INITIAL
            else:
                self.delay = delay
                level_step = (argument - self.current) << 16
                self.velocity = c_div(level_step, delay)
                self.state = ADSR_STATE_FADE
                self.env_index += 1
        if self.state == ADSR_STATE_FADE:
            self.current_hi_res += self.velocity
            self.current = self.current_hi_res >> 16
            self.delay -= 1
            if self.delay <= 0:
                self.state = ADSR_STATE_LOOP
        elif self.state in (ADSR_STATE_DECAY, ADSR_STATE_RELEASE):
            self.current -= self.fade_out_velocity
            if self.current < ADSR_DISABLE_THRESHOLD:
                self.current = 0
                self.state = ADSR_STATE_DISABLED
        if self.action & ADSR_ACTION_DECAY:
            self.state = ADSR_STATE_DECAY
            self.action &= ~ADSR_ACTION_DECAY
        return self.current


# ---------------------------------------------------------------- rendering


def tick_updates(tick_count):
    """Audio update index of each sequence tick; update 0 holds tick 0 (the sound's start)."""
    tempo = TEMPO_BPM * TATUMS_PER_BEAT
    accumulator = TEMPO_INTERNAL_TO_EXTERNAL - tempo  # so the first update ticks
    updates = []
    update = 0
    while len(updates) < tick_count:
        accumulator += tempo
        if accumulator >= TEMPO_INTERNAL_TO_EXTERNAL:
            accumulator -= TEMPO_INTERNAL_TO_EXTERNAL
            updates.append(update)
        update += 1
    return updates


def update_start_sample(update):
    return (update * OUTPUT_RATE) // UPDATES_PER_SECOND


def target_volume(note_velocity, adsr_level, pan_volume):
    """note_set_vel_pan_reverb (US) for one stereo side, as an aEnvMixer gain."""
    scale = adsr_level * ADSR_VOLUME_SCALE
    velocity = max(note_velocity * scale * scale, 0.0)
    masked = (int(velocity * pan_volume) & 0xFFFF) & TARGET_VOLUME_MASK
    return masked / MIXER_FULL_SCALE


def note_gain(note_velocity, adsr_level):
    """Mono gain: mean of the left and right gains of a centred sound."""
    left = target_volume(note_velocity, adsr_level, STEREO_PAN_VOLUME_LEFT)
    right = target_volume(note_velocity, adsr_level, STEREO_PAN_VOLUME_RIGHT)
    return (left + right) / 2.0


def lanczos(x, lobes):
    if x == 0.0:
        return 1.0
    if abs(x) >= lobes:
        return 0.0
    pi_x = math.pi * x
    return lobes * math.sin(pi_x) * math.sin(pi_x / lobes) / (pi_x * pi_x)


def sample_at(pcm, position, step):
    """Band-limited read of pcm at a fractional position (anti-aliased when step > 1)."""
    cutoff = min(1.0, 1.0 / step)
    reach = int(math.ceil(LANCZOS_LOBES / cutoff))
    centre = int(math.floor(position))
    total = 0.0
    for index in range(max(centre - reach + 1, 0), min(centre + reach + 1, len(pcm))):
        distance = (position - index) * cutoff
        total += pcm[index] * lanczos(distance, LANCZOS_LOBES) * cutoff
    return total


def render_note(mix, pcm, play_end, step, start_update, decay_update, note_velocity, release_rate, envelope):
    adsr = Adsr(envelope)
    previous_gain = 0.0
    update = start_update
    start_sample = update_start_sample(start_update)
    while True:
        if update == decay_update:
            adsr.decay(release_rate)
        if adsr.state == ADSR_STATE_DISABLED:
            return
        level = adsr.update()
        gain = note_gain(note_velocity, level)
        chunk_start = update_start_sample(update)
        chunk_end = update_start_sample(update + 1)
        chunk_length = chunk_end - chunk_start
        for out_index in range(chunk_start, chunk_end):
            position = (out_index - start_sample) * step
            if position >= play_end:
                return  # a one-shot sample stops at loop.end
            ramp = (out_index - chunk_start + 1) / chunk_length
            ramped_gain = previous_gain + (gain - previous_gain) * ramp
            value = sample_at(pcm, position, step)
            if out_index >= len(mix):
                mix.extend([0.0] * (out_index + 1 - len(mix)))
            mix[out_index] += value * ramped_gain
        previous_gain = gain
        update += 1


def render(rom):
    sequence = load_sound_player(rom)
    found = locate_sound(sequence, SOUND_BANK_GENERAL, SOUND_INDEX_OPEN_WOOD_DOOR)
    bank_index, bank_set = resolve_set_bank(rom, SOUND_PLAYER_SEQUENCE, found["bank_slot"])
    bank = SoundBank(rom, bank_index)
    end_tick = found["end_tick"]
    updates = tick_updates(end_tick + 1)

    mix = []
    rendered_notes = []
    decoded_cache = {}
    for note in found["notes"]:
        instrument = bank.instrument(note.instrument)
        sample_address, tuning = instrument.sound_for(note.semitone)
        # A release rate of 0 would make the game fall back to the channel's ADSR; not modelled.
        require(instrument.release_rate != 0, f"instrument {note.instrument}: release rate 0 is not modelled")
        if sample_address not in decoded_cache:
            sample = bank.sample(sample_address)
            decoded_cache[sample_address] = (sample, decode_vadpcm(sample))
        sample, pcm = decoded_cache[sample_address]
        require(sample.loop_count == 0, f"{sample.name}: looping samples are not modelled")
        play_end = min(sample.loop_end, len(pcm))
        frequency = 2.0 ** ((note.semitone - NOTE_FREQUENCY_UNITY_INDEX) / 12.0) * tuning * CHANNEL_FREQ_SCALE
        capped = min(frequency, FREQUENCY_CAP)
        step = int(capped * 32768.0) / 32768.0  # resamplingRateFixedPoint
        velocity_square = note.velocity * note.velocity
        note_velocity = velocity_square * CHANNEL_VOLUME
        start_update = updates[note.start_tick]
        decay_tick = note.start_tick + note.length_ticks
        decay_update = updates[decay_tick]
        render_note(mix, pcm, play_end, step, start_update, decay_update, note_velocity,
                    instrument.release_rate, instrument.envelope)
        native_rate = tuning * OUTPUT_RATE
        start_seconds = update_start_sample(start_update) / OUTPUT_RATE
        decay_seconds = update_start_sample(decay_update) / OUTPUT_RATE
        sample_seconds = play_end / (step * OUTPUT_RATE)
        rendered_notes.append({
            "semitone": note.semitone, "velocity": note.velocity, "ticks": note.length_ticks,
            "instrument": note.instrument, "sample": sample, "tuning": tuning, "step": step,
            "native_rate": native_rate, "release_rate": instrument.release_rate,
            "envelope": instrument.envelope, "start_seconds": start_seconds,
            "decay_seconds": decay_seconds, "sample_seconds": sample_seconds,
        })

    rounded = [int(round(value)) for value in mix]
    peak_before_trim = max((abs(value) for value in rounded), default=0)
    require(peak_before_trim <= 32767, f"render clips (peak {peak_before_trim})")
    last_audible = max((index for index, value in enumerate(rounded) if abs(value) >= TRIM_THRESHOLD), default=-1)
    trimmed = rounded[:last_audible + 1]
    require(trimmed, "render is silent")
    return trimmed, {
        **found,
        "bank_index": bank_index,
        "bank_set": bank_set,
        "bank_count": bank.bank_count,
        "notes": rendered_notes,
        "decoded": decoded_cache,
    }


# ---------------------------------------------------------------- output


def write_wav(path, samples, rate):
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    frames = struct.pack(f"<{len(samples)}h", *samples)
    with wave.open(str(out_path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(frames)


WAVEFORM_WIDTH = 1200
WAVEFORM_HEIGHT = 300
WAVEFORM_BACKGROUND = (255, 255, 255, 255)
WAVEFORM_AXIS = (200, 200, 200, 255)
WAVEFORM_TRACE = (40, 90, 200, 255)
WAVEFORM_MARKER = (220, 60, 40, 255)
WAVEFORM_TICK_SECONDS = 0.05  # bottom ticks every 50 ms (long every 100 ms); top red ticks: note on/decay


def write_waveform_png(path, samples, rate, markers):
    """Min/max envelope per pixel column, full scale = ±32768; markers are times in seconds."""
    canvas = Canvas(WAVEFORM_WIDTH, WAVEFORM_HEIGHT, WAVEFORM_BACKGROUND)
    middle = WAVEFORM_HEIGHT // 2
    half_height = WAVEFORM_HEIGHT / 2 - 2
    canvas.line(0, middle, WAVEFORM_WIDTH - 1, middle, WAVEFORM_AXIS)
    samples_per_column = len(samples) / WAVEFORM_WIDTH
    for column in range(WAVEFORM_WIDTH):
        first = int(column * samples_per_column)
        last = max(int((column + 1) * samples_per_column), first + 1)
        window = samples[first:last]
        if not window:
            continue
        highest = max(window)
        lowest = min(window)
        top = middle - int(highest / 32768 * half_height)
        bottom = middle - int(lowest / 32768 * half_height)
        canvas.line(column, top, column, bottom, WAVEFORM_TRACE)
    duration = len(samples) / rate
    tick_count = int(duration / WAVEFORM_TICK_SECONDS) + 1
    for tick in range(tick_count):
        x = int(tick * WAVEFORM_TICK_SECONDS / duration * (WAVEFORM_WIDTH - 1))
        is_major = tick % 2 == 0
        tick_height = 12 if is_major else 6
        canvas.line(x, WAVEFORM_HEIGHT - 1 - tick_height, x, WAVEFORM_HEIGHT - 1, WAVEFORM_AXIS)
    for seconds in markers:
        x = int(seconds / duration * (WAVEFORM_WIDTH - 1))
        canvas.line(x, 0, x, 12, WAVEFORM_MARKER)
    canvas.save(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rom", default=str(DEFAULT_ROM), help=f"SM64 US .z64 ROM (default {DEFAULT_ROM})")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help=f"output WAV (default {DEFAULT_OUT})")
    parser.add_argument("--waveform-png", help="optional path for a waveform image of the output")
    args = parser.parse_args()

    try:
        rom = Path(args.rom).read_bytes()
        samples, info = render(rom)
        write_wav(args.out, samples, OUTPUT_RATE)
        if args.waveform_png:
            markers = [note["start_seconds"] for note in info["notes"]]
            markers += [note["decay_seconds"] for note in info["notes"]]
            write_waveform_png(args.waveform_png, samples, OUTPUT_RATE, markers)
    except (AssetError, OSError) as error:
        sys.exit(f"extract_door_sound: {type(error).__name__}: {error}")

    peak = max(abs(value) for value in samples)
    peak_dbfs = 20 * math.log10(peak / 32768)
    print(f"wrote {args.out}: {len(samples)} samples, {len(samples) / OUTPUT_RATE:.3f} s at {OUTPUT_RATE} Hz, "
          f"peak {peak} ({peak_dbfs:.1f} dBFS)")
    print(f"  sound player: channel {SOUND_BANK_GENERAL} script 0x{info['channel_script']:X}, dyntable "
          f"0x{info['dyntable']:X}, sound 0x{info['sound_script']:X}, layer 0x{info['layer_script']:X}")
    print(f"  setbank {info['bank_slot']} -> ctl bank 0x{info['bank_index']:02X} (bank set {info['bank_set']})")
    for note in info["notes"]:
        sample = note["sample"]
        print(f"  note {note['semitone']} vel {note['velocity']} for {note['ticks']} ticks: instrument "
              f"{note['instrument']}, {sample.name}, tuning {note['tuning']:.6f} (native "
              f"{note['native_rate']:.0f} Hz), step {note['step']:.5f}, release {note['release_rate']}, "
              f"starts {note['start_seconds'] * 1000:.1f} ms, decays {note['decay_seconds'] * 1000:.1f} ms, "
              f"sample {note['sample_seconds'] * 1000:.0f} ms at pitch")
        print(f"    envelope {note['envelope']}")


if __name__ == "__main__":
    main()
