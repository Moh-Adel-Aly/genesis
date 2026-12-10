"""Master Euclidean rhythm and knob conversions (spec §2.1, §4.2).

Canonical v1 pattern: ``E(i) = (((i - R) mod N) * P mod N) < P`` with
non-negative modulo. Positive R rotates right. Force-on/off overrides are
applied after the Euclidean calculation; global density 0 (a master stop)
wins over force-on.
"""
from __future__ import annotations

import math
from typing import Sequence, Tuple

from .types import DIVISIONS

STEPS_MIN = 4
STEPS_MAX = 32


def round_half_up(x: float) -> int:
    """Spec §2.1 quantizer: ``floor(x + 0.5)``."""
    return int(math.floor(x + 0.5))


def clamp01(x: float) -> float:
    """Clamp a normalized host value to [0, 1]; NaN maps to 0 (spec §2.1)."""
    if x != x:  # NaN
        return 0.0
    if x < 0.0:
        return 0.0
    if x > 1.0:
        return 1.0
    return float(x)


def euclid(n: int, p: int, r: int = 0) -> Tuple[bool, ...]:
    """Canonical v1 Euclidean pattern of length ``n`` (spec §4.2)."""
    if n <= 0:
        raise ValueError("steps must be positive")
    if not 0 <= p <= n:
        raise ValueError("pulses must be in 0..steps")
    return tuple((((i - r) % n) * p) % n < p for i in range(n))


def apply_force_steps(pattern: Sequence[bool], force: Sequence[int]) -> Tuple[bool, ...]:
    """Apply tri-state force overrides (-1 off, 0 auto, 1 on) per step index.

    Indices beyond ``len(force)`` are auto (spec §4.2, §2.3).
    """
    out = list(pattern)
    for i in range(min(len(out), len(force))):
        if force[i] > 0:
            out[i] = True
        elif force[i] < 0:
            out[i] = False
    return tuple(out)


def master_steps(n: int, p: int, r: int, force: Sequence[int] = (), stopped: bool = False) -> Tuple[bool, ...]:
    """Euclid + force overrides; ``stopped`` (density 0) silences everything."""
    if stopped:
        return (False,) * n
    return apply_force_steps(euclid(n, p, r), force)


# --- Knob conversions (spec §2.1) --------------------------------------------

def pulses_from_density(x: float, steps: int) -> int:
    """rhythm.density: ``pulses = floor(x * steps + 0.5)``, clamped 0..steps."""
    return max(0, min(steps, round_half_up(clamp01(x) * steps)))


def steps_from_knob(x: float) -> int:
    """rhythm.steps: ``4 + round(28x)`` -> 4..32."""
    return STEPS_MIN + round_half_up(28 * clamp01(x))


def rotation_from_knob(x: float, steps: int) -> int:
    """rhythm.rotation: ``round(x * (steps - 1))`` -> 0..steps-1.

    The normalized value is what is retained when steps change; call this again
    with the new step count (the result is clamped).
    """
    return max(0, min(steps - 1, round_half_up(clamp01(x) * (steps - 1))))


def division_from_knob(x: float) -> str:
    """rhythm.division enum, 7 positions in knob order (1/32 .. 1/2)."""
    idx = round_half_up(clamp01(x) * (len(DIVISIONS) - 1))
    return DIVISIONS[idx][0]


def clamp_rotation(rotation: int, steps: int) -> int:
    return max(0, min(steps - 1, rotation))


def master_step_index(phrase_tick: int, division_ticks: int, steps: int) -> int:
    """Master step at a phrase tick: ``floor(phraseTick / div) mod N`` (spec §4.2)."""
    return (phrase_tick // division_ticks) % steps


def master_onset_ticks(pattern: Sequence[bool], division_ticks: int,
                       phrase_ticks: int) -> Tuple[int, ...]:
    """Master pulse ticks in ``[0, phrase_ticks)``; phase resets at the phrase.

    A truncated final cycle is kept as-is (spec §4.2).
    """
    n = len(pattern)
    if n == 0:
        return ()
    return tuple(t for t in range(0, phrase_ticks, division_ticks)
                 if pattern[(t // division_ticks) % n])
