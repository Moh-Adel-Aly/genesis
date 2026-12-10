"""Shared, frozen data model for GENESIS (spec §3, §4, §6.2).

This module is the contract every package codes against. Change it only
deliberately: field renames ripple into schemas, hashes and golden vectors.
Python names are snake_case; the JSON wire form (contracts/) is camelCase.
All musical time is integer ticks at 960 PPQ, 4/4.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping, Optional, Tuple

ALGORITHM_VERSION = "genesis-core/1"
SCHEMA_VERSION = 1

# --- Timebase (spec §3) -----------------------------------------------------
PPQ = 960
BEATS_PER_BAR = 4
BAR_TICKS = PPQ * BEATS_PER_BAR            # 3840
BANK_RESOLUTION_TICKS = 10
CELLS_PER_BAR = BAR_TICKS // BANK_RESOLUTION_TICKS  # 384
LATTICE_TICKS = 40
MIN_DURATION = 10
MAX_DURATION = 3840
PHRASE_BARS_ALLOWED = (2, 4, 8, 16)
MAX_BANK_CELLS = 16 * CELLS_PER_BAR        # 6144
MAX_EVENTS_PER_PHRASE = 4096

# Division label -> ticks. Order is the knob order for rhythm.division.
DIVISIONS: Tuple[Tuple[str, int], ...] = (
    ("1/32", 120), ("1/16T", 160), ("1/16", 240), ("1/8T", 320),
    ("1/8", 480), ("1/4", 960), ("1/2", 1920),
)
DIVISION_TICKS = dict(DIVISIONS)
TICKS_TO_DIVISION = {t: n for n, t in DIVISIONS}


def phrase_ticks(phrase_bars: int) -> int:
    return phrase_bars * BAR_TICKS


# --- PRNG streams (spec §4.1): PCG32, one stream id per concern ------------
STREAM_PITCH = 1
STREAM_OCTAVE = 2
STREAM_GATE = 3
STREAM_TRANSPOSE = 4
STREAM_VELOCITY = 5


class Lane(str, Enum):
    MELODY = "melody"
    PAD = "pad"
    BASS = "bass"
    COUNTER = "counter"


# Chronological processing order at a shared tick (spec §4.4).
LANE_PROCESS_ORDER: Tuple[Lane, ...] = (Lane.MELODY, Lane.BASS, Lane.PAD, Lane.COUNTER)
LANE_INDEX = {Lane.MELODY: 0, Lane.PAD: 1, Lane.BASS: 2, Lane.COUNTER: 3}
DEFAULT_CHANNELS = {Lane.MELODY: 1, Lane.PAD: 2, Lane.BASS: 3, Lane.COUNTER: 4}
DEFAULT_RANGES = {Lane.MELODY: (60, 83), Lane.PAD: (48, 83), Lane.BASS: (36, 59), Lane.COUNTER: (60, 95)}


class RequestKind(str, Enum):
    RHYTHM = "rhythm"
    MELODY = "melody"
    COMPOSITION = "composition"


class GateTemplate(str, Enum):
    """Closed grammar of spec §4.3. Never interpreted as code."""
    MELODY_M = "M"
    BASS_M_Q8 = "M&Q8"
    BASS_M_Q8_OR_Q16_W = "(M&Q8)|(Q16&W)"
    BASS_Q8_W = "Q8&W"
    PAD_M_Q4 = "M&Q4"
    PAD_Q4_OR_Q8_W = "(Q4|Q8)&W"
    PAD_Q4_W = "Q4&W"
    COUNTER_OFFGRID_W_NOT_M = "(Q8|(Q16&!Q8))&W&!M"
    COUNTER_M_DELAYED = "M>>1"
    COUNTER_M_OR_Q8_W = "(M|Q8)&W"


ALLOWED_TEMPLATES: Mapping[Lane, Tuple[GateTemplate, ...]] = {
    Lane.MELODY: (GateTemplate.MELODY_M,),
    Lane.BASS: (GateTemplate.BASS_M_Q8, GateTemplate.BASS_M_Q8_OR_Q16_W, GateTemplate.BASS_Q8_W),
    Lane.PAD: (GateTemplate.PAD_M_Q4, GateTemplate.PAD_Q4_OR_Q8_W, GateTemplate.PAD_Q4_W),
    Lane.COUNTER: (GateTemplate.COUNTER_OFFGRID_W_NOT_M, GateTemplate.COUNTER_M_DELAYED,
                   GateTemplate.COUNTER_M_OR_Q8_W),
}

GENRES = (
    "Melodic Techno", "Hypnotic Techno", "Minimal Techno", "Progressive House", "Deep House",
    "Organic House", "Afro House", "Trance", "Psytrance", "Breakbeat", "Drum & Bass",
    "Ambient", "Experimental", "Custom",
)
DEFAULT_SCALE = (0, 2, 3, 5, 7, 8, 10)
DEFAULT_DEGREE_WEIGHTS = (0.85, 0.25, 0.60, 0.35, 0.75, 0.30, 0.40)


# --- Events -----------------------------------------------------------------
@dataclass(frozen=True, order=False)
class NoteEvent:
    tick: int           # [0, B)
    duration: int       # [10, B - tick]
    pitch: int          # 0..127
    velocity: int       # 1..127
    lane: Lane
    channel: int        # 1..16
    voice_index: int = 0  # 0..2

    def sort_key(self):
        return (self.tick, LANE_PROCESS_ORDER.index(self.lane), self.voice_index, self.pitch)


# --- Domains (spec §6.2) ----------------------------------------------------
@dataclass(frozen=True)
class Settings:
    genre: str = "Melodic Techno"
    custom_genre: str = ""
    root: int = 0                                  # 0..11
    scale: Tuple[int, ...] = DEFAULT_SCALE          # sorted unique, contains 0
    phrase_bars: int = 4


@dataclass(frozen=True)
class LanePitchRule:
    low: int
    high: int
    offset_ticks: int = 0                          # sampling offset, default 0
    # transform semitones -> probability; "third" key means diatonic third.
    transform_probs: Tuple[Tuple[str, float], ...] = ()
    pad_voices: int = 1                            # 1..3, pad only
    prefer_root_fifth: float = 0.0                 # bass bias 0..1
    harmonic_anchor: Tuple[int, ...] = ()           # scale degree per bar (guidance)


@dataclass(frozen=True)
class PitchDomain:
    bank: Tuple[int, ...]                          # len = phrase_bars * 384, MIDI 0..127
    degree_weights: Tuple[float, ...] = DEFAULT_DEGREE_WEIGHTS
    transition_factors: Optional[Tuple[Tuple[float, ...], ...]] = None  # KxK, 0..2
    octave_up_probability: float = 0.33
    anchor: int = 60                               # MIDI of root in bank generation
    lane_rules: Mapping[Lane, LanePitchRule] = field(default_factory=dict)
    pitch_seed: int = 0                            # uint64
    bank_resolution_ticks: int = BANK_RESOLUTION_TICKS


@dataclass(frozen=True)
class LaneGateRule:
    template: GateTemplate
    window_ticks: int = 480                        # 0..960 (W)
    delay_ticks: int = 0                           # only for M>>1 (defaults to division)
    chance: float = 1.0                            # main rule chance
    chance_q16: float = 1.0                        # independent weight for Q16&!Q8 subclass
    duration_ticks: int = 240
    velocity: int = 100
    accent_velocity: int = 115                     # velocity on Q4 / master-coincident onsets
    suggested_bar_mask: Tuple[bool, ...] = ()      # AI suggestion; () = all bars
    activity: float = 1.0                          # AI default, knob overlay overrides


@dataclass(frozen=True)
class RhythmDomain:
    steps: int = 16                                # 4..32
    pulses: int = 7                                # 0..steps
    rotation: int = 0                              # 0..steps-1
    division_ticks: int = 240
    lane_gates: Mapping[Lane, LaneGateRule] = field(default_factory=dict)
    rhythm_seed: int = 0                           # uint64
    force_steps: Tuple[int, ...] = ()              # per step: -1 force off, 0 auto, 1 force on


@dataclass(frozen=True)
class Constraints:
    """User hard constraints: survive every request (spec §2.3, §2.4)."""
    pitch_mask: Tuple[bool, ...] = (True,) * 7     # per scale degree
    rest_masks: Mapping[Lane, Tuple[bool, ...]] = field(default_factory=dict)  # per bar, True = may play
    step_mask: Tuple[bool, ...] = ()               # optional per master step
    channels: Mapping[Lane, int] = field(default_factory=lambda: dict(DEFAULT_CHANNELS))
    # F14: output-stage only (-100..+100 ms); excluded from pitch/rhythm hashes.
    latency_offsets_ms: Mapping[Lane, int] = field(default_factory=lambda: {l: 0 for l in Lane})
    ranges: Mapping[Lane, Tuple[int, int]] = field(default_factory=lambda: dict(DEFAULT_RANGES))
    pad_voice_limit: int = 1
    chromatic_tension: bool = False
    locks: Tuple[str, ...] = ()


@dataclass(frozen=True)
class EffectiveControls:
    """Knob overlay (spec §2.1). None field = use snapshot value."""
    density: Optional[float] = None                # 0..1 -> pulses
    steps: Optional[int] = None
    rotation: Optional[int] = None
    division: Optional[str] = None
    bass_activity: Optional[float] = None
    pad_activity: Optional[float] = None
    counter_activity: Optional[float] = None
    variation: float = 0.5


@dataclass(frozen=True)
class Snapshot:
    settings: Settings
    pitch: PitchDomain
    rhythm: RhythmDomain
    constraints: Constraints
    generation_id: str = "00000000-0000-0000-0000-000000000000"
    parent_revision: int = 0
    request_id: str = ""
    schema_version: int = SCHEMA_VERSION
    algorithm_version: str = ALGORITHM_VERSION
