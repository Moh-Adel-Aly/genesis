"""Automatic music-theory pass applied to every generation (no controls).

Three parts, all deterministic and offline:

* **Syncopation** of the master rhythm as WNBD (weighted note-to-beat
  distance, Gómez et al., Bridges 2005), ranked among all rotations of the
  same Euclidean pattern. Rotation never changes evenness, only where the
  pulses fall against the beat, so the rank is what tells e.g. the plain
  5-in-16 from its bossa-nova rotation. Each genre gets a target rank derived
  from its existing ``syncopation`` span; ``best_rotation`` picks the rotation
  closest to it, preferring a pulse on beat 1.
* **Accents** follow metric theory: an accented note should sit on a strong
  metric position (beat), or be a real syncopation, i.e. an off-beat
  anticipation whose following strong beat is left empty. ``groove`` scores
  that together with syncopation fit and downbeat anchoring; it is part of the
  scorer's rhythm feature.
* **Melody revision** (``revise_melody``) rewrites single bank cells under
  melody onsets so that
    - notes on beats are chord tones of the bar's harmony (harmonic anchor),
    - a leap larger than a fifth is followed by a step back (gap fill),
    - the phrase ends on the tonic or the fifth.
  Only cells under melody onsets change, always to in-scale, unmasked pitch
  classes. The search keeps a revised candidate only if it scores better, so
  the revision can add better notes but never make a phrase worse.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Dict, List, Optional, Sequence, Tuple

from .euclid import master_onset_ticks, master_steps
from .types import BANK_RESOLUTION_TICKS, BAR_TICKS, Lane, NoteEvent, RhythmDomain, Snapshot

BEAT = 960
LEAP = 7            # semitones; larger leaps want a step back
STRONG = 0.7        # metric strength of a beat (quarter note)
TOLERANCE = 0.12    # rotations this close to the best syncopation fit count as equally good


# ----------------------------------------------------------------------------- syncopation

def wnbd(ticks: Sequence[int], period: int) -> float:
    """Weighted note-to-beat distance of a cyclic onset set (beats every 960 ticks).

    For an off-beat onset at distance T (in beats, 0 < T <= 0.5) from the nearest beat:
    1/T if the next onset comes before or at the next beat, 2/T if it comes in the beat
    after that, 1/T otherwise. On-beat onsets count 0. Mean over onsets.
    """
    ts = sorted(set(t % period for t in ticks))
    n = len(ts)
    if n == 0:
        return 0.0
    total = 0.0
    for i, t in enumerate(ts):
        nxt = ts[(i + 1) % n] + (period if i + 1 == n else 0)
        pos = t % BEAT
        if pos == 0:
            continue
        dist = min(pos, BEAT - pos) / BEAT
        e1 = t - pos + BEAT
        if nxt <= e1:
            total += 1.0 / dist
        elif nxt <= e1 + BEAT:
            total += 2.0 / dist
        else:
            total += 1.0 / dist
    return total / n


def _master(rhythm: RhythmDomain, rotation: int, phrase_ticks: int) -> Tuple[int, ...]:
    pattern = master_steps(rhythm.steps, min(rhythm.pulses, rhythm.steps), rotation,
                           rhythm.force_steps)
    return master_onset_ticks(pattern, rhythm.division_ticks, phrase_ticks)


def _downbeat_share(ticks: Sequence[int], phrase_ticks: int) -> float:
    bars = max(1, phrase_ticks // BAR_TICKS)
    hit = {t // BAR_TICKS for t in ticks if t % BAR_TICKS == 0}
    return len(hit) / bars


def rotation_table(rhythm: RhythmDomain, phrase_ticks: int) -> List[Tuple[int, float, float]]:
    """(rotation, wnbd, downbeat share) for every rotation of the master pattern."""
    out = []
    for r in range(max(1, rhythm.steps)):
        ticks = _master(rhythm, r, phrase_ticks)
        out.append((r, wnbd(ticks, phrase_ticks), _downbeat_share(ticks, phrase_ticks)))
    return out


def syncopation_rank(rhythm: RhythmDomain, phrase_ticks: int,
                     rotation: Optional[int] = None) -> Optional[float]:
    """0 = least syncopated rotation of this pattern, 1 = most; None if all rotations tie."""
    table = rotation_table(rhythm, phrase_ticks)
    values = sorted({round(w, 9) for _, w, _ in table})
    if len(values) < 2:
        return None
    r = rhythm.rotation if rotation is None else rotation
    w = round(next(w for rot, w, _ in table if rot == r % len(table)), 9)
    return values.index(w) / (len(values) - 1)


def syncopation_target(profile) -> float:
    """Target rank for a genre, from its off-1/8 syncopation span (0.1..0.7 -> 0..1)."""
    lo, hi = profile.syncopation
    mid = (lo + hi) / 2.0
    return max(0.1, min(0.9, (mid - 0.1) / 0.6))


def best_rotation(rhythm: RhythmDomain, profile, phrase_ticks: int) -> int:
    """Rotation whose syncopation rank is closest to the genre target; beat 1 preferred,
    then the smallest move from the current rotation."""
    table = rotation_table(rhythm, phrase_ticks)
    values = sorted({round(w, 9) for _, w, _ in table})
    if len(values) < 2:
        return rhythm.rotation
    target = syncopation_target(profile)
    n = len(table)

    def fit_cost(row):
        _, w, down = row
        rank = values.index(round(w, 9)) / (len(values) - 1)
        return abs(rank - target) + 0.35 * (1.0 - down)

    def move(row):
        return min((row[0] - rhythm.rotation) % n, (rhythm.rotation - row[0]) % n)

    # every rotation within TOLERANCE of the best fit is good enough: the one nearest the
    # AI's own choice wins, so different ideas keep different grooves
    best = min(fit_cost(row) for row in table)
    good = [row for row in table if fit_cost(row) <= best + TOLERANCE]
    return min(good, key=lambda row: (move(row), row[0]))[0]


# ----------------------------------------------------------------------------- accents

def _strength(tick: int) -> float:
    if tick % BAR_TICKS == 0:
        return 1.0
    if tick % 1920 == 0:
        return 0.85
    if tick % BEAT == 0:
        return 0.7
    if tick % 480 == 0:
        return 0.5
    if tick % 240 == 0:
        return 0.35
    return 0.2


def accent_fit(events: Sequence[NoteEvent], rhythm: RhythmDomain, phrase_ticks: int) -> Optional[float]:
    """Share of accented notes placed by metric theory: on a beat, or an off-beat
    anticipation whose next beat has no onset in that lane (a real syncopation)."""
    by_lane: Dict[Lane, set] = {}
    for e in events:
        by_lane.setdefault(e.lane, set()).add(e.tick)
    good = total = 0
    for e in events:
        rule = rhythm.lane_gates.get(e.lane)
        if rule is None or rule.accent_velocity <= rule.velocity or e.velocity < rule.accent_velocity:
            continue
        total += 1
        if _strength(e.tick) >= STRONG:
            good += 1
            continue
        next_beat = (e.tick // BEAT + 1) * BEAT % phrase_ticks
        if next_beat not in by_lane.get(e.lane, ()):
            good += 1
    return good / total if total else None


def groove(events: Sequence[NoteEvent], rhythm: Optional[RhythmDomain], profile,
           phrase_ticks: int, metrics: Dict[str, float]) -> Optional[float]:
    """0..1: syncopation rank fit to the genre, beat-1 anchoring, accent placement."""
    if rhythm is None or rhythm.steps <= 0:
        return None
    parts: List[Tuple[float, float]] = []
    rank = syncopation_rank(rhythm, phrase_ticks)
    if rank is not None:
        target = syncopation_target(profile)
        metrics["syncopationRank"] = rank
        metrics["syncopationTarget"] = target
        parts.append((0.45, max(0.0, 1.0 - 2.0 * abs(rank - target))))
    master = _master(rhythm, rhythm.rotation, phrase_ticks)
    if master:
        down = _downbeat_share(master, phrase_ticks)
        metrics["downbeatAnchor"] = down
        parts.append((0.25, down))
    acc = accent_fit(events, rhythm, phrase_ticks)
    if acc is not None:
        metrics["accentFit"] = acc
        parts.append((0.30, acc))
    if not parts:
        return None
    return sum(w * v for w, v in parts) / sum(w for w, _ in parts)


# ----------------------------------------------------------------------------- melody

def _chord_pcs(snapshot: Snapshot, bar: int, allowed: set) -> set:
    st = snapshot.settings
    k = len(st.scale)
    anchors = ()
    for lane in (Lane.PAD, Lane.BASS):
        rule = snapshot.pitch.lane_rules.get(lane)
        if rule is not None and rule.harmonic_anchor:
            anchors = rule.harmonic_anchor
            break
    d = anchors[bar % len(anchors)] % k if anchors else 0
    steps = (0, 2, 4) if k >= 5 else tuple(range(k))
    return {(st.root + st.scale[(d + s) % k]) % 12 for s in steps} & allowed


def _allowed_pcs(snapshot: Snapshot) -> set:
    st = snapshot.settings
    mask = snapshot.constraints.pitch_mask
    return {(st.root + deg) % 12 for i, deg in enumerate(st.scale)
            if not mask or i >= len(mask) or mask[i]}


def _nearest(pitch: int, pcs: set, lo: int, hi: int, direction: int = 0) -> Optional[int]:
    """Nearest pitch with a pitch class in ``pcs`` inside lo..hi; direction +1 / -1 only
    above / below ``pitch`` (strictly); ties go to the lower pitch."""
    best = None
    for p in range(max(0, lo), min(127, hi) + 1):
        if p % 12 not in pcs or (direction > 0 and p <= pitch) or (direction < 0 and p >= pitch):
            continue
        key = (abs(p - pitch), p)
        if best is None or key < best[0]:
            best = (key, p)
    return None if best is None else best[1]


def revise_melody(snapshot: Snapshot, events: Sequence[NoteEvent]) -> Optional[Tuple[int, ...]]:
    """A revised bank, or None when the melody already follows the rules."""
    st = snapshot.settings
    B = st.phrase_bars * BAR_TICKS
    rule = snapshot.pitch.lane_rules.get(Lane.MELODY)
    lo, hi = (rule.low, rule.high) if rule is not None else (60, 83)
    c_lo, c_hi = snapshot.constraints.ranges.get(Lane.MELODY, (0, 127))
    lo, hi = max(lo, c_lo), min(hi, c_hi)
    offset = rule.offset_ticks if rule is not None else 0
    allowed = _allowed_pcs(snapshot)
    if not allowed:
        return None
    mel = sorted((e for e in events if e.lane is Lane.MELODY), key=lambda e: e.tick)
    seen = set()
    notes = []
    for e in mel:                      # one pitch per onset (melody is monophonic)
        if e.tick not in seen:
            seen.add(e.tick)
            notes.append([e.tick, e.pitch])
    if len(notes) < 2:
        return None
    original = [p for _, p in notes]

    # 1. notes on beats are chord tones of the bar's harmony
    locked = set()
    for i, (t, p) in enumerate(notes):
        if t % BEAT == 0:
            chord = _chord_pcs(snapshot, t // BAR_TICKS, allowed)
            locked.add(i)
            if chord and p % 12 not in chord:
                q = _nearest(p, chord, lo, hi)
                if q is not None:
                    notes[i][1] = q
    # 2. a leap larger than a fifth is followed by a step back (gap fill)
    for i in range(1, len(notes) - 1):
        leap = notes[i][1] - notes[i - 1][1]
        if abs(leap) <= LEAP or (i + 1) in locked:
            continue
        nxt = notes[i + 1][1] - notes[i][1]
        if nxt * leap < 0 and abs(nxt) <= 4:
            continue                   # already steps back
        q = _nearest(notes[i][1], allowed, lo, hi, direction=-1 if leap > 0 else 1)
        if q is not None and abs(q - notes[i][1]) <= 4:
            notes[i + 1][1] = q
    # 3. the phrase ends on the tonic or the fifth
    home = {st.root % 12} | ({(st.root + 7) % 12} if 7 in st.scale else set())
    home &= allowed
    last = len(notes) - 1
    if home and notes[last][1] % 12 not in home:
        q = _nearest(notes[last][1], home, lo, hi)
        if q is not None:
            notes[last][1] = q

    if [p for _, p in notes] == original:
        return None
    bank = list(snapshot.pitch.bank)
    res = snapshot.pitch.bank_resolution_ticks or BANK_RESOLUTION_TICKS
    for (t, p), old in zip(notes, original):
        if p != old:
            cell = ((t + offset) % B) // res
            if 0 <= cell < len(bank):
                bank[cell] = p
    return tuple(bank)


def with_bank(snapshot: Snapshot, bank: Tuple[int, ...]) -> Snapshot:
    return replace(snapshot, pitch=replace(snapshot.pitch, bank=bank))
