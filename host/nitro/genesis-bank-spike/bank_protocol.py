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

Version 2 (GENESIS device, host/nitro/genesis) -- additions only
-------------------------------------------------------------------
Everything above is unchanged; the bank spike keeps decoding exactly as before
(it answers the new symbols with ``reject-frame`` and never swaps). New op codes:

=========  ==========  ===============================================
velocity   key         meaning
=========  ==========  ===============================================
65..96     value       META: meta[i] = key; velocity-65 == i & 31.
                       Only after LEN and before the first DATA.
97/98/99   chunk       instance id 7-bit chunk 0/1/2 (outside a frame)
100        sum & 127   SET_ID: id = c0 + 128 c1 + 16384 c2 (chunks <= 126, id != 0)
101        any         QUERY: device announces its instance id (status 30..32)
=========  ==========  ===============================================

A v2 frame is BEGIN, LEN_HI, LEN_LO, META x META_LEN, DATA x len, CK..., COMMIT.
The checksum folds the META values first, then the cells, with the same update
rule (``b`` still starts at ``len % 2039``), so a frame without META has the v1
checksum. ``len`` may be up to MAX_CELLS_V2 and must equal phrase_bars * 384.
A frame without META is a legacy bank-only frame: the device keeps the active
snapshot's parameters and swaps in the new bank at the next bar.
META layout: see META_FIELDS / encode_meta (all values 7-bit; multi-chunk
integers little-endian; probabilities are exact dyadic fractions
``num * 2**-exp`` with 8 numerator chunks and 2 exponent chunks).
"""
from __future__ import annotations

from typing import Iterable, List, Optional, Sequence, Tuple

MAX_CELLS = 1536
DATA_MAX_VELOCITY = 64
OP_COMMIT, OP_CK_LO, OP_CK_MID, OP_CK_HI, OP_LEN_LO, OP_LEN_HI, OP_BEGIN = 121, 122, 123, 124, 125, 126, 127

# Status notes the device emits on NoteEvent.channel 15 (MIDI channel 16).
STATUS_CHANNEL = 15
ST_ACCEPT, ST_BAD_CHECKSUM, ST_BAD_LENGTH, ST_BAD_SEQUENCE, ST_BAD_FRAME = 1, 2, 3, 4, 5
ST_SWAP, ST_REVERT, ST_REVERT_REFUSED, ST_RESTORED = 10, 11, 12, 13
# v2 status codes (GENESIS device). Keep the first five STATUS_NAMES entries first:
# callers use ``list(STATUS_NAMES)[:5]`` as the frame verdict set.
ST_REJECT_CONSTRAINTS, ST_REJECT_STALE, ST_REJECT_INSTANCE, ST_REJECT_INVALID = 6, 7, 8, 9
ST_ID_SET, ST_REVERT_SCHEDULED, ST_PRESS_REJECTED, ST_TIMEOUT, ST_STALE_EXHAUSTED = 14, 15, 16, 17, 18
ST_PRESS_RHYTHM, ST_PRESS_MELODY, ST_PRESS_COMPOSITION = 20, 21, 22
ST_DISPATCH_RHYTHM, ST_DISPATCH_MELODY, ST_DISPATCH_COMPOSITION = 24, 25, 26
ST_CANCEL, ST_READY = 27, 28
ST_ID_CHUNK0, ST_ID_CHUNK1, ST_ID_CHUNK2 = 30, 31, 32
STATUS_NAMES = {
    ST_ACCEPT: "accept", ST_BAD_CHECKSUM: "reject-checksum", ST_BAD_LENGTH: "reject-length",
    ST_BAD_SEQUENCE: "reject-sequence", ST_BAD_FRAME: "reject-frame",
    ST_SWAP: "swap", ST_REVERT: "revert", ST_REVERT_REFUSED: "revert-refused", ST_RESTORED: "restored",
    ST_REJECT_CONSTRAINTS: "reject-constraints", ST_REJECT_STALE: "reject-stale",
    ST_REJECT_INSTANCE: "reject-instance", ST_REJECT_INVALID: "reject-invalid",
    ST_ID_SET: "id-set", ST_REVERT_SCHEDULED: "revert-scheduled", ST_PRESS_REJECTED: "press-rejected",
    ST_TIMEOUT: "timeout", ST_STALE_EXHAUSTED: "stale-exhausted",
    ST_PRESS_RHYTHM: "press-rhythm", ST_PRESS_MELODY: "press-melody",
    ST_PRESS_COMPOSITION: "press-composition", ST_DISPATCH_RHYTHM: "dispatch-rhythm",
    ST_DISPATCH_MELODY: "dispatch-melody", ST_DISPATCH_COMPOSITION: "dispatch-composition",
    ST_CANCEL: "cancel", ST_READY: "ready",
    ST_ID_CHUNK0: "id-chunk0", ST_ID_CHUNK1: "id-chunk1", ST_ID_CHUNK2: "id-chunk2",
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
    """Reference model of the Nitro decoder state machine (for tests and dry runs).

    ``v2=False`` models the bank spike (v1). ``v2=True`` models the frame checks of
    the GENESIS device (META symbols, MAX_CELLS_V2); snapshot validation, tokens and
    instance targeting happen after the checksum and are not modelled here."""

    def __init__(self, v2: bool = False) -> None:
        self.v2 = v2
        self.meta: list[int] = []
        self.writing = False
        self.result: list[tuple[int, int]] = []  # (status, gen)
        self.cells: list[int] = []

    def feed(self, key: int, vel: int) -> None:
        if self.v2 and OP_META_BASE <= vel < OP_META_BASE + 32:
            if not self.writing or self.err:
                return
            if self.n == 0 or self.cells or len(self.meta) >= META_LEN:
                self.err = ST_BAD_LENGTH
            elif vel - OP_META_BASE != (len(self.meta) & 31):
                self.err = ST_BAD_SEQUENCE
            else:
                self.meta.append(key)
            return
        if vel <= DATA_MAX_VELOCITY:
            if not self.writing or self.err:
                return
            if self.v2 and self.meta and len(self.meta) != META_LEN:
                self.err = ST_BAD_SEQUENCE
            elif self.n == 0 or len(self.cells) >= self.n:
                self.err = ST_BAD_LENGTH
            elif vel - 1 != (len(self.cells) & 63):
                self.err = ST_BAD_SEQUENCE
            else:
                self.cells.append(key)
            return
        if vel == OP_BEGIN:
            self.writing, self.gen, self.n, self.hi, self.err, self.ck = True, key, 0, -1, 0, {}
            self.cells = []
            self.meta = []
            return
        if not self.writing:
            if vel == OP_COMMIT:
                self.result.append((ST_BAD_FRAME, key))
            return
        if vel == OP_LEN_HI and not self.cells and not self.meta:
            self.hi = key
        elif vel == OP_LEN_LO and not self.cells and not self.meta and self.hi >= 0:
            self.n = self.hi * 128 + key
            if not 1 <= self.n <= (MAX_CELLS_V2 if self.v2 else MAX_CELLS):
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
            elif self.meta and len(self.meta) != META_LEN:
                code = ST_BAD_LENGTH
            elif len(self.ck) != 3 or ck != checksum_v2(self.meta, self.cells, self.gen):
                code = ST_BAD_CHECKSUM
            else:
                code = ST_ACCEPT
            self.result.append((code, self.gen))
            self.writing = False
        else:
            self.err = self.err or ST_BAD_FRAME


# =====================================================================================
# Version 2: snapshot META block (GENESIS device, host/nitro/genesis/genesis.nitro)
# =====================================================================================

META_LEN = 608
MAX_CELLS_V2 = 6144
OP_META_BASE = 65
OP_ID0, OP_ID1, OP_ID2, OP_SET_ID, OP_QUERY = 97, 98, 99, 100, 101
KIND_RHYTHM, KIND_MELODY, KIND_COMPOSITION, KIND_DIRECT = 0, 1, 2, 3
KIND_BY_REQUEST = {"rhythm": KIND_RHYTHM, "melody": KIND_MELODY, "composition": KIND_COMPOSITION}

# Lane order of every per-lane META section = genesis_core.types.LANE_INDEX.
LANES = ("melody", "pad", "bass", "counter")
DEFAULT_CHANNELS = {"melody": 1, "pad": 2, "bass": 3, "counter": 4}
DEFAULT_RANGES = {"melody": (60, 83), "pad": (48, 83), "bass": (36, 59), "counter": (60, 95)}
# Template id = position in genesis_core.types.GateTemplate (closed grammar, spec §4.3).
GATE_TEMPLATES = ("M", "M&Q8", "(M&Q8)|(Q16&W)", "Q8&W", "M&Q4", "(Q4|Q8)&W", "Q4&W",
                  "(Q8|(Q16&!Q8))&W&!M", "M>>1", "(M|Q8)&W")
DIVISION_TICKS = (120, 160, 240, 320, 480, 960, 1920)   # rhythm.division index order
THIRD_KEY = 127                                         # counter transform "third"

# (name, offset, chunks). Per-lane sections repeat with the given stride.
META_FIELDS = (
    ("version", 0, 1), ("kind", 1, 1), ("token", 2, 1), ("instance", 3, 3),
    ("phrase_bars", 6, 1), ("root", 7, 1), ("scale_len", 8, 1), ("scale", 9, 12),
    # constraints (copied from the current snapshot by Revert, compared on requests)
    ("pitch_mask", 21, 2), ("chromatic", 23, 1), ("pad_voice_limit", 24, 1),
    ("force_on", 25, 5), ("force_off", 30, 5), ("step_allow", 35, 5),
    ("lane_constraints[4] stride 9: rest_len, rest_bits(3), channel, range_lo(2, +8192), range_hi(2, +8192)", 40, 36),
    # rhythm domain
    ("steps", 76, 1), ("pulses", 77, 1), ("rotation", 78, 1), ("division_index", 79, 1),
    ("rhythm_seed", 80, 10),
    ("lane_gates[4] stride 46: present, template, window(3), delay_code(3), duration(2), velocity, "
     "accent, suggested_len, suggested_bits(3), chance(f10), chance_q16(f10), activity(f10)", 90, 184),
    # pitch domain
    ("pitch_seed", 274, 10),
    ("lane_rules[4] stride 81: present, low(2, +8192), high(2, +8192), offset(3), pad_voices, "
     "prefer_root_fifth(f10), anchor_len, anchor[16], transform_count, transform_key[4], "
     "transform_prob[4](f10)", 284, 324),
)
M_CONSTRAINTS = (21, 76)


def checksum_v2(meta: Sequence[int], cells: Sequence[int], gen: int) -> int:
    """v1 checksum with the META values folded in before the cells (b starts at len(cells))."""
    a = 1 + gen
    b = len(cells) % 2039
    for p in list(meta) + list(cells):
        a = (a + p + 1) % 1021
        b = (b + a) % 2039
    return a * 2048 + b


def _put(meta: List[int], at: int, chunks: int, value: int) -> None:
    if value < 0 or value >= 1 << (7 * chunks):
        raise ValueError(f"meta value {value} does not fit {chunks} chunks at {at}")
    for c in range(chunks):
        meta[at + c] = value & 127
        value >>= 7


def _put_prob(meta: List[int], at: int, x: float) -> None:
    """clamp01 (NaN -> 0), then exact ``num * 2**-exp`` (behaviour-equivalent: every
    use is ``u < p`` or ``act * clamp01(p)`` with u in [0, 1))."""
    x = float(x)
    if x != x or x <= 0.0:
        x = 0.0
    elif x >= 1.0:
        x = 1.0
    num, den = x.as_integer_ratio()
    exp = den.bit_length() - 1
    _put(meta, at, 8, num)
    _put(meta, at + 8, 2, exp)


def _signed(v: int) -> int:
    v = int(v)
    if not -8192 <= v <= 8191:
        raise ValueError(f"range bound {v} outside -8192..8191")
    return v + 8192


def _bits(mask: Sequence[bool], limit: int) -> Tuple[int, int]:
    """(length, bits) of a per-bar mask; masks longer than 16 bars are cut to 16, which
    is index-equivalent because bars < 16 (``bar % len == bar``)."""
    mask = tuple(bool(m) for m in mask)[:limit]
    return len(mask), sum(1 << i for i, m in enumerate(mask) if m)


def _lane(obj, lane: str):
    """Look a lane up in a Mapping keyed by genesis_core.types.Lane or by name."""
    if not obj:
        return None
    for key, value in obj.items():
        if getattr(key, "value", key) == lane:
            return value
    return None


def encode_meta(snapshot, *, kind: int = KIND_DIRECT, token: int = 0, instance: int = 0) -> List[int]:
    """META block of a ``genesis_core.types.Snapshot`` (duck-typed; no import needed).

    Raises ValueError for snapshots the device cannot represent (more than 4 counter
    transforms, more than 12 scale degrees, range bounds outside -8192..8191, ...)."""
    if not 0 <= kind <= 3 or not 0 <= token <= 126 or not 0 <= instance < 1 << 21:
        raise ValueError("kind 0..3, token 0..126, instance 0..2^21-1")
    st, pd, rh, cons = snapshot.settings, snapshot.pitch, snapshot.rhythm, snapshot.constraints
    meta = [0] * META_LEN
    bars = int(st.phrase_bars)
    if bars not in (2, 4, 8, 16):
        raise ValueError("phrase_bars must be 2, 4, 8 or 16")
    B = bars * 3840
    scale = [int(x) for x in st.scale]
    k = len(scale)
    if not 1 <= k <= 12 or scale != sorted(set(scale)) or not all(0 <= x <= 11 for x in scale):
        raise ValueError("scale must be 1..12 sorted unique intervals 0..11")
    _put(meta, 0, 1, 1)
    _put(meta, 1, 1, kind)
    _put(meta, 2, 1, token)
    _put(meta, 3, 3, instance)
    _put(meta, 6, 1, bars)
    _put(meta, 7, 1, int(st.root) % 12 if 0 <= int(st.root) <= 11 else _bad("root"))
    _put(meta, 8, 1, k)
    for i, x in enumerate(scale):
        _put(meta, 9 + i, 1, x)
    pm = tuple(cons.pitch_mask)
    _put(meta, 21, 2, sum(1 << i for i in range(k) if i >= len(pm) or pm[i]))
    _put(meta, 23, 1, 1 if cons.chromatic_tension else 0)
    _put(meta, 24, 1, max(1, min(3, int(cons.pad_voice_limit))))
    force = tuple(rh.force_steps)
    _put(meta, 25, 5, sum(1 << i for i, f in enumerate(force[:32]) if f > 0))
    _put(meta, 30, 5, sum(1 << i for i, f in enumerate(force[:32]) if f < 0))
    sm = tuple(cons.step_mask)
    _put(meta, 35, 5, sum(1 << i for i in range(32) if i >= len(sm) or sm[i]))
    for li, lane in enumerate(LANES):
        base = 40 + 9 * li
        rl, rb = _bits(_lane(cons.rest_masks, lane) or (), 16)
        _put(meta, base, 1, rl)
        _put(meta, base + 1, 3, rb)
        ch = _lane(cons.channels, lane)
        ch = DEFAULT_CHANNELS[lane] if ch is None else int(ch)
        if not 1 <= ch <= 16:
            raise ValueError("MIDI channel out of 1..16")
        _put(meta, base + 4, 1, ch)
        rng = _lane(cons.ranges, lane) or DEFAULT_RANGES[lane]
        _put(meta, base + 5, 2, _signed(rng[0]))
        _put(meta, base + 7, 2, _signed(rng[1]))
    steps, pulses = int(rh.steps), int(rh.pulses)
    if not 4 <= steps <= 32 or not 0 <= pulses <= steps:
        raise ValueError("steps/pulses out of range")
    if int(rh.division_ticks) not in DIVISION_TICKS:
        raise ValueError("unsupported division")
    _put(meta, 76, 1, steps)
    _put(meta, 77, 1, pulses)
    _put(meta, 78, 1, max(0, min(steps - 1, int(rh.rotation))))
    _put(meta, 79, 1, DIVISION_TICKS.index(int(rh.division_ticks)))
    _put(meta, 80, 10, int(rh.rhythm_seed) & ((1 << 64) - 1))
    for li, lane in enumerate(LANES):
        base = 90 + 46 * li
        g = _lane(rh.lane_gates, lane)
        if g is None:
            continue
        tmpl = getattr(g.template, "value", g.template)
        _put(meta, base, 1, 1)
        _put(meta, base + 1, 1, GATE_TEMPLATES.index(tmpl))
        _put(meta, base + 2, 3, max(0, min((1 << 21) - 1, int(g.window_ticks))))
        d = int(g.delay_ticks)
        code = 0 if d <= 0 else (max(40, (d // 40) * 40) % B) + 1
        _put(meta, base + 5, 3, code)
        dur = int(g.duration_ticks)
        _put(meta, base + 8, 2, 0 if dur <= 0 else min(dur, 3840))
        _put(meta, base + 10, 1, max(1, min(127, int(g.velocity))))
        _put(meta, base + 11, 1, max(1, min(127, int(g.accent_velocity))))
        sl, sb = _bits(g.suggested_bar_mask, 16)
        _put(meta, base + 12, 1, sl)
        _put(meta, base + 13, 3, sb)
        _put_prob(meta, base + 16, g.chance)
        _put_prob(meta, base + 26, g.chance_q16)
        _put_prob(meta, base + 36, g.activity)
    _put(meta, 274, 10, int(pd.pitch_seed) & ((1 << 64) - 1))
    for li, lane in enumerate(LANES):
        base = 284 + 81 * li
        r = _lane(pd.lane_rules, lane)
        if r is None:
            _put(meta, base + 8, 1, 1)   # pad_voices default (rule absent -> 1 voice)
            continue
        _put(meta, base, 1, 1)
        _put(meta, base + 1, 2, _signed(r.low))
        _put(meta, base + 3, 2, _signed(r.high))
        _put(meta, base + 5, 3, int(r.offset_ticks) % B)
        _put(meta, base + 8, 1, max(1, min(3, int(r.pad_voices))))
        _put_prob(meta, base + 9, r.prefer_root_fifth)
        anchor = tuple(int(a) % k for a in r.harmonic_anchor)[:16]
        _put(meta, base + 19, 1, len(anchor))
        for i, a in enumerate(anchor):
            _put(meta, base + 20 + i, 1, a)
        tr = tuple(r.transform_probs)
        if len(tr) > 4:
            raise ValueError("the device supports at most 4 counter transforms")
        _put(meta, base + 36, 1, len(tr))
        for i, (key, prob) in enumerate(tr):
            if key == "third":
                code = THIRD_KEY
            else:
                semis = int(key)
                if not -24 <= semis <= 24:
                    raise ValueError(f"counter transform out of range {key!r}")
                code = semis + 64
            _put(meta, base + 37 + i, 1, code)
            _put_prob(meta, base + 41 + 10 * i, prob)
    return meta


def _bad(what: str) -> int:
    raise ValueError(f"invalid {what}")


def encode_v2(cells: Sequence[int], gen: int, meta: Optional[Sequence[int]] = None, *,
              corrupt_cell: int | None = None, corrupt_meta: int | None = None) -> List[Symbol]:
    """One v2 frame (META + bank). ``meta=None`` gives a legacy bank-only frame whose
    length may exceed the v1 limit (device only)."""
    if not 1 <= len(cells) <= MAX_CELLS_V2:
        raise ValueError(f"bank length must be 1..{MAX_CELLS_V2}")
    if not 0 <= gen <= 127:
        raise ValueError("gen must be 0..127")
    if any(not 0 <= p <= 127 for p in cells):
        raise ValueError("pitches must be MIDI 0..127")
    meta = list(meta or ())
    if meta and (len(meta) != META_LEN or any(not 0 <= v <= 127 for v in meta)):
        raise ValueError(f"meta must be {META_LEN} values 0..127")
    ck = checksum_v2(meta, cells, gen)
    n = len(cells)
    out: List[Symbol] = [(gen, OP_BEGIN), (n >> 7, OP_LEN_HI), (n & 127, OP_LEN_LO)]
    for index, v in enumerate(meta):
        if index == corrupt_meta:
            v = (v + 1) % 128
        out.append((v, OP_META_BASE + (index & 31)))
    for index, p in enumerate(cells):
        if index == corrupt_cell:
            p = (p + 1) % 128
        out.append((p, 1 + (index & 63)))
    out += [((ck >> 14) & 127, OP_CK_HI), ((ck >> 7) & 127, OP_CK_MID), (ck & 127, OP_CK_LO), (gen, OP_COMMIT)]
    return out


def encode_snapshot(snapshot, gen: int, *, kind: int = KIND_DIRECT, token: int = 0,
                    instance: int = 0) -> List[Symbol]:
    """Complete v2 frame for a Snapshot: META (settings, constraints, rhythm and pitch
    domains) plus its bank. ``token`` 0 = direct load (next bar); 1..126 answers the
    device's dispatched request with that token (committed at the request's phrase
    boundary)."""
    return encode_v2(list(snapshot.pitch.bank), gen,
                     encode_meta(snapshot, kind=kind, token=token, instance=instance))


def encode_set_id(instance: int) -> List[Symbol]:
    """SET_ID sequence (outside a frame). Chunks must be <= 126 (status echo uses chunk+1)."""
    c = [(instance >> (7 * i)) & 127 for i in range(3)]
    if instance <= 0 or instance >= 1 << 21 or max(c) > 126:
        raise ValueError("instance id must be 1..2^21-1 with every 7-bit chunk <= 126")
    return [(c[0], OP_ID0), (c[1], OP_ID1), (c[2], OP_ID2), (sum(c) & 127, OP_SET_ID)]


def encode_query() -> List[Symbol]:
    return [(0, OP_QUERY)]


def decode_instance(chunks: Sequence[int]) -> int:
    """Instance id from the velocities of status notes 30, 31, 32 (velocity = chunk + 1)."""
    return sum((v - 1) << (7 * i) for i, v in enumerate(chunks))
