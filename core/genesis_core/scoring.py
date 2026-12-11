"""Musical fitness scoring (spec §5.3).

Heuristic, genre-relative features over rendered four-lane ``NoteEvent``
lists. Every feature score is normalized to [0, 1]; the weighted total uses
the spec's initial weights. Raw measurements are reported separately
(``ScoreReport.metrics``) and hard violations are carried alongside, so a
high score can never hide a hard failure. The threshold does not measure
musical quality objectively; calibrate by listening (T25).

Feature definitions (all genre-relative via ``GenreProfile`` target ranges;
``fit(v, lo, hi)`` is 1 inside the range and falls off linearly outside):

harmony (.24)
    0.45 consonance component + 0.25 voice leading + 0.15 low-register
    cleanliness + 0.15 resolution.
    * consonance: for every pair of notes sounding together (different lane
      or voice), interval-class consonance weighted by overlap duration x
      metrical strength of the segment start; fit to ``profile.consonance``
      and blended by ``profile.consonance_weight`` (low weight = dissonant
      genres barely penalized).
    * voice leading: per monophonic lane, mean |interval| vs
      ``profile.leap_tolerance`` and share of leaps over an octave.
    * low-register seconds: duration share of 1–2 semitone pairs below MIDI
      55, softened by ``profile.dissonance_tolerance``.
    * resolution: final melody note degree (tonic/fifth/third) and share of
      strong-beat melody notes on triad degrees.
rhythm (.20) — rhythmic complementarity
    fit of secondary-onset coincidence share to ``profile.coincidence``;
    counter onsets avoiding melody onsets; penalty for same-lane onsets
    closer than 120 ticks (clutter).
genre (.15)
    fit of melody onsets/bar (``density``), off-1/8 onset share
    (``syncopation``), empty 1/16-slot share (``sparsity``) and, when the
    rhythm domain is given, the master starting region (steps, division,
    pulses/steps).
motif (.15) — motif/contour
    melody interval 3-gram repeat rate vs ``motif_repetition``; contour
    direction-change share; distinct pitch classes / scale size vs
    ``pc_occupancy``.
loop (.12) — loop/transition
    wrap (last→first melody pitch interval and wrap gap vs median IOI) and,
    given old events, the old→new switch scored at the *actual reveal
    phase*: per lane, the last old onset before the phase vs the first new
    onset (pitch interval + timing gap).
register (.08) — register/articulation
    melody/bass mean pitch vs profile registers; duration / IOI ratio vs
    ``gate_ratio``.
novelty (.06)
    distance d to the current material for the changed domain(s): rhythm =
    onset-set Jaccard distance on (lane, tick); melody = differing or
    unmatched pitches under frozen rhythm; composition = mean of both.
    Target d* = 0.10 + 0.80 x (variation x); score = 1 / (1 + ((d − d*)/0.2)²)
    — a soft penalty, not a novelty requirement.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .genres import GenreProfile
from .types import (
    BAR_TICKS,
    Lane,
    NoteEvent,
    RequestKind,
    RhythmDomain,
)

WEIGHTS: Mapping[str, float] = {
    "harmony": 0.24,
    "rhythm": 0.20,
    "genre": 0.15,
    "motif": 0.15,
    "loop": 0.12,
    "register": 0.08,
    "novelty": 0.06,
}
ACCEPT_THRESHOLD = 0.65
REVIEWER_BONUS_CAP = 0.05

METRICS_DOC: Mapping[str, str] = {
    "harmony": "0..1 beat/duration-weighted consonance (genre-relative), voice leading, low-register seconds, resolution",
    "rhythm": "0..1 rhythmic complementarity (secondary-onset coincidence vs genre target, counter avoids melody onsets, no clutter) blended 60/40 with groove theory (syncopation rank of the rotation vs genre target, beat-1 anchoring, accents on beats or real anticipations)",
    "genre": "0..1 fit of onset density, syncopation, sparsity and master region to the genre profile ranges",
    "motif": "0..1 melody motif repetition (interval 3-grams), contour, pitch-class occupancy",
    "loop": "0..1 last-to-first wrap and old-to-new transition at the actual reveal phase",
    "register": "0..1 lane register targets and gate-length articulation",
    "novelty": "0..1 closeness of edit distance to the variation target d*=0.10+0.80x",
    "total": "weighted sum; acceptance threshold 0.65 (heuristic, not objective quality)",
}

_CONSONANCE = {0: 1.0, 7: 0.95, 5: 0.8, 3: 0.85, 4: 0.85, 8: 0.75, 9: 0.75,
               2: 0.35, 10: 0.45, 6: 0.3, 1: 0.05, 11: 0.15}
_MONO_LANES = (Lane.MELODY, Lane.BASS, Lane.COUNTER)


def fit(v: float, lo: float, hi: float, soft: Optional[float] = None) -> float:
    """1 inside [lo, hi]; linear fall-off to 0 at ``soft`` outside."""
    if soft is None:
        soft = max(hi - lo, 0.15 * max(abs(hi), abs(lo), 1e-9), 1e-9)
    if lo <= v <= hi:
        return 1.0
    d = lo - v if v < lo else v - hi
    return max(0.0, 1.0 - d / soft)


def metric_strength(tick: int) -> float:
    if tick % BAR_TICKS == 0:
        return 1.0
    if tick % 1920 == 0:
        return 0.85
    if tick % 960 == 0:
        return 0.7
    if tick % 480 == 0:
        return 0.5
    if tick % 240 == 0:
        return 0.35
    return 0.2


def interval_consonance(a: int, b: int) -> float:
    return _CONSONANCE[abs(a - b) % 12]


@dataclass(frozen=True)
class ScoreReport:
    total: float
    features: Mapping[str, float]
    metrics: Mapping[str, float]
    hard_violations: Tuple[str, ...] = ()
    threshold: float = ACCEPT_THRESHOLD

    @property
    def passed(self) -> bool:
        return not self.hard_violations and self.total >= self.threshold

    def as_dict(self) -> Dict[str, object]:
        return {"total": self.total, "features": dict(self.features),
                "metrics": dict(self.metrics), "hardViolations": list(self.hard_violations),
                "threshold": self.threshold, "passed": self.passed}


def reviewer_bonus(rank: int, n_ranked: int, cap: float = REVIEWER_BONUS_CAP) -> float:
    """Tie-break from reviewer rank position: +cap for first .. −cap for last."""
    if n_ranked <= 1:
        return cap if n_ranked == 1 and rank == 0 else 0.0
    b = cap * (1.0 - 2.0 * rank / (n_ranked - 1))
    return max(-cap, min(cap, b))


# --- helpers -------------------------------------------------------------------
def _by_lane(events: Iterable[NoteEvent]) -> Dict[Lane, List[NoteEvent]]:
    out: Dict[Lane, List[NoteEvent]] = {lane: [] for lane in Lane}
    for e in events:
        out[Lane(e.lane)].append(e)
    for lst in out.values():
        lst.sort(key=lambda e: (e.tick, e.voice_index, e.pitch))
    return out


def _mono_line(evs: Sequence[NoteEvent]) -> List[NoteEvent]:
    """One note per onset (highest pitch), chronological."""
    line: Dict[int, NoteEvent] = {}
    for e in evs:
        if e.tick not in line or e.pitch > line[e.tick].pitch:
            line[e.tick] = e
    return [line[t] for t in sorted(line)]


def _segments(events: Sequence[NoteEvent]):
    """Sweep: yields (start, end, active_events) for each constant segment."""
    bounds = sorted({e.tick for e in events} | {e.tick + e.duration for e in events})
    starts: Dict[int, List[NoteEvent]] = {}
    for e in events:
        starts.setdefault(e.tick, []).append(e)
    active: List[NoteEvent] = []
    for a, b in zip(bounds, bounds[1:]):
        active = [e for e in active if e.tick + e.duration > a] + starts.get(a, [])
        if active:
            yield a, b, active


def _degree(pitch: int, root: int, scale: Sequence[int]) -> Optional[int]:
    pc = (pitch - root) % 12
    return scale.index(pc) if pc in scale else None


def _iois(ticks: Sequence[int]) -> List[int]:
    return [b - a for a, b in zip(ticks, ticks[1:]) if b > a]


# --- features --------------------------------------------------------------------
def _harmony(lanes, events, profile, root, scale, m):
    num = den = 0.0
    low_bad = total_dur = 0.0
    for a, b, act in _segments(events):
        dur = b - a
        total_dur += dur
        if len(act) < 2:
            continue
        w = dur * metric_strength(a)
        for i in range(len(act)):
            for j in range(i + 1, len(act)):
                x, y = act[i], act[j]
                if x.lane == y.lane and x.voice_index == y.voice_index:
                    continue
                num += interval_consonance(x.pitch, y.pitch) * w
                den += w
                iv = abs(x.pitch - y.pitch)
                if 0 < iv <= 2 and max(x.pitch, y.pitch) < 55:
                    low_bad += dur
    cons = num / den if den else 1.0
    m["consonance"] = cons
    cons_fit = fit(cons, *profile.consonance)
    cons_part = 1.0 - profile.consonance_weight * (1.0 - cons_fit)

    vl_parts = []
    for lane in _MONO_LANES:
        line = _mono_line(lanes[lane])
        ivs = [abs(b.pitch - a.pitch) for a, b in zip(line, line[1:])]
        if not ivs:
            continue
        mean_iv = sum(ivs) / len(ivs)
        big = sum(1 for v in ivs if v > 12) / len(ivs)
        m[f"meanInterval.{lane.value}"] = mean_iv
        m[f"maxInterval.{lane.value}"] = float(max(ivs))
        vl_parts.append(0.7 * fit(mean_iv, 0, profile.leap_tolerance, profile.leap_tolerance)
                        + 0.3 * (1.0 - big))
    vl = sum(vl_parts) / len(vl_parts) if vl_parts else 0.5

    low_frac = low_bad / total_dur if total_dur else 0.0
    m["lowRegisterSeconds"] = low_frac
    low_clean = 1.0 - min(1.0, low_frac * 4.0 * (1.0 - 0.5 * profile.dissonance_tolerance))

    mel = _mono_line(lanes[Lane.MELODY])
    if mel:
        deg = _degree(mel[-1].pitch, root, scale)
        end = {0: 1.0, 4: 0.8, 2: 0.7}.get(deg, 0.4)
        strong = [e for e in mel if metric_strength(e.tick) >= 0.5]
        tri = (sum(1 for e in strong if _degree(e.pitch, root, scale) in (0, 2, 4)) / len(strong)
               if strong else 0.5)
        resolution = 0.5 * end + 0.5 * tri
        m["strongBeatTriadShare"] = tri
    else:
        resolution = 0.3
    return 0.45 * cons_part + 0.25 * vl + 0.15 * low_clean + 0.15 * resolution


def _rhythm(lanes, profile, m):
    onset_lanes: Dict[int, set] = {}
    for lane, evs in lanes.items():
        for e in evs:
            onset_lanes.setdefault(e.tick, set()).add(lane)
    sec = [(lane, t) for lane in (Lane.BASS, Lane.PAD, Lane.COUNTER)
           for t in sorted({e.tick for e in lanes[lane]})]
    if sec:
        coinc = sum(1 for lane, t in sec if len(onset_lanes[t] - {lane}) > 0) / len(sec)
        m["coincidence"] = coinc
        coinc_fit = fit(coinc, *profile.coincidence)
    else:
        coinc_fit = 0.7
    mel_ticks = {e.tick for e in lanes[Lane.MELODY]}
    ctr = sorted({e.tick for e in lanes[Lane.COUNTER]})
    if ctr:
        clash = sum(1 for t in ctr if t in mel_ticks) / len(ctr)
        m["counterMelodyCoincidence"] = clash
        counter_comp = 1.0 - clash
    else:
        counter_comp = 0.75
    close = n = 0
    for evs in lanes.values():
        for d in _iois(sorted({e.tick for e in evs})):
            n += 1
            close += d < 120
    clutter = close / n if n else 0.0
    m["clutter"] = clutter
    if not lanes[Lane.MELODY]:
        return 0.2
    return 0.4 * coinc_fit + 0.3 * counter_comp + 0.3 * max(0.0, 1.0 - 2.0 * clutter)


def _with_groove(base, events, rhythm, profile, B, m):
    """Blend complementarity with automatic syncopation/accent theory (theory.groove)."""
    from .theory import groove
    g = groove(events, rhythm, profile, B, m)
    if g is None:
        return base
    m["groove"] = g
    return 0.6 * base + 0.4 * g


def _genre(lanes, profile, phrase_bars, B, rhythm, m):
    parts = []
    mel_onsets = len({e.tick for e in lanes[Lane.MELODY]})
    dens = mel_onsets / phrase_bars
    m["melodyOnsetsPerBar"] = dens
    parts.append(fit(dens, *profile.density))
    mb = [e.tick for lane in (Lane.MELODY, Lane.BASS) for e in lanes[lane]]
    if mb:
        sync = sum(1 for t in mb if t % 480 != 0) / len(mb)
        m["syncopation"] = sync
        parts.append(fit(sync, *profile.syncopation))
    slots = max(1, B // 240)
    used = {e.tick // 240 for evs in lanes.values() for e in evs}
    sparsity = 1.0 - len(used) / slots
    m["sparsity"] = sparsity
    parts.append(fit(sparsity, *profile.sparsity))
    if rhythm is not None:
        ratio = rhythm.pulses / rhythm.steps if rhythm.steps else 0.0
        region = ((1.0 if rhythm.steps in profile.steps else 0.5)
                  + (1.0 if rhythm.division_ticks in profile.divisions else 0.4)
                  + fit(ratio, *profile.pulse_ratio)) / 3.0
        m["pulseRatio"] = ratio
        parts.append(region)
    return sum(parts) / len(parts)


def _motif(lanes, profile, scale, m):
    mel = _mono_line(lanes[Lane.MELODY])
    pitches = [e.pitch for e in mel]
    if len(pitches) < 2:
        return 0.3
    ivs = [b - a for a, b in zip(pitches, pitches[1:])]
    grams = [tuple(ivs[i:i + 3]) for i in range(len(ivs) - 2)]
    if len(grams) >= 2:
        rep = 1.0 - len(set(grams)) / len(grams)
        m["motifRepetition"] = rep
        rep_fit = fit(rep, *profile.motif_repetition)
    else:
        rep_fit = 0.5
    dirs = [1 if v > 0 else -1 for v in ivs if v != 0]
    if len(dirs) >= 2:
        zig = sum(1 for a, b in zip(dirs, dirs[1:]) if a != b) / (len(dirs) - 1)
        m["contourChanges"] = zig
        contour = fit(zig, 0.15, 0.7, 0.3)
    else:
        contour = 0.6
    occ = len({p % 12 for p in pitches}) / max(1, len(scale))
    m["pitchClassOccupancy"] = occ
    return 0.45 * rep_fit + 0.3 * contour + 0.25 * fit(occ, *profile.pc_occupancy)


def _interval_score(iv: int) -> float:
    iv = abs(iv)
    if iv <= 2:
        return 1.0
    if iv <= 5:
        return 0.85
    if iv <= 7:
        return 0.65
    if iv <= 12:
        return 0.45
    return 0.2


def _gap_score(gap: float, typical: float) -> float:
    if typical <= 0:
        return 0.7
    return fit(gap / typical, 0.5, 2.5, 2.0)


def _loop(lanes, old_events, B, reveal_phase, old_B, m):
    mel = _mono_line(lanes[Lane.MELODY])
    if len(mel) >= 2:
        iois = _iois([e.tick for e in mel])
        typical = statistics.median(iois) if iois else B
        wrap = 0.6 * _interval_score(mel[0].pitch - mel[-1].pitch) + \
            0.4 * _gap_score(B - mel[-1].tick + mel[0].tick, typical)
    elif mel:
        wrap = 0.7
    else:
        wrap = 0.2
    m["wrap"] = wrap
    if not old_events:
        return wrap
    old = _by_lane(old_events)
    phase = reveal_phase % old_B if old_B else 0
    parts = []
    for lane in Lane:
        new_line = _mono_line(lanes[lane])
        old_line = _mono_line(old[lane])
        if not new_line or not old_line:
            continue
        before = [e for e in old_line if e.tick < phase] if phase else []
        last = before[-1] if before else old_line[-1]
        dist_to_switch = (phase - last.tick) if before else (old_B - last.tick + phase)
        first = new_line[0]
        iois = _iois([e.tick for e in new_line])
        typical = statistics.median(iois) if iois else B
        parts.append(0.6 * _interval_score(first.pitch - last.pitch)
                     + 0.4 * _gap_score(dist_to_switch + first.tick, typical))
    trans = sum(parts) / len(parts) if parts else 0.6
    m["transition"] = trans
    return 0.5 * wrap + 0.5 * trans


def _register(lanes, profile, m):
    parts = []
    for lane, target in ((Lane.MELODY, profile.melody_register), (Lane.BASS, profile.bass_register)):
        evs = lanes[lane]
        if evs:
            mean = sum(e.pitch for e in evs) / len(evs)
            m[f"meanPitch.{lane.value}"] = mean
            parts.append(fit(mean, target[0], target[1], 12.0))
    reg = sum(parts) / len(parts) if parts else 0.5
    ratios = []
    for lane in _MONO_LANES:
        line = _mono_line(lanes[lane])
        for a, b in zip(line, line[1:]):
            ratios.append(min(1.0, a.duration / (b.tick - a.tick)))
    if ratios:
        gr = sum(ratios) / len(ratios)
        m["gateRatio"] = gr
        art = fit(gr, *profile.gate_ratio)
    else:
        art = 0.5
    return 0.5 * reg + 0.5 * art


def rhythm_distance(new: Sequence[NoteEvent], old: Sequence[NoteEvent]) -> float:
    a = {(Lane(e.lane), e.tick) for e in new}
    b = {(Lane(e.lane), e.tick) for e in old}
    union = a | b
    return len(a ^ b) / len(union) if union else 0.0


def pitch_distance(new: Sequence[NoteEvent], old: Sequence[NoteEvent]) -> float:
    a = {(Lane(e.lane), e.tick, e.voice_index): e.pitch for e in new}
    b = {(Lane(e.lane), e.tick, e.voice_index): e.pitch for e in old}
    keys = set(a) | set(b)
    if not keys:
        return 0.0
    diff = sum(1 for k in keys if a.get(k) != b.get(k))
    return diff / len(keys)


def variation_target(x: float) -> float:
    return 0.10 + 0.80 * min(1.0, max(0.0, x))


def _novelty(events, old_events, kind, variation, m):
    if old_events is None:
        return 1.0
    kind = RequestKind(kind)
    if kind is RequestKind.RHYTHM:
        d = rhythm_distance(events, old_events)
    elif kind is RequestKind.MELODY:
        d = pitch_distance(events, old_events)
    else:
        d = 0.5 * rhythm_distance(events, old_events) + 0.5 * pitch_distance(events, old_events)
    target = variation_target(variation)
    m["distance"] = d
    m["distanceTarget"] = target
    return 1.0 / (1.0 + ((d - target) / 0.2) ** 2)


def score_events(events: Sequence[NoteEvent], *, profile: GenreProfile, root: int,
                 scale: Sequence[int], phrase_bars: int,
                 old_events: Optional[Sequence[NoteEvent]] = None,
                 old_phrase_bars: Optional[int] = None, reveal_phase: int = 0,
                 kind: RequestKind = RequestKind.COMPOSITION, variation: float = 0.5,
                 rhythm: Optional[RhythmDomain] = None,
                 hard_violations: Sequence[str] = (),
                 threshold: float = ACCEPT_THRESHOLD) -> ScoreReport:
    """Score a rendered phrase. ``reveal_phase`` is the old bank's phrase
    position (ticks) at the scheduled switch; the new bank starts at 0."""
    events = list(events)
    scale = tuple(scale)
    B = phrase_bars * BAR_TICKS
    old_B = (old_phrase_bars or phrase_bars) * BAR_TICKS
    lanes = _by_lane(events)
    m: Dict[str, float] = {"events": float(len(events))}
    for lane in Lane:
        m[f"onsets.{lane.value}"] = float(len({e.tick for e in lanes[lane]}))
    f = {
        "harmony": _harmony(lanes, events, profile, root, scale, m),
        "rhythm": _with_groove(_rhythm(lanes, profile, m), events, rhythm, profile, B, m),
        "genre": _genre(lanes, profile, phrase_bars, B, rhythm, m),
        "motif": _motif(lanes, profile, scale, m),
        "loop": _loop(lanes, old_events, B, reveal_phase, old_B, m),
        "register": _register(lanes, profile, m),
        "novelty": _novelty(events, old_events, kind, variation, m),
    }
    f = {k: min(1.0, max(0.0, v)) for k, v in f.items()}
    total = sum(WEIGHTS[k] * v for k, v in f.items())
    return ScoreReport(total=total, features=f, metrics=m,
                       hard_violations=tuple(hard_violations), threshold=threshold)
