"""Parameter registry, knob conversions and momentary trigger edges (spec §2.1, §2.2).

Host boundary values are normalized floats in [0, 1]. Parameter IDs below are
stable across releases: never rename or reorder them (persistence and host
Remote Controls mappings depend on them).

Momentary triggers fire on the rising edge at normalized >= 0.5 and re-arm only
when the value falls below 0.5, so repeated "high" CC messages (MIDI bounce or a
held button) never retrigger.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Mapping, Optional, Tuple, Union

from .types import DIVISIONS, RequestKind

try:  # Single source of truth for the §2.1 quantizers when the engine module exists.
    from .euclid import (
        clamp01 as _clamp01,
        division_from_knob as _division_from_knob,
        pulses_from_density as _pulses_from_density,
        rotation_from_knob as _rotation_from_knob,
        round_half_up as _round_half_up,
        steps_from_knob as _steps_from_knob,
    )
except ImportError:  # pragma: no cover - fallback for a partial checkout
    # TODO(dedupe): identical to euclid.py; delete once euclid.py is guaranteed.
    import math

    def _round_half_up(x: float) -> int:
        return int(math.floor(x + 0.5))

    def _clamp01(x: float) -> float:
        if x != x:
            return 0.0
        return 0.0 if x < 0.0 else 1.0 if x > 1.0 else float(x)

    def _pulses_from_density(x: float, steps: int) -> int:
        return max(0, min(steps, _round_half_up(_clamp01(x) * steps)))

    def _steps_from_knob(x: float) -> int:
        return 4 + _round_half_up(28 * _clamp01(x))

    def _rotation_from_knob(x: float, steps: int) -> int:
        return max(0, min(steps - 1, _round_half_up(_clamp01(x) * (steps - 1))))

    def _division_from_knob(x: float) -> str:
        return DIVISIONS[_round_half_up(_clamp01(x) * (len(DIVISIONS) - 1))][0]


TRIGGER_THRESHOLD = 0.5

# When a knob change is applied (spec §2.1 "Apply" column).
APPLY_STEP = "next_master_step"
APPLY_BAR = "next_bar"
APPLY_REQUEST = "next_request"


@dataclass(frozen=True)
class ParamSpec:
    remote: int            # 1-based Remote Controls slot
    param_id: str          # stable host ID
    label: str
    default: float         # normalized default
    apply: str             # APPLY_STEP | APPLY_BAR | APPLY_REQUEST


# Spec §2.1, in Remote Controls order. Defaults are normalized values that
# round-trip to the documented defaults (7/16 density, 16 steps, rotation 0,
# 1/16 division, 65/35/25 % activity, 50 % variation).
PARAMS: Tuple[ParamSpec, ...] = (
    ParamSpec(1, "rhythm.density", "Density", 7 / 16, APPLY_STEP),
    ParamSpec(2, "rhythm.steps", "Steps", 12 / 28, APPLY_BAR),
    ParamSpec(3, "rhythm.rotation", "Rotation", 0.0, APPLY_STEP),
    ParamSpec(4, "rhythm.division", "Division", 2 / 6, APPLY_BAR),
    ParamSpec(5, "lane.bass.activity", "Bass Activity", 0.65, APPLY_STEP),
    ParamSpec(6, "lane.pad.activity", "Pad Activity", 0.35, APPLY_STEP),
    ParamSpec(7, "lane.counter.activity", "Counter Activity", 0.25, APPLY_STEP),
    ParamSpec(8, "generation.variation", "Variation", 0.5, APPLY_REQUEST),
)
PARAM_BY_ID: Mapping[str, ParamSpec] = {p.param_id: p for p in PARAMS}
KNOB_IDS: Tuple[str, ...] = tuple(p.param_id for p in PARAMS)

# Spec §2.2 action triggers.
ACTION_IDS: Mapping[str, RequestKind] = {
    "action.ai_rhythm": RequestKind.RHYTHM,
    "action.new_melody": RequestKind.MELODY,
    "action.new_composition": RequestKind.COMPOSITION,
}
# Spec v1.1 F13: Revert trigger (not a generation request; never calls the service).
REVERT_ID = "action.revert"
REVERT = "revert"          # value TriggerBank.feed returns for a Revert rising edge
TRIGGER_IDS: Tuple[str, ...] = tuple(ACTION_IDS) + (REVERT_ID,)
ACTION_LABELS: Mapping[str, str] = {
    "action.ai_rhythm": "AI Rhythm",
    "action.new_melody": "New Melody",
    "action.new_composition": "New Composition",
    REVERT_ID: "Revert",
}
ALL_PARAM_IDS: Tuple[str, ...] = KNOB_IDS + TRIGGER_IDS

# Ordinary rhythm/activity knobs (spec §2.4: released by AI Rhythm / New Composition commits).
RHYTHM_ACTIVITY_IDS: Tuple[str, ...] = KNOB_IDS[:7]


# --- Normalized -> value conversions (spec §2.1) ---------------------------

def round_half_up(x: float) -> int:
    return _round_half_up(x)


def clamp01(x: float) -> float:
    return _clamp01(x)


def knob_to_pulses(x: float, steps: int) -> int:
    """rhythm.density -> pulses = floor(x*steps + 0.5)."""
    return _pulses_from_density(x, steps)


def knob_to_steps(x: float) -> int:
    """rhythm.steps -> 4 + round(28x), 4..32."""
    return _steps_from_knob(x)


def knob_to_rotation(x: float, steps: int) -> int:
    """rhythm.rotation -> round(x*(steps-1)), clamped to 0..steps-1."""
    return _rotation_from_knob(x, steps)


def knob_to_division(x: float) -> str:
    """rhythm.division -> label from types.DIVISIONS (1/32 .. 1/2)."""
    return _division_from_knob(x)


def knob_to_division_ticks(x: float) -> int:
    return dict(DIVISIONS)[knob_to_division(x)]


def knob_to_activity(x: float) -> float:
    """lane.*.activity -> 0..1 relative trigger activity."""
    return clamp01(x)


def knob_to_variation(x: float) -> float:
    return clamp01(x)


# --- Value -> normalized (for display / host parameter feedback) -----------

def steps_to_knob(steps: int) -> float:
    return clamp01((steps - 4) / 28)


def pulses_to_knob(pulses: int, steps: int) -> float:
    return clamp01(pulses / steps) if steps > 0 else 0.0


def rotation_to_knob(rotation: int, steps: int) -> float:
    return clamp01(rotation / (steps - 1)) if steps > 1 else 0.0


def division_ticks_to_knob(ticks: int) -> float:
    labels = [t for _, t in DIVISIONS]
    if ticks not in labels:
        return PARAM_BY_ID["rhythm.division"].default
    return labels.index(ticks) / (len(DIVISIONS) - 1)


# --- Momentary trigger edge detection --------------------------------------

class MomentaryTrigger:
    """Rising edge at >= 0.5, re-arm below 0.5. NaN is ignored (no state change)."""

    __slots__ = ("_high",)

    def __init__(self) -> None:
        self._high = False

    @property
    def high(self) -> bool:
        return self._high

    def feed(self, value: float) -> bool:
        """Return True exactly once per rising edge."""
        if value != value:  # NaN: ignore, never fire
            return False
        if not self._high and value >= TRIGGER_THRESHOLD:
            self._high = True
            return True
        if self._high and value < TRIGGER_THRESHOLD:
            self._high = False
        return False

    def reset(self) -> None:
        self._high = False


class TriggerBank:
    """One momentary trigger per trigger ID; owned by a single device instance."""

    def __init__(self) -> None:
        self._triggers: Dict[str, MomentaryTrigger] = {a: MomentaryTrigger() for a in TRIGGER_IDS}

    def feed(self, param_id: str, value: float) -> Optional[Union[RequestKind, str]]:
        """Feed a host value; on a rising edge returns the RequestKind (generation
        actions) or ``REVERT``; otherwise None."""
        trig = self._triggers.get(param_id)
        if trig is None or not trig.feed(value):
            return None
        return REVERT if param_id == REVERT_ID else ACTION_IDS[param_id]

    def is_action(self, param_id: str) -> bool:
        return param_id in self._triggers
