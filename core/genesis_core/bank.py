"""Shared high-speed pitch bank (spec §4.1).

Generation (one trial per 10-tick cell, ``K = len(scale)``):

* A degree cursor starts at 0 and advances ``i = (i + 1) mod K`` once per
  cell; the cell's trial degree is the cursor *before* advancing (so cell 0
  tries the root).
* ``prob = clamp01(p[i] * T[prev][i])`` where ``p`` are per-degree acceptance
  weights, ``T`` optional transition factors (default 1, bounded 0..2) and
  ``prev`` the previously accepted degree. Masked degrees have ``prob = 0``.
* Every cell draws exactly one float from the pitch stream (PCG32 stream
  ``STREAM_PITCH``) and one from the octave stream (``STREAM_OCTAVE``), even
  when the trial is rejected, so streams stay aligned when weights change.
* Accepted: ``held = anchor + scale[i] + 12 * (octave_u < octaveUpProbability)``.
  Rejected: hold the previous pitch.
* Initial held pitch: ``anchor + scale[d0]`` where ``d0`` is the root if
  enabled, else the first enabled degree.
* If every enabled degree has weight 0 the candidate is rejected
  (:class:`BankRejected`). An all-disabled mask is a manual state handled by
  the renderer (suppress notes), and is also rejected here.

Sampling: ``index = floor((tick mod B) / 10)`` with ``B = bars * 3840``.
"""
from __future__ import annotations

from typing import Optional, Sequence, Tuple

from .prng import PCG32
from .types import (BANK_RESOLUTION_TICKS, BAR_TICKS, CELLS_PER_BAR, STREAM_OCTAVE,
                    STREAM_PITCH)

MAX_TRANSITION_FACTOR = 2.0


class BankRejected(ValueError):
    """Candidate bank cannot be generated under the given weights/mask."""


def _clamp01(x: float) -> float:
    if x != x or x <= 0.0:
        return 0.0
    return 1.0 if x >= 1.0 else float(x)


def acceptance_probability(weights: Sequence[float], transitions: Optional[Sequence[Sequence[float]]],
                           prev: int, i: int) -> float:
    """``clamp01(p[i] * T[prev][i])``; T entries are first bounded to 0..2."""
    t = 1.0
    if transitions is not None:
        t = transitions[prev][i]
        if t != t:
            t = 0.0
        t = max(0.0, min(MAX_TRANSITION_FACTOR, t))
    return _clamp01(weights[i] * t)


def generate_bank(scale: Sequence[int], degree_weights: Sequence[float], seed: int,
                  phrase_bars: int = 4, anchor: int = 60, octave_up_probability: float = 0.33,
                  pitch_mask: Optional[Sequence[bool]] = None,
                  transition_factors: Optional[Sequence[Sequence[float]]] = None) -> Tuple[int, ...]:
    """Generate a complete candidate bank of ``phrase_bars * 384`` cells (spec §4.1)."""
    k = len(scale)
    if k == 0:
        raise BankRejected("empty scale")
    if len(degree_weights) != k:
        raise BankRejected("degree_weights length must equal scale length")
    if transition_factors is not None and (len(transition_factors) != k
                                           or any(len(row) != k for row in transition_factors)):
        raise BankRejected("transition_factors must be KxK")
    mask = tuple(bool(pitch_mask[i]) if pitch_mask is not None and i < len(pitch_mask) else True
                 for i in range(k))
    enabled = [i for i in range(k) if mask[i]]
    if not enabled:
        raise BankRejected("no enabled pitch degree")
    if all(_clamp01(degree_weights[i]) == 0.0 for i in enabled):
        raise BankRejected("all allowed degree probabilities are zero")
    if anchor < 0 or anchor + max(scale) + 12 > 127:
        raise BankRejected("anchor puts bank outside MIDI 0..127")

    oct_p = _clamp01(octave_up_probability)
    rng_pitch = PCG32(seed, STREAM_PITCH)
    rng_oct = PCG32(seed, STREAM_OCTAVE)

    prev = enabled[0]  # root if enabled, else first enabled degree
    held = anchor + scale[prev]
    cursor = 0
    cells = phrase_bars * CELLS_PER_BAR
    out = [0] * cells
    for c in range(cells):
        i = cursor
        cursor = (cursor + 1) % k
        u = rng_pitch.next_float()
        up = rng_oct.next_float() < oct_p
        prob = acceptance_probability(degree_weights, transition_factors, prev, i) if mask[i] else 0.0
        if u < prob:
            held = anchor + scale[i] + (12 if up else 0)
            prev = i
        out[c] = held
    return tuple(out)


def bank_duration(phrase_bars: int) -> int:
    """``B = bars * 3840`` ticks."""
    return phrase_bars * BAR_TICKS


def bank_index(tick: int, phrase_bars: int, resolution: int = BANK_RESOLUTION_TICKS) -> int:
    """``floor((tick mod B) / resolution)`` (spec §4.1)."""
    return (tick % bank_duration(phrase_bars)) // resolution


def sample_bank(bank: Sequence[int], tick: int, resolution: int = BANK_RESOLUTION_TICKS) -> int:
    """Held pitch at ``tick``; bank length defines the loop (``B = len * resolution``)."""
    return bank[(tick % (len(bank) * resolution)) // resolution]
