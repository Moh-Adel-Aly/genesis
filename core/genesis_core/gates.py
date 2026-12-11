"""Derived gate grammar -- no additional Euclidean generators (spec §4.3).

All secondary gates are bounded Boolean templates over a common 40-tick
lattice and the single master pattern:

* ``M(t)``   -- t is an actual master pulse tick (after force/density).
* ``W(t)``   -- ``0 <= t - p < window`` where ``p`` is the latest master pulse
  at or before t; if none in ``[0, t]``, the last pulse of the phrase taken
  circularly (``t - p + B``). Half-open, so ``window = 0`` never opens.
* ``Q4/Q8/Q16(t)`` -- ``t`` divisible by 960/480/240 (transport aligned).
* ``M>>1``  -- master pulses delayed by ``delay_ticks`` (0 = one master
  division), wrapping inside the phrase: ``(p + d) mod B``. The delay is
  snapped down to the 40-tick lattice, minimum 40.

Chance classes: where Q8 and Q16 are mixed (templates containing ``Q16``),
ticks on Q8 use ``rule.chance`` and ``Q16 & !Q8`` ticks use
``rule.chance_q16`` (disjoint subclasses). All other templates use
``rule.chance``.

Thinning: ``u = unit_hash(rhythm_seed, STREAM_GATE, LANE_INDEX[lane], t)``;
accept iff ``u < activity * chance``. ``u`` depends only on (seed, lane,
phrase tick), so it never redraws per loop and thinning is monotonic in
activity.

Masks are applied after template evaluation: per-lane bar mask (user rest
mask AND AI suggested bar mask, each indexed ``bar mod len``; empty = all
bars) and the optional per-master-step mask (indexed by the master step that
contains t). No master pulse in the phrase (incl. density 0) => no lane
triggers at all.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from .prng import unit_hash
from .types import (BAR_TICKS, LANE_INDEX, LATTICE_TICKS, STREAM_GATE, GateTemplate, Lane,
                    LaneGateRule)

T = GateTemplate


class GateContext:
    """Master-derived predicates for one phrase (spec §4.3)."""

    def __init__(self, master_ticks: Sequence[int], division_ticks: int, steps: int,
                 phrase_ticks: int) -> None:
        self.master = tuple(sorted(master_ticks))
        self.master_set = frozenset(self.master)
        self.division_ticks = division_ticks
        self.steps = steps
        self.phrase_ticks = phrase_ticks
        # Latest pulse at or before each lattice tick, circular within phrase.
        self._prev: Dict[int, int] = {}
        if self.master:
            last = self.master[-1] - phrase_ticks  # circular previous pulse
            j = 0
            n = len(self.master)
            for t in range(0, phrase_ticks, LATTICE_TICKS):
                while j < n and self.master[j] <= t:
                    last = self.master[j]
                    j += 1
                self._prev[t] = t - last

    @property
    def has_pulse(self) -> bool:
        return bool(self.master)

    def lattice(self) -> range:
        return range(0, self.phrase_ticks, LATTICE_TICKS)

    def M(self, t: int) -> bool:
        return t in self.master_set

    def W(self, t: int, window: int) -> bool:
        d = self._prev.get(t)
        return d is not None and 0 <= d < window

    def distance_to_previous_pulse(self, t: int) -> Optional[int]:
        """Circular distance to the latest master onset (``near(t)`` helper)."""
        return self._prev.get(t)

    def near(self, t: int, max_distance: int = 480) -> bool:
        d = self._prev.get(t)
        return d is not None and d <= max_distance

    def step_index(self, t: int) -> int:
        return (t // self.division_ticks) % self.steps


def Q4(t: int) -> bool:
    return t % 960 == 0


def Q8(t: int) -> bool:
    return t % 480 == 0


def Q16(t: int) -> bool:
    return t % 240 == 0


def delayed_master_ticks(ctx: GateContext, delay_ticks: int) -> Tuple[int, ...]:
    d = delay_ticks if delay_ticks > 0 else ctx.division_ticks
    d = max(LATTICE_TICKS, (d // LATTICE_TICKS) * LATTICE_TICKS)
    return tuple(sorted({(p + d) % ctx.phrase_ticks for p in ctx.master}))


def template_candidates(template: GateTemplate, ctx: GateContext,
                        rule: LaneGateRule) -> List[Tuple[int, float]]:
    """Eligible ``(tick, chance)`` pairs for a template, before thinning/masks."""
    template = GateTemplate(template)
    c, c16 = rule.chance, rule.chance_q16
    w = rule.window_ticks
    out: List[Tuple[int, float]] = []
    if template is T.COUNTER_M_DELAYED:
        return [(t, c) for t in delayed_master_ticks(ctx, rule.delay_ticks)]
    for t in ctx.lattice():
        m = ctx.M(t)
        if template is T.MELODY_M:
            ok, ch = m, c
        elif template is T.BASS_M_Q8:
            ok, ch = m and Q8(t), c
        elif template is T.BASS_M_Q8_OR_Q16_W:
            ok = (m and Q8(t)) or (Q16(t) and ctx.W(t, w))
            ch = c if Q8(t) else c16
        elif template is T.BASS_Q8_W:
            ok, ch = Q8(t) and ctx.W(t, w), c
        elif template is T.PAD_M_Q4:
            ok, ch = m and Q4(t), c
        elif template is T.PAD_Q4_OR_Q8_W:
            ok, ch = (Q4(t) or Q8(t)) and ctx.W(t, w), c
        elif template is T.PAD_Q4_W:
            ok, ch = Q4(t) and ctx.W(t, w), c
        elif template is T.COUNTER_OFFGRID_W_NOT_M:
            ok = (Q8(t) or (Q16(t) and not Q8(t))) and ctx.W(t, w) and not m
            ch = c if Q8(t) else c16
        elif template is T.COUNTER_M_OR_Q8_W:
            ok, ch = (m or Q8(t)) and ctx.W(t, w), c
        else:  # pragma: no cover - closed enum
            raise ValueError(f"unknown template {template!r}")
        if ok:
            out.append((t, ch))
    return out


def _clamp01(x: float) -> float:
    if x != x or x <= 0.0:
        return 0.0
    return 1.0 if x >= 1.0 else float(x)


def bar_allowed(t: int, *masks: Sequence[bool]) -> bool:
    """True iff every non-empty mask allows the bar of ``t`` (indexed bar mod len)."""
    bar = t // BAR_TICKS
    for mask in masks:
        if mask and not mask[bar % len(mask)]:
            return False
    return True


TURNAROUND_OFFSET = BAR_TICKS + 2880   # beat 4 of the second bar of every 2-bar block


def is_turnaround_tick(t: int) -> bool:
    """Pad turnaround position: beat 4 of bar 2, 4, 6, ... (``t mod 7680 == 6720``)."""
    return t % (2 * BAR_TICKS) == TURNAROUND_OFFSET


def pad_turnaround_ticks(rule: Optional[LaneGateRule], ctx: GateContext, activity: float,
                         user_bar_mask: Sequence[bool] = (),
                         step_mask: Sequence[bool] = ()) -> Tuple[int, ...]:
    """Forced pad gates before every 2-bar boundary (automatic turnaround, no controls).

    Fires on beat 4 of every second bar whatever the template and Bernoulli thinning did,
    but only when the pad lane exists, there is a master pulse, the effective pad activity
    is above 0, the bar is not rested (user or suggested mask) and the master step is
    allowed. ``render`` plays a neighbouring chord there (``VoiceLeader.turnaround``).
    """
    if rule is None or not ctx.has_pulse or _clamp01(activity) == 0.0:
        return ()
    out = []
    for t in range(TURNAROUND_OFFSET, ctx.phrase_ticks, 2 * BAR_TICKS):
        if not bar_allowed(t, user_bar_mask, rule.suggested_bar_mask):
            continue
        if step_mask:
            s = ctx.step_index(t)
            if s < len(step_mask) and not step_mask[s]:
                continue
        out.append(t)
    return tuple(out)


def lane_triggers(lane: Lane, rule: LaneGateRule, ctx: GateContext, activity: float,
                  rhythm_seed: int, user_bar_mask: Sequence[bool] = (),
                  step_mask: Sequence[bool] = ()) -> Tuple[int, ...]:
    """Final onset ticks of one lane in the phrase (spec §4.3).

    ``activity`` is the effective (knob-overlaid) lane activity.
    """
    if not ctx.has_pulse:
        return ()
    act = _clamp01(activity)
    if act == 0.0:
        return ()
    lane_idx = LANE_INDEX[lane]
    out = []
    for t, chance in template_candidates(rule.template, ctx, rule):
        if not bar_allowed(t, user_bar_mask, rule.suggested_bar_mask):
            continue
        if step_mask:
            s = ctx.step_index(t)
            if s < len(step_mask) and not step_mask[s]:
                continue
        if unit_hash(rhythm_seed, STREAM_GATE, lane_idx, t) < act * _clamp01(chance):
            out.append(t)
    return tuple(out)
