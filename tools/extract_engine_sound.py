#!/usr/bin/env python3
"""Extract Mario's MK64 kart engine loop from mk64.o2r as a lossless AIFF file.

How the game finds the sound (src/audio/external.c, sound/sequences/sound_player,
command semantics from src/audio/seqplayer.c):
  * the player's engine is `play_sound(characterId + 0x0104FF00, ...)`: sound bank
    0 (bits 28-31), sound id `characterId` (low byte) = 0 for Mario;
  * the sound player sequence starts bank 0's channel script; that script sets a
    dynamic table (`setdyntable`, 0xC2) and `dyncall`s (0xE4) the entry for the id;
  * Mario's entry sets an instrument (`setinstr`, 0xC1) and starts a layer that
    holds one long note on the sequence's bank (`sound/banks/bank_0`);
  * the instrument's sample is VADPCM with a codebook and loop points.

Playback rate: `tuning * 26800 Hz * 2**((note + transposition - 39) / 12)`, where
26800 is the audio session's output frequency (0x68B0, audio_session_presets.c),
note 39 is gNoteFrequencies' unity entry and transposition is the sum of the
sequence, channel and layer transpositions on the path. The loop region
[loop.start, loop.end) is decoded and written at that rate as 16-bit mono AIFF:
one pass through the file is exactly one seamless engine loop at the game's
steady-state (idle) pitch. AIFF is lossless and is on sm64coopdx's mod-audio
whitelist (.mp3/.aiff/.ogg); miniaudio's dr_wav decodes it.

Usage: python3 -I extract_engine_sound.py --o2r mk64.o2r --out kart64x_engine.aiff [--keep-wav out.wav]
"""

import argparse
import math
import struct
import sys
import wave
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kart64x_common import AssetError, O2RArchive, read_bytes, read_struct, require  # noqa: E402

SEQUENCE_NAME = "sound/sequences/sound_player"
OUTPUT_FREQUENCY = 26800
NOTE_FREQUENCY_UNITY_INDEX = 39
ENGINE_SOUND_BANK = 0
MARIO_SOUND_ID = 0
VADPCM_FRAME_BYTES = 9
VADPCM_FRAME_SAMPLES = 16
MAX_SCRIPT_STEPS = 128

# ---------------------------------------------------------------- sequence walk


class Sequence:
    def __init__(self, data):
        self.data = data

    def u8(self, offset, what):
        return read_struct(">B", self.data, offset, what)[0]

    def s8(self, offset, what):
        return read_struct(">b", self.data, offset, what)[0]

    def u16(self, offset, what):
        return read_struct(">H", self.data, offset, what)[0]

    def var_length(self, offset, what):
        """m64_read_compressed_u16: returns (value, bytes consumed)."""
        first = self.u8(offset, what)
        if first & 0x80:
            second = self.u8(offset + 1, what)
            value = ((first & 0x7F) << 8) | second
            return value, 2
        return first, 1


def load_sequence(archive):
    _, payload = archive.read_resource(SEQUENCE_NAME)
    # SequenceBinaryExporter: u32 id, u32 bank count, bank names (u32 length + chars), u32 size, data.
    offset = 4
    (bank_count,) = read_struct("<I", payload, offset, SEQUENCE_NAME)
    offset += 4
    require(bank_count <= 16, f"{SEQUENCE_NAME}: bad bank count {bank_count}")
    banks = []
    for _ in range(bank_count):
        name, offset = read_string(payload, offset, SEQUENCE_NAME)
        banks.append(name)
    (size,) = read_struct("<I", payload, offset, SEQUENCE_NAME)
    offset += 4
    data = read_bytes(payload, offset, size, SEQUENCE_NAME)
    return Sequence(data), banks


# Sequence-level commands seen before the first startchannel (seqplayer.c, sequence_player_process_sequence).
SEQ_OP_LENGTHS = {0xD3: 2, 0xD5: 2, 0xDB: 2, 0xDD: 2, 0xFA: 3, 0xF9: 3, 0xF5: 3, 0xFB: 3, 0xC8: 2, 0xD7: 3}
SEQ_OP_TRANSPOSE = 0xDF
SEQ_OP_TRANSPOSE_RELATIVE = 0xDE
SEQ_OP_START_CHANNEL_BASE = 0x90


def find_bank_channel_script(sequence, channel):
    """Linear walk of the sequence header to the first `startchannel <channel>`.

    Returns (channel script offset, sequence transposition)."""
    transposition = 0
    offset = 0
    for _ in range(MAX_SCRIPT_STEPS):
        opcode = sequence.u8(offset, "seq header")
        if opcode == SEQ_OP_START_CHANNEL_BASE + channel:
            return sequence.u16(offset + 1, "startchannel"), transposition
        if SEQ_OP_START_CHANNEL_BASE <= opcode < SEQ_OP_START_CHANNEL_BASE + 16:
            offset += 3
        elif opcode == SEQ_OP_TRANSPOSE:
            transposition = sequence.s8(offset + 1, "seq transpose")
            offset += 2
        elif opcode == SEQ_OP_TRANSPOSE_RELATIVE:
            transposition += sequence.s8(offset + 1, "seq transposerel")
            offset += 2
        elif (opcode & 0xF0) in (0x00, 0x50, 0x70, 0x80):  # one-byte low-nibble commands
            offset += 1
        else:
            require(opcode in SEQ_OP_LENGTHS, f"seq header: unexpected opcode 0x{opcode:02X} at 0x{offset:X}")
            offset += SEQ_OP_LENGTHS[opcode]
    raise AssetError("seq header: startchannel not found")


# Channel commands >= 0xC0 that may appear on the path, with their byte lengths.
CHANNEL_OP_LENGTHS = {0xC6: 2, 0xE9: 2, 0xD0: 2, 0xCA: 2, 0xCC: 2, 0xFE: 1, 0xC8: 2, 0xC9: 2, 0xFA: 3, 0xF9: 3,
                      0xF5: 3, 0xFB: 3, 0xDF: 2, 0xDC: 2, 0xDD: 2, 0xD2: 2, 0xD8: 2, 0xD4: 2, 0xC3: 1, 0xC4: 1,
                      0xF6: 1, 0xE0: 2}
CHANNEL_OP_SETDYNTABLE = 0xC2
CHANNEL_OP_SETINSTR = 0xC1
CHANNEL_OP_TRANSPOSE = 0xDB
CHANNEL_OP_DYNCALL = 0xE4
CHANNEL_OP_END = 0xFF
# Low commands (< 0xC0) are selected by their high nibble (seqplayer.c, `switch (cmd & 0xF0)`).
CHANNEL_LOW_OP_LENGTHS = {0x00: 1, 0x10: 3, 0x20: 1, 0x30: 2, 0x40: 2, 0x50: 1, 0x60: 1, 0x70: 1, 0x80: 1,
                          0x90: 3, 0xA0: 1, 0xB0: 1}
CHANNEL_OP_SETLAYER_NIBBLE = 0x90


def channel_op_length(opcode, offset, what):
    if opcode < 0xC0:
        return CHANNEL_LOW_OP_LENGTHS[opcode & 0xF0]
    require(opcode in CHANNEL_OP_LENGTHS, f"{what}: unexpected opcode 0x{opcode:02X} at 0x{offset:X}")
    return CHANNEL_OP_LENGTHS[opcode]


def walk_bank_channel(sequence, channel_offset):
    """Linear walk to the `dyncall`: returns (dyntable offset, channel transposition)."""
    dyntable = None
    transposition = 0
    offset = channel_offset
    for _ in range(MAX_SCRIPT_STEPS):
        opcode = sequence.u8(offset, "channel script")
        if opcode == CHANNEL_OP_DYNCALL:
            require(dyntable is not None, "channel script: dyncall before setdyntable")
            return dyntable, transposition
        if opcode == CHANNEL_OP_SETDYNTABLE:
            dyntable = sequence.u16(offset + 1, "setdyntable")
            offset += 3
        elif opcode == CHANNEL_OP_TRANSPOSE:
            transposition = sequence.s8(offset + 1, "channel transpose")
            offset += 2
        else:
            offset += channel_op_length(opcode, offset, "channel script")
    raise AssetError("channel script: dyncall not found")


def read_sound_script(sequence, script_offset, channel_transposition):
    """Returns (instrument index, layer script offset, channel transposition) from a sound's sub-script."""
    instrument = None
    layer_offset = None
    transposition = channel_transposition
    offset = script_offset
    for _ in range(MAX_SCRIPT_STEPS):
        opcode = sequence.u8(offset, "sound script")
        if opcode == CHANNEL_OP_END:
            break
        if opcode == CHANNEL_OP_SETINSTR:
            instrument = sequence.u8(offset + 1, "setinstr")
            offset += 2
        elif opcode == CHANNEL_OP_TRANSPOSE:
            transposition = sequence.s8(offset + 1, "channel transpose")
            offset += 2
        elif (opcode & 0xF0) == CHANNEL_OP_SETLAYER_NIBBLE:
            if layer_offset is None:
                layer_offset = sequence.u16(offset + 1, "setlayer")
            offset += 3
        else:
            offset += channel_op_length(opcode, offset, "sound script")
    require(instrument is not None, "sound script: no setinstr")
    require(instrument < 0x7F, f"sound script: instrument 0x{instrument:02X} is a drum/wave, not an instrument")
    require(layer_offset is not None, "sound script: no setlayer")
    return instrument, layer_offset, transposition


# Layer commands > 0xC0 (seqplayer.c, seq_channel_layer_process_script), fixed lengths.
LAYER_OP_LENGTHS = {0xC1: 2, 0xCA: 2, 0xC9: 2, 0xC4: 1, 0xC5: 1, 0xC6: 2, 0xC8: 1, 0xCB: 4, 0xCC: 1}
LAYER_OP_TRANSPOSE = 0xC2
LAYER_OP_DEFAULT_PLAY_PERCENTAGE = 0xC3
LAYER_OP_PORTAMENTO = 0xC7
LAYER_OP_DELAY = 0xC0
PORTAMENTO_SPECIAL_FLAG = 0x80


def read_layer_note(sequence, layer_offset):
    """Returns (first note's semitone, layer transposition, portamento target or None).

    Short-note mode (the channel issues `largenotesoff`): a note is any command below
    0xC0; its semitone is the low 6 bits."""
    transposition = 0
    portamento_target = None
    offset = layer_offset
    for _ in range(MAX_SCRIPT_STEPS):
        opcode = sequence.u8(offset, "layer script")
        if opcode < LAYER_OP_DELAY:
            semitone = opcode & 0x3F
            return semitone, transposition, portamento_target
        if opcode == LAYER_OP_DELAY:
            _, consumed = sequence.var_length(offset + 1, "layer delay")
            offset += 1 + consumed
        elif opcode == LAYER_OP_TRANSPOSE:
            transposition = sequence.s8(offset + 1, "layer transpose")
            offset += 2
        elif opcode == LAYER_OP_DEFAULT_PLAY_PERCENTAGE:
            _, consumed = sequence.var_length(offset + 1, "layer play percentage")
            offset += 1 + consumed
        elif opcode == LAYER_OP_PORTAMENTO:
            mode = sequence.u8(offset + 1, "portamento mode")
            portamento_target = sequence.u8(offset + 2, "portamento target")
            is_special = bool(mode & PORTAMENTO_SPECIAL_FLAG)
            if is_special:
                offset += 4
            else:
                _, consumed = sequence.var_length(offset + 3, "portamento time")
                offset += 3 + consumed
        elif 0xD0 <= opcode <= 0xEF:  # velocity / duration from table, no arguments
            offset += 1
        else:
            require(opcode in LAYER_OP_LENGTHS, f"layer script: unexpected opcode 0x{opcode:02X} at 0x{offset:X}")
            offset += LAYER_OP_LENGTHS[opcode]
    raise AssetError("layer script: no note found")


def locate_engine_sound(sequence, sound_id):
    channel_offset, seq_transposition = find_bank_channel_script(sequence, ENGINE_SOUND_BANK)
    dyntable_offset, channel_transposition = walk_bank_channel(sequence, channel_offset)
    entry_offset = dyntable_offset + 2 * sound_id
    script_offset = sequence.u16(entry_offset, "dyntable entry")
    instrument, layer_offset, channel_transposition = read_sound_script(sequence, script_offset,
                                                                        channel_transposition)
    note, layer_transposition, portamento_target = read_layer_note(sequence, layer_offset)
    total_transposition = seq_transposition + channel_transposition + layer_transposition
    semitone = note + total_transposition
    require(0 <= semitone < 0x80, f"engine note {semitone} out of range")
    return {
        "channel_script": channel_offset,
        "dyntable": dyntable_offset,
        "sound_script": script_offset,
        "instrument": instrument,
        "layer_script": layer_offset,
        "note": note,
        "transposition": total_transposition,
        "semitone": semitone,
        "portamento_target": portamento_target,
    }


# ---------------------------------------------------------------- bank and sample resources


def read_string(payload, offset, what):
    (length,) = read_struct("<I", payload, offset, what)
    require(length < 4096, f"{what}: string too long")
    text = read_bytes(payload, offset + 4, length, what).decode("utf-8")
    return text, offset + 4 + length


def read_instrument(archive, bank_name, instrument_index):
    """Returns (range_lo, range_hi, [(slot, sample name, tuning)]) per BankBinaryExporter."""
    _, payload = archive.read_resource(bank_name)
    _bank_id, instrument_count = read_struct("<II", payload, 0, bank_name)
    require(instrument_index < instrument_count, f"{bank_name}: no instrument {instrument_index}")
    offset = 8
    for index in range(instrument_count):
        (valid,) = read_struct("<B", payload, offset, bank_name)
        offset += 1
        if not valid:
            require(index != instrument_index, f"{bank_name}: instrument {instrument_index} is empty")
            continue
        _release, range_lo, range_hi = read_struct("<BBB", payload, offset, bank_name)
        offset += 3
        (envelope_count,) = read_struct("<I", payload, offset, bank_name)
        require(envelope_count < 1024, f"{bank_name}: bad envelope count")
        offset += 4 + envelope_count * 4
        (sound_flags,) = read_struct("<I", payload, offset, bank_name)
        offset += 4
        sounds = []
        for slot in range(3):
            if sound_flags & (1 << slot):
                sample_name, offset = read_string(payload, offset, bank_name)
                (tuning,) = read_struct("<f", payload, offset, bank_name)
                offset += 4
                sounds.append((slot, sample_name, tuning))
        if index == instrument_index:
            return range_lo, range_hi, sounds
    raise AssetError(f"{bank_name}: instrument {instrument_index} not found")


def pick_sound_for_note(range_lo, range_hi, sounds, semitone):
    """instrument_get_audio_bank_sound: below range -> low, above -> high, else medium."""
    slot_low, slot_medium, slot_high = 0, 1, 2
    wanted = slot_medium
    if semitone < range_lo:
        wanted = slot_low
    elif semitone > range_hi:
        wanted = slot_high
    by_slot = {slot: (name, tuning) for slot, name, tuning in sounds}
    require(wanted in by_slot, f"instrument has no sound for slot {wanted}")
    return by_slot[wanted]


class Sample:
    def __init__(self, loop_start, loop_end, loop_count, loop_state, order, predictor_count, book, data, name):
        self.loop_start = loop_start
        self.loop_end = loop_end
        self.loop_count = loop_count
        self.loop_state = loop_state
        self.order = order
        self.predictor_count = predictor_count
        self.book = book
        self.data = data
        self.name = name


def read_sample(archive, sample_name):
    """SampleBinaryExporter layout; arrays are host (little-endian) int16, ADPCM data is raw N64 bytes."""
    _, payload = archive.read_resource(sample_name)
    loop_start, loop_end, loop_count, _pad, state_count = read_struct("<IIiII", payload, 0, sample_name)
    require(state_count <= 64, f"{sample_name}: bad loop state count")
    loop_state = list(read_struct(f"<{state_count}h", payload, 20, sample_name))
    offset = 20 + state_count * 2
    order, predictor_count, table_count = read_struct("<iiI", payload, offset, sample_name)
    offset += 12
    require(1 <= order <= 8 and 1 <= predictor_count <= 16, f"{sample_name}: bad codebook {order}x{predictor_count}")
    require(table_count == order * predictor_count * 8, f"{sample_name}: codebook size mismatch")
    book = list(read_struct(f"<{table_count}h", payload, offset, sample_name))
    offset += table_count * 2
    (data_size,) = read_struct("<i", payload, offset, sample_name)
    offset += 4
    data = read_bytes(payload, offset, data_size, sample_name)
    offset += data_size
    name, _ = read_string(payload, offset, sample_name)
    return Sample(loop_start, loop_end, loop_count, loop_state, order, predictor_count, book, data, name)


# ---------------------------------------------------------------- VADPCM


def expand_codebook(book, order, predictor_count):
    """Per predictor, 8 rows of `order + 8` coefficients (as in the SDK's / sm64 tools' aifc decoder)."""
    tables = []
    for predictor in range(predictor_count):
        rows = [[0] * (order + 8) for _ in range(8)]
        base = predictor * order * 8
        for j in range(order):
            for k in range(8):
                rows[k][j] = book[base + j * 8 + k]
        for k in range(1, 8):
            rows[k][order] = rows[k - 1][order - 1]
        rows[0][order] = 1 << 11
        for k in range(1, 8):
            for j in range(8):
                rows[j][k + order] = rows[j - k][order] if j >= k else 0
        tables.append(rows)
    return tables


def clamp16(value):
    return max(-32768, min(32767, value))


def decode_vadpcm(sample):
    tables = expand_codebook(sample.book, sample.order, sample.predictor_count)
    order = sample.order
    state = [0] * VADPCM_FRAME_SAMPLES
    output = []
    frame_count = len(sample.data) // VADPCM_FRAME_BYTES
    for frame_index in range(frame_count):
        frame_start = frame_index * VADPCM_FRAME_BYTES
        frame = sample.data[frame_start:frame_start + VADPCM_FRAME_BYTES]
        header = frame[0]
        scale = 1 << (header >> 4)
        predictor = header & 0xF
        require(predictor < sample.predictor_count, f"{sample.name}: predictor {predictor} out of range")
        residuals = []
        for byte in frame[1:]:
            for nibble in (byte >> 4, byte & 0xF):
                signed = nibble - 16 if nibble >= 8 else nibble
                residuals.append(signed * scale)
        rows = tables[predictor]
        for half in range(2):
            history_start = (16 if half == 0 else 8) - order
            in_vector = [state[history_start + i] for i in range(order)] + [0] * 8
            for i in range(8):
                index = half * 8 + i
                in_vector[order + i] = residuals[index]
                coefficients = rows[i]
                total = sum(coefficients[j] * in_vector[j] for j in range(order + i))
                predicted = total >> 11  # floor division, as the reference decoder
                state[index] = clamp16(predicted + residuals[index])
        output.extend(state)
    return output


def check_loop_state(sample, pcm):
    """The stored loop state is the decoded 16-sample frame containing loop.start; a
    match proves the decoder and the loop points agree with the game's."""
    if not sample.loop_state:
        return
    frame_start = (sample.loop_start // VADPCM_FRAME_SAMPLES) * VADPCM_FRAME_SAMPLES
    decoded_frame = pcm[frame_start:frame_start + VADPCM_FRAME_SAMPLES]
    require(decoded_frame == sample.loop_state[:VADPCM_FRAME_SAMPLES],
            f"{sample.name}: decoded audio does not match the stored loop state")


# ---------------------------------------------------------------- output


def ieee_extended(value):
    """80-bit IEEE 754 extended float, big-endian (AIFF COMM sample rate)."""
    require(value > 0, "sample rate must be positive")
    mantissa, exponent = math.frexp(value)  # value = mantissa * 2**exponent, 0.5 <= mantissa < 1
    biased_exponent = exponent - 1 + 16383
    integer_mantissa = int(mantissa * (1 << 64))
    return struct.pack(">HQ", biased_exponent, integer_mantissa)


def write_aiff_mono16(path, samples, rate):
    sample_bytes = struct.pack(f">{len(samples)}h", *samples)
    comm_payload = struct.pack(">hIh", 1, len(samples), 16) + ieee_extended(rate)
    ssnd_payload = struct.pack(">II", 0, 0) + sample_bytes
    comm_chunk = b"COMM" + struct.pack(">I", len(comm_payload)) + comm_payload
    ssnd_chunk = b"SSND" + struct.pack(">I", len(ssnd_payload)) + ssnd_payload
    form_body = b"AIFF" + comm_chunk + ssnd_chunk
    form = b"FORM" + struct.pack(">I", len(form_body)) + form_body
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(form)


def write_wav_mono16(path, samples, rate):
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(int(round(rate)))
        wav.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def extract_engine_sound(archive, out_path, keep_wav=None):
    sequence, banks = load_sequence(archive)
    require(banks, f"{SEQUENCE_NAME}: no banks")
    found = locate_engine_sound(sequence, MARIO_SOUND_ID)
    bank_name = banks[0]
    range_lo, range_hi, sounds = read_instrument(archive, bank_name, found["instrument"])
    sample_name, tuning = pick_sound_for_note(range_lo, range_hi, sounds, found["semitone"])
    sample = read_sample(archive, sample_name)

    pcm = decode_vadpcm(sample)
    has_loop = sample.loop_count != 0 and sample.loop_end > sample.loop_start
    require(has_loop, f"{sample_name}: sample does not loop")
    require(sample.loop_end <= len(pcm), f"{sample_name}: loop end {sample.loop_end} past decoded length {len(pcm)}")
    check_loop_state(sample, pcm)
    loop_pcm = pcm[sample.loop_start:sample.loop_end]

    semitones_from_unity = found["semitone"] - NOTE_FREQUENCY_UNITY_INDEX
    pitch_ratio = 2.0 ** (semitones_from_unity / 12.0)
    playback_rate = tuning * OUTPUT_FREQUENCY * pitch_ratio
    write_aiff_mono16(out_path, loop_pcm, playback_rate)
    if keep_wav:
        write_wav_mono16(keep_wav, loop_pcm, playback_rate)

    return {
        **found,
        "bank": bank_name,
        "sample": sample_name,
        "sample_label": sample.name,
        "tuning": tuning,
        "playback_rate": playback_rate,
        "loop_start": sample.loop_start,
        "loop_end": sample.loop_end,
        "decoded_samples": len(pcm),
        "boundary_step": abs(loop_pcm[-1] - loop_pcm[0]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--o2r", required=True, help="path to SpaghettiKart's mk64.o2r")
    parser.add_argument("--out", required=True, help="output .aiff path")
    parser.add_argument("--keep-wav", help="optional path to also write the loop as WAV")
    args = parser.parse_args()

    try:
        archive = O2RArchive(args.o2r)
        try:
            info = extract_engine_sound(archive, args.out, args.keep_wav)
        finally:
            archive.close()
    except (AssetError, zipfile.BadZipFile, UnicodeDecodeError, OSError) as error:
        sys.exit(f"extract_engine_sound: {type(error).__name__}: {error}")

    loop_length = info["loop_end"] - info["loop_start"]
    loop_seconds = loop_length / info["playback_rate"]
    print(f"wrote {args.out}")
    print(f"  {info['sample']} ({info['sample_label']}), bank {info['bank']} instrument {info['instrument']}, "
          f"note {info['note']} + transpose {info['transposition']}, tuning {info['tuning']:.4f}, "
          f"portamento target {info['portamento_target']}")
    print(f"  playback rate {info['playback_rate']:.1f} Hz, loop {info['loop_start']}..{info['loop_end']} "
          f"({loop_length} samples, {loop_seconds:.3f} s), seam step {info['boundary_step']}")


if __name__ == "__main__":
    main()
