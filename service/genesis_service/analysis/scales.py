"""Key and scale estimation from a 12-bin pitch-class profile (pure Python, no numpy).

The device's scale popup (``host/nitro/genesis/build.py`` SCALES, docs/device.md) has 11 real
scales plus "Active scale". We only ever suggest one of the 11.

Method:

1. Tonic and major/minor quality: correlate the profile with the 24 rotated
   Krumhansl-Kessler key profiles (Krumhansl 1990, the standard published values). An
   optional bass profile (pitch classes in the low register) is mixed in, because the bass
   usually sits on the tonic in the electronic music GENESIS targets.
2. Mode: for the chosen tonic, score every device scale of the same quality by how much of
   the profile's energy falls inside the scale, with a small per-note penalty so that a
   7-note scale wins over a 5-note pentatonic unless the two extra notes are really absent.
   A small prior favours Natural Minor / Major over the modal scales.

Confidence values are margins, not probabilities: they say how clearly the winner beat the
runner-up. Relative keys (C major vs A minor) share their notes, so a low key confidence
usually means "one of those two".
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

# Device order (docs/device.md setup.scale). "Active scale" (index 11) keeps the
# device's current scale and is never suggested by the analysis.
DEVICE_SCALES: Tuple[Tuple[str, Tuple[int, ...]], ...] = (
    ("Natural Minor", (0, 2, 3, 5, 7, 8, 10)),
    ("Major", (0, 2, 4, 5, 7, 9, 11)),
    ("Dorian", (0, 2, 3, 5, 7, 9, 10)),
    ("Phrygian", (0, 1, 3, 5, 7, 8, 10)),
    ("Lydian", (0, 2, 4, 6, 7, 9, 11)),
    ("Mixolydian", (0, 2, 4, 5, 7, 9, 10)),
    ("Locrian", (0, 1, 3, 5, 6, 8, 10)),
    ("Harmonic Minor", (0, 2, 3, 5, 7, 8, 11)),
    ("Melodic Minor", (0, 2, 3, 5, 7, 9, 11)),
    ("Minor Pentatonic", (0, 3, 5, 7, 10)),
    ("Major Pentatonic", (0, 2, 4, 7, 9)),
)
DEVICE_SCALE_COUNT = 12          # including "Active scale"
SCALE_NAMES = tuple(n for n, _ in DEVICE_SCALES)
SCALE_INTERVALS: Dict[str, Tuple[int, ...]] = dict(DEVICE_SCALES)

# Krumhansl-Kessler probe-tone profiles (Krumhansl, "Cognitive Foundations of Musical Pitch", 1990).
KK_MAJOR = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
KK_MINOR = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)

_QUALITY = {
    "Natural Minor": "minor", "Dorian": "minor", "Phrygian": "minor", "Locrian": "minor",
    "Harmonic Minor": "minor", "Melodic Minor": "minor", "Minor Pentatonic": "minor",
    "Major": "major", "Lydian": "major", "Mixolydian": "major", "Major Pentatonic": "major",
}
_PRIOR = {"Natural Minor": 0.03, "Major": 0.03}
_NOTE_PENALTY = 0.02             # per scale note; pentatonic must earn its 2 missing notes
BASS_WEIGHT = 0.5


@dataclass(frozen=True)
class KeyEstimate:
    root: int                    # 0..11
    quality: str                 # "major" | "minor"
    scale: str                   # one of SCALE_NAMES
    key_confidence: float        # 0..1
    scale_confidence: float      # 0..1
    candidates: Tuple[Tuple[str, float], ...]   # top keys, e.g. ("A minor", 0.81)
    scale_scores: Tuple[Tuple[str, float], ...]  # scales for the chosen tonic, best first

    @property
    def scale_index(self) -> int:
        return SCALE_NAMES.index(self.scale)

    @property
    def intervals(self) -> Tuple[int, ...]:
        return SCALE_INTERVALS[self.scale]

    @property
    def label(self) -> str:
        return f"{NOTE_NAMES[self.root]} {self.scale}"


def _normalize(v: Sequence[float]) -> List[float]:
    vals = [max(0.0, float(x)) for x in v]
    if len(vals) != 12:
        raise ValueError("a pitch-class profile has 12 values")
    s = sum(vals)
    return [x / s for x in vals] if s > 0 else [0.0] * 12


def _pearson(a: Sequence[float], b: Sequence[float]) -> float:
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    da = [x - ma for x in a]
    db = [y - mb for y in b]
    num = sum(x * y for x, y in zip(da, db))
    den = math.sqrt(sum(x * x for x in da) * sum(y * y for y in db))
    return num / den if den > 0 else 0.0


def _rot(profile: Sequence[float], root: int) -> List[float]:
    """Profile for tonic ``root``: index pc gets the weight of interval (pc - root)."""
    return [profile[(pc - root) % 12] for pc in range(12)]


def key_correlations(chroma: Sequence[float], bass: Optional[Sequence[float]] = None
                     ) -> List[Tuple[float, int, str]]:
    """All 24 (correlation, root, quality), best first."""
    c = _normalize(chroma)
    if bass is not None and sum(bass) > 0:
        b = _normalize(bass)
        c = [(1 - BASS_WEIGHT) * x + BASS_WEIGHT * y for x, y in zip(c, b)]
    out = []
    for root in range(12):
        out.append((_pearson(c, _rot(KK_MAJOR, root)), root, "major"))
        out.append((_pearson(c, _rot(KK_MINOR, root)), root, "minor"))
    out.sort(key=lambda t: (-t[0], t[1], t[2]))
    return out


def scale_fit(chroma: Sequence[float], root: int, intervals: Sequence[int]) -> float:
    """Share of profile energy inside the scale minus a per-note penalty."""
    c = _normalize(chroma)
    inside = sum(c[(root + i) % 12] for i in intervals)
    return inside - _NOTE_PENALTY * len(intervals)


def _margin(best: float, second: float, scale: float) -> float:
    return max(0.0, min(1.0, (best - second) / scale))


def rank_scales(profile: Sequence[float], root: int, quality: Optional[str] = None
                ) -> List[Tuple[str, float]]:
    """Device scales for ``root`` by fit, best first (only ``quality`` scales if given)."""
    scores = []
    for name, iv in DEVICE_SCALES:
        if quality is not None and _QUALITY[name] != quality:
            continue
        scores.append((name, scale_fit(profile, root, iv) + _PRIOR.get(name, 0.0)))
    scores.sort(key=lambda t: (-t[1], SCALE_NAMES.index(t[0])))
    return scores


def scale_margin(scores: Sequence[Tuple[str, float]]) -> float:
    return round(_margin(scores[0][1], scores[1][1], 0.08), 3)


def estimate_key(chroma: Sequence[float], bass: Optional[Sequence[float]] = None) -> KeyEstimate:
    if sum(max(0.0, float(x)) for x in chroma) <= 0:
        raise ValueError("silent or empty pitch-class profile")
    ranked = key_correlations(chroma, bass)
    r_best, root, quality = ranked[0]
    # The device's "Key" is the root only, so its confidence is the margin to the best key
    # with a *different* root. Major vs minor on the same root is the scale's question.
    r_other_root = next(v for v, r, _ in ranked if r != root)
    # Correlation margins of ~0.15 are already a clear call.
    key_conf = round(max(0.0, r_best) * _margin(r_best, r_other_root, 0.15) ** 0.5, 3)
    same_root_other = next(v for v, r, q in ranked if r == root and q != quality)
    quality_clear = r_best - same_root_other >= 0.04
    scores = rank_scales(chroma, root, quality if quality_clear else None)
    scale_conf = round(_margin(scores[0][1], scores[1][1], 0.08), 3)
    quality = _QUALITY[scores[0][0]]
    cands = tuple((f"{NOTE_NAMES[r]} {q}", round(v, 3)) for v, r, q in ranked[:4])
    return KeyEstimate(root=root, quality=quality, scale=scores[0][0], key_confidence=key_conf,
                       scale_confidence=scale_conf, candidates=cands,
                       scale_scores=tuple((n, round(v, 3)) for n, v in scores[:4]))
