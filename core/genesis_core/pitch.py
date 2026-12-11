"""Pitch relationships, lane registers and the local voice-leading guard (spec §4.4).

Every lane samples the shared bank at its onset tick (plus the lane's fixed
``offset_ticks``, default 0) and maps the sampled pitch deterministically:

* **Legal set.** Pitch classes ``(root + scale[i]) % 12`` for enabled pitch-mask
  degrees (spec §2.3: masks apply to transposed voices too), restricted to the
  lane's effective range. Mapping a pitch = fold by octaves into range
  (preserves pitch class), then nearest legal pitch, ties to the lower pitch.
  No legal pitch => the note is suppressed (time keeps running).
* **Melody** follows the sampled pitch (range 60-83 default).
* **Bass** maps the sampled pitch class into 36-59. On quarter-note onsets,
  with stable probability ``prefer_root_fifth`` (``unit_hash`` on
  ``STREAM_TRANSPOSE``), the pitch class is replaced by the root or fifth of
  the bar's harmonic anchor degree (whichever is circularly closer, tie
  root). Octave: closest to the previous bass note (first note: lowest).
* **Pad** builds 1-3 voices (``min(rule.pad_voices, constraints.pad_voice_limit)``):
  the mapped anchor plus diatonic third / fifth (degree +2, +4) when those
  pitch classes are allowed; chooses the closest inversion to the previous
  voicing (first chord: closest to the anchor), span <= 12 preferred.
* **Counter** applies transforms from ``transform_probs``: each entry is an
  independent Bernoulli (stable ``unit_hash``), accepted semitone offsets are
  summed, ``"third"`` then moves the result up two scale degrees. The scale
  guard maps the result to the nearest legal pitch class (tie lower) -- so
  D + 7 in C minor becomes Ab, never A natural -- unless chromatic tension is
  enabled. Octave chosen closest to the transformed pitch, avoiding leaps
  > 12 from the previous counter note when possible.
* **Guard.** Bass and pad candidates are ranked first by the number of
  low-register seconds (interval 1-2 semitones, lower note < 60) they form
  with currently sounding bass/pad notes, then by voice-leading distance.

Lanes are processed in chronological onset order, ties in
``LANE_PROCESS_ORDER`` (Melody, Bass, Pad, Counter); note-offs at a tick are
processed before note-ons (a note ending at t is not sounding at t).
"""
from __future__ import annotations

import bisect
import itertools
from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple

from .gates import Q4
from .prng import unit_hash
from .types import (BAR_TICKS, DEFAULT_RANGES, LANE_INDEX, STREAM_TRANSPOSE, Lane, LanePitchRule,
                    Settings)

LOW_REGISTER = 60
MAX_LEAP = 12
MAX_PAD_SPAN = 12


# --- Legal pitch sets --------------------------------------------------------

def scale_pitch_classes(settings: Settings) -> Tuple[int, ...]:
    return tuple((settings.root + s) % 12 for s in settings.scale)


def allowed_pitch_classes(settings: Settings, pitch_mask: Sequence[bool] = (),
                          chromatic: bool = False) -> FrozenSet[int]:
    """Scale pitch classes enabled by the global pitch mask (missing entries = on).

    With ``chromatic`` (counter chromatic tension, off in MVP) all non-scale
    classes are also legal; masked scale degrees stay forbidden.
    """
    pcs = scale_pitch_classes(settings)
    allowed = {pc for i, pc in enumerate(pcs) if i >= len(pitch_mask) or pitch_mask[i]}
    if chromatic:
        allowed |= set(range(12)) - set(pcs)
    return frozenset(allowed)


def legal_pitches(pcs: FrozenSet[int], low: int, high: int) -> Tuple[int, ...]:
    low, high = max(0, low), min(127, high)
    return tuple(p for p in range(low, high + 1) if p % 12 in pcs)


def nearest_legal(p: int, legal: Sequence[int]) -> Optional[int]:
    """Nearest member of sorted ``legal``; ties resolve to the lower pitch."""
    if not legal:
        return None
    j = bisect.bisect_left(legal, p)
    if j < len(legal) and legal[j] == p:
        return p
    below = legal[j - 1] if j > 0 else None
    above = legal[j] if j < len(legal) else None
    if below is None:
        return above
    if above is None:
        return below
    return below if p - below <= above - p else above


def fold_to_range(p: int, low: int, high: int) -> int:
    """Shift by octaves into [low, high] when possible (bounded loop)."""
    for _ in range(11):
        if p > high:
            p -= 12
        elif p < low:
            p += 12
        else:
            break
    return p


def map_to_lane(p: int, legal: Sequence[int], low: int, high: int) -> Optional[int]:
    """Fold into range, then nearest legal pitch (tie lower); None = suppress."""
    return nearest_legal(fold_to_range(p, low, high), legal)


def snap_to_pcs(p: int, pcs: FrozenSet[int]) -> Optional[int]:
    """Nearest pitch in 0..127 whose class is in ``pcs`` (tie lower)."""
    if not pcs:
        return None
    for d in range(0, 128):
        for q in (p - d, p + d):
            if 0 <= q <= 127 and q % 12 in pcs:
                return q
    return None


def diatonic_shift(p: int, settings: Settings, degrees: int) -> int:
    """Move ``p`` (snapped to the scale, tie lower) by ``degrees`` scale steps."""
    pcs = scale_pitch_classes(settings)
    q = snap_to_pcs(p, frozenset(pcs))
    if q is None:
        return p
    k = len(pcs)
    octave, pc = divmod(q - settings.root, 12)
    idx = sorted(settings.scale).index(pc) + degrees
    o2, i2 = divmod(idx, k)
    return settings.root + 12 * (octave + o2) + sorted(settings.scale)[i2]


def low_register_seconds(cands: Sequence[int], sounding: Sequence[int]) -> int:
    """Count pairs forming a 1-2 semitone interval with the lower note < 60."""
    n = 0
    for a in cands:
        for b in sounding:
            if 1 <= abs(a - b) <= 2 and min(a, b) < LOW_REGISTER:
                n += 1
    return n


def lane_range(lane: Lane, rule: Optional[LanePitchRule],
               constraint_ranges: Dict[Lane, Tuple[int, int]]) -> Tuple[int, int]:
    """Rule range intersected with the user's hard lane range (spec §5.2)."""
    lo, hi = constraint_ranges.get(lane, DEFAULT_RANGES[lane])
    if rule is not None:
        rlo, rhi = max(lo, rule.low), min(hi, rule.high)
        if rlo <= rhi:
            lo, hi = rlo, rhi
    return max(0, lo), min(127, hi)


def parse_transforms(transform_probs) -> Tuple[Tuple[object, float], ...]:
    """Validate counter transform keys: integer semitone strings or ``"third"``."""
    out = []
    for key, prob in transform_probs:
        if key == "third":
            out.append(("third", float(prob)))
        else:
            try:
                semis = int(key)
            except (TypeError, ValueError):
                raise ValueError(f"unknown counter transform {key!r}") from None
            if not -24 <= semis <= 24:
                raise ValueError(f"counter transform out of range {key!r}")
            out.append((semis, float(prob)))
    return tuple(out)


# --- Chronological voice assignment ------------------------------------------

class VoiceLeader:
    """Deterministic pitch assignment for one phrase render (spec §4.4)."""

    def __init__(self, settings: Settings, pitch_mask: Sequence[bool],
                 lane_rules: Dict[Lane, LanePitchRule], constraint_ranges: Dict[Lane, Tuple[int, int]],
                 pad_voice_limit: int, pitch_seed: int, chromatic_tension: bool = False) -> None:
        self.settings = settings
        self.seed = pitch_seed
        self.rules = lane_rules
        self.pcs = allowed_pitch_classes(settings, pitch_mask)
        self.counter_pcs = allowed_pitch_classes(settings, pitch_mask, chromatic=chromatic_tension)
        self.ranges = {lane: lane_range(lane, lane_rules.get(lane), constraint_ranges) for lane in Lane}
        self.legal = {lane: legal_pitches(self.counter_pcs if lane is Lane.COUNTER else self.pcs,
                                          *self.ranges[lane]) for lane in Lane}
        rule = lane_rules.get(Lane.PAD)
        self.pad_voices = max(1, min(3, rule.pad_voices if rule else 1, max(1, pad_voice_limit)))
        crule = lane_rules.get(Lane.COUNTER)
        self.transforms = parse_transforms(crule.transform_probs) if crule else ()
        self.prev: Dict[Lane, Tuple[int, ...]] = {}
        self.pad_degree: Optional[int] = None    # scale degree of the last regular pad chord
        self.sounding: List[Tuple[int, int, Lane, int]] = []  # (start, end, lane, pitch)

    # -- helpers
    def _sounding_pitches(self, tick: int, lanes: Tuple[Lane, ...]) -> List[int]:
        return [p for (s, e, ln, p) in self.sounding if ln in lanes and s <= tick < e]

    def _prune(self, tick: int) -> None:
        self.sounding = [n for n in self.sounding if n[1] > tick]

    def offset(self, lane: Lane) -> int:
        rule = self.rules.get(lane)
        return rule.offset_ticks if rule else 0

    # -- lanes
    def melody(self, sampled: int) -> Tuple[int, ...]:
        lo, hi = self.ranges[Lane.MELODY]
        p = map_to_lane(sampled, self.legal[Lane.MELODY], lo, hi)
        return () if p is None else (p,)

    def bass(self, sampled: int, tick: int) -> Tuple[int, ...]:
        lo, hi = self.ranges[Lane.BASS]
        legal = self.legal[Lane.BASS]
        pc = sampled % 12
        rule = self.rules.get(Lane.BASS)
        if rule is not None and rule.prefer_root_fifth > 0 and Q4(tick):
            u = unit_hash(self.seed, STREAM_TRANSPOSE, LANE_INDEX[Lane.BASS], tick)
            if u < rule.prefer_root_fifth:
                sc = self.settings.scale
                k = len(sc)
                anchor = rule.harmonic_anchor
                deg = anchor[(tick // BAR_TICKS) % len(anchor)] % k if anchor else 0
                root_pc = (self.settings.root + sc[deg]) % 12
                fifth_pc = (self.settings.root + sc[(deg + 4) % k]) % 12
                options = [x for x in (root_pc, fifth_pc) if x in self.pcs]
                if options:
                    pc = min(options, key=lambda x: (min((x - pc) % 12, (pc - x) % 12), options.index(x)))
        cands = [x for x in legal if x % 12 == pc]
        if not cands:
            p0 = map_to_lane(sampled, legal, lo, hi)
            if p0 is None:
                return ()
            cands = [x for x in legal if x % 12 == p0 % 12]
        prev = self.prev.get(Lane.BASS)
        ref = prev[0] if prev else cands[0]
        pads = self._sounding_pitches(tick, (Lane.PAD,))
        best = min(cands, key=lambda x: (low_register_seconds((x,), pads), abs(x - ref), x))
        return (best,)

    def pad(self, sampled: int, tick: int, remember: bool = True) -> Tuple[int, ...]:
        lo, hi = self.ranges[Lane.PAD]
        legal = self.legal[Lane.PAD]
        anchor_p = map_to_lane(sampled, legal, lo, hi)
        if anchor_p is None:
            return ()
        sc = self.settings.scale
        k = len(sc)
        pcs_order = [(self.settings.root + s) % 12 for s in sc]
        apc = anchor_p % 12
        voice_pcs = [apc]
        if apc in pcs_order:
            d = pcs_order.index(apc)
            if remember:
                self.pad_degree = d
            for extra in (2, 4)[: self.pad_voices - 1]:
                pc = pcs_order[(d + extra) % k]
                if pc in self.pcs and pc not in voice_pcs:
                    voice_pcs.append(pc)
        per_pc = [[x for x in legal if x % 12 == pc] for pc in voice_pcs]
        combos = [tuple(sorted(c)) for c in itertools.product(*per_pc) if len(set(c)) == len(c)]
        if not combos:
            return (anchor_p,)
        tight = [c for c in combos if c[-1] - c[0] <= MAX_PAD_SPAN]
        if tight:
            combos = tight
        prev = self.prev.get(Lane.PAD)
        basses = self._sounding_pitches(tick, (Lane.BASS,))

        def dist(c: Tuple[int, ...]) -> int:
            if prev and len(prev) == len(c):
                return sum(abs(a - b) for a, b in zip(c, prev))
            return sum(abs(a - anchor_p) for a in c)

        return min(combos, key=lambda c: (low_register_seconds(c, basses), dist(c), sum(c), c))

    def turnaround(self, sampled: int, tick: int) -> Tuple[int, ...]:
        """Pad chord on a turnaround onset: the neighbouring diatonic chord of the current one.

        Home degree h = the last regular pad chord's degree (else the sampled note's degree,
        else 0). Gentle (pad ``prefer_root_fifth`` < 0.5): degree h+5, e.g. i -> VI, one note
        moves. Strong (>= 0.5): degree h+4, e.g. i -> v / I -> V, two notes move. The step is
        taken mod the scale length (0 -> 1). Voicing as ``pad`` (closest inversion); the home
        degree is not updated, so the next regular chord resolves from it.
        """
        sc = self.settings.scale
        k = len(sc)
        h = self.pad_degree
        if h is None:
            lo, hi = self.ranges[Lane.PAD]
            a = map_to_lane(sampled, self.legal[Lane.PAD], lo, hi)
            pcs_order = [(self.settings.root + s) % 12 for s in sc]
            h = pcs_order.index(a % 12) if a is not None and a % 12 in pcs_order else 0
        rule = self.rules.get(Lane.PAD)
        strong = rule is not None and rule.prefer_root_fifth >= 0.5
        step = (4 if strong else 5) % k or 1
        target = (h + step) % k
        return self.pad(60 + (self.settings.root + sc[target]) % 12, tick, remember=False)

    def counter(self, sampled: int, tick: int) -> Tuple[int, ...]:
        lo, hi = self.ranges[Lane.COUNTER]
        legal = self.legal[Lane.COUNTER]
        p = sampled
        third = False
        for idx, (key, prob) in enumerate(self.transforms):
            if unit_hash(self.seed, STREAM_TRANSPOSE, LANE_INDEX[Lane.COUNTER], tick, idx) < prob:
                if key == "third":
                    third = True
                else:
                    p += key
        if third:
            p = diatonic_shift(p, self.settings, 2)
        p = max(0, min(127, p))
        q = snap_to_pcs(p, self.counter_pcs)  # scale guard: nearest legal pc, tie lower
        if q is None:
            return ()
        cands = [x for x in legal if x % 12 == q % 12]
        if not cands:
            r = map_to_lane(q, legal, lo, hi)
            return () if r is None else (r,)
        prev = self.prev.get(Lane.COUNTER)
        best = min(cands, key=lambda x: (prev is not None and abs(x - prev[0]) > MAX_LEAP, abs(x - q), x))
        return (best,)

    def assign(self, tick: int, lane: Lane, sampled: int, duration: int,
               turnaround: bool = False) -> Tuple[int, ...]:
        """Pitches for one lane onset (ascending = voice index); registers them as sounding."""
        self._prune(tick)
        if lane is Lane.MELODY:
            ps = self.melody(sampled)
        elif lane is Lane.BASS:
            ps = self.bass(sampled, tick)
        elif lane is Lane.PAD:
            ps = self.turnaround(sampled, tick) if turnaround else self.pad(sampled, tick)
        else:
            ps = self.counter(sampled, tick)
        if ps:
            self.prev[lane] = ps
            for p in ps:
                self.sounding.append((tick, tick + duration, lane, p))
        return ps
