"""GENESIS Bank Spike note-stream protocol (Spike B). Pure Python, no dependencies.

The writer side (tests/host/bank_writer.py, the Java bank bridge) and the
simulated DSP test both use this module. ``genesis_bank_spike.nitro`` contains
the matching decoder.

Every symbol is one MIDI note-on ``(key, velocity)``. The MIDI channel is not
used: ``NoteInput.sendRawMidiEvent`` ignores it, according to the Bitwig API
docs. Velocity 0 is never used, because MIDI treats it as a note-off. Writers
follow each note-on with a note-off of the same key. The decoder ignores
note-offs.

=========  ==========  ===============================================
velocity   key         meaning
=========  ==========  ===============================================
1..64      pitch       DATA: cell[cursor] = key; velocity-1 == cursor & 63
121        gen         COMMIT (gen must equal BEGIN's gen)
122        ck & 127    checksum bits 0..6
123        ck>>7 &127  checksum bits 7..13
124        ck>>14      checksum bits 14..20
125        len & 127   length low 7 bits (completes the length)
126        len >> 7    length high bits
127        gen         BEGIN: stage into the inactive slot, invalidate it
=========  ==========  ===============================================

Frame: BEGIN, LEN_HI, LEN_LO, DATA x len, CK_HI, CK_MID, CK_LO, COMMIT.
Checksum (order-sensitive, 21 bits, no overflow in i32):
``a = 1 + gen; b = len % 2039``; for each pitch p:
``a = (a + p + 1) % 1021; b = (b + a) % 2039``; ``ck = a * 2048 + b``.
"""
from __future__ import annotations

from typing import Iterable, List, Sequence, Tuple

MAX_CELLS = 1536
DATA_MAX_VELOCITY = 64
OP_COMMIT, OP_CK_LO, OP_CK_MID, OP_CK_HI, OP_LEN_LO, OP_LEN_HI, OP_BEGIN = 121, 122, 123, 124, 125, 126, 127

# Status notes the device emits on NoteEvent.channel 15 (MIDI channel 16).
STATUS_CHANNEL = 15
ST_ACCEPT, ST_BAD_CHECKSUM, ST_BAD_LENGTH, ST_BAD_SEQUENCE, ST_BAD_FRAME = 1, 2, 3, 4, 5
ST_SWAP, ST_REVERT, ST_REVERT_REFUSED, ST_RESTORED = 10, 11, 12, 13
STATUS_NAMES = {
    ST_ACCEPT: "accept", ST_BAD_CHECKSUM: "reject-checksum", ST_BAD_LENGTH: "reject-length",
    ST_BAD_SEQUENCE: "reject-sequence", ST_BAD_FRAME: "reject-frame",
    ST_SWAP: "swap", ST_REVERT: "revert", ST_REVERT_REFUSED: "revert-refused", ST_RESTORED: "restored",
}

Symbol = Tuple[int, int]  # (key, velocity)


def checksum(cells: Sequence[int], gen: int) -> int:
    a = 1 + gen
    b = len(cells) % 2039
    for p in cells:
        a = (a + p + 1) % 1021
        b = (b + a) % 2039
    return a * 2048 + b


def status_velocity(gen: int) -> int:
    """MIDI velocity (1..126) the device uses on status notes for generation ``gen``."""
    return 1 + gen % 126


def encode(cells: Sequence[int], gen: int, *, corrupt_cell: int | None = None) -> List[Symbol]:
    """Encode one complete bank frame. ``corrupt_cell`` flips that cell's pitch
    *after* the checksum is computed (test: the device must refuse the swap)."""
    if not 1 <= len(cells) <= MAX_CELLS:
        raise ValueError(f"bank length must be 1..{MAX_CELLS}")
    if not 0 <= gen <= 127:
        raise ValueError("gen must be 0..127")
    if any(not 0 <= p <= 127 for p in cells):
        raise ValueError("pitches must be MIDI 0..127")
    ck = checksum(cells, gen)
    n = len(cells)
    out: List[Symbol] = [(gen, OP_BEGIN), (n >> 7, OP_LEN_HI), (n & 127, OP_LEN_LO)]
    for index, p in enumerate(cells):
        if index == corrupt_cell:
            p = (p + 1) % 128
        out.append((p, 1 + (index & 63)))
    out += [((ck >> 14) & 127, OP_CK_HI), ((ck >> 7) & 127, OP_CK_MID), (ck & 127, OP_CK_LO), (gen, OP_COMMIT)]
    return out


def raw_midi(symbols: Iterable[Symbol], *, note_off: bool = True, channel: int = 0) -> List[Tuple[int, int, int]]:
    """Status/data bytes for each symbol (note-on, optionally followed by note-off)."""
    out = []
    for key, vel in symbols:
        out.append((0x90 | channel, key, vel))
        if note_off:
            out.append((0x80 | channel, key, 0))
    return out


def frame_bytes(symbols: Sequence[Symbol]) -> bytes:
    """Payload of one bridge 'N' message: b'N' + key,vel pairs."""
    return b"N" + bytes(v for pair in symbols for v in pair)


class Decoder:
    """Reference model of the Nitro decoder state machine (for tests and dry runs)."""

    def __init__(self) -> None:
        self.writing = False
        self.result: list[tuple[int, int]] = []  # (status, gen)
        self.cells: list[int] = []

    def feed(self, key: int, vel: int) -> None:
        if vel <= DATA_MAX_VELOCITY:
            if not self.writing or self.err:
                return
            if self.n == 0 or len(self.cells) >= self.n:
                self.err = ST_BAD_LENGTH
            elif vel - 1 != (len(self.cells) & 63):
                self.err = ST_BAD_SEQUENCE
            else:
                self.cells.append(key)
            return
        if vel == OP_BEGIN:
            self.writing, self.gen, self.n, self.hi, self.err, self.ck = True, key, 0, -1, 0, {}
            self.cells = []
            return
        if not self.writing:
            if vel == OP_COMMIT:
                self.result.append((ST_BAD_FRAME, key))
            return
        if vel == OP_LEN_HI and not self.cells:
            self.hi = key
        elif vel == OP_LEN_LO and not self.cells and self.hi >= 0:
            self.n = self.hi * 128 + key
            if not 1 <= self.n <= MAX_CELLS:
                self.err = self.err or ST_BAD_LENGTH
        elif vel in (OP_CK_HI, OP_CK_MID, OP_CK_LO):
            self.ck[vel] = key
        elif vel == OP_COMMIT:
            ck = (self.ck.get(OP_CK_HI, -1) << 14) | (self.ck.get(OP_CK_MID, -1) << 7) | self.ck.get(OP_CK_LO, -1)
            if self.err:
                code = self.err
            elif key != self.gen:
                code = ST_BAD_FRAME
            elif self.n == 0 or len(self.cells) != self.n:
                code = ST_BAD_LENGTH
            elif len(self.ck) != 3 or ck != checksum(self.cells, self.gen):
                code = ST_BAD_CHECKSUM
            else:
                code = ST_ACCEPT
            self.result.append((code, self.gen))
            self.writing = False
        else:
            self.err = self.err or ST_BAD_FRAME
