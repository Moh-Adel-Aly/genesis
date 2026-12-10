"""Heuristic genre mapping onto the device's 14 genres (pure Python).

There is no trained genre model here. Essentia's genre classifiers do not install on
Windows with pip (tried 2026-12-10: ``essentia`` fails to build its wheel and
``essentia-tensorflow`` has no Windows distribution), and general-purpose classifiers
(GTZAN-style rock/pop/jazz labels) do not know "Hypnotic Techno" or "Organic House" anyway.

So each GENESIS genre is described by a tempo window plus a few measurable traits
(four-on-the-floor kick, offbeat hats, syncopation, harmonic share, brightness, pads, 16th
basslines). Each genre gets a score; the scores go through a softmax. When nothing fits
(no steady electronic groove, e.g. a pop or acoustic song) the result is **Custom** with a
short hint text from the closed vocabulary in ``genesis_core.genres`` (sparse, dense,
consonant, dissonant, repetitive, syncopated), which the Custom profile understands.

The confidence is the winner's softmax share. It is a heuristic, and docs/analysis.md says
so: treat it as a suggestion, which is why the launcher does not apply genre by default.
"""
from __future__ import annotations

import math
from typing import Dict, List, Mapping, Tuple

from genesis_core.types import GENRES

# genre -> (tempo low, tempo high) where the tempo term is 1.0; it decays outside.
TEMPO_WINDOWS: Dict[str, Tuple[float, float]] = {
    "Melodic Techno": (120, 128), "Hypnotic Techno": (126, 138), "Minimal Techno": (122, 130),
    "Progressive House": (120, 127), "Deep House": (115, 124), "Organic House": (108, 122),
    "Afro House": (117, 125), "Trance": (130, 142), "Psytrance": (138, 150),
    "Breakbeat": (110, 140), "Drum & Bass": (160, 180), "Ambient": (50, 200),
    "Experimental": (50, 200),
}
TEMPERATURE = 0.1
FIT_FLOOR = 0.55      # best electronic score below this -> Custom


def _tempo_fit(bpm: float, lo: float, hi: float, width: float = 6.0) -> float:
    if lo <= bpm <= hi:
        return 1.0
    d = lo - bpm if bpm < lo else bpm - hi
    return math.exp(-(d / width) ** 2)


def _tempo_fit_any(bpm: float, lo: float, hi: float) -> float:
    """Also accept half/double time (e.g. D&B tracked at 87 bpm)."""
    return max(_tempo_fit(bpm, lo, hi), 0.9 * _tempo_fit(bpm * 2, lo, hi),
               0.9 * _tempo_fit(bpm / 2, lo, hi))


def scores(f: Mapping[str, float]) -> Dict[str, float]:
    """Raw fit 0..~1 per genre (Custom excluded). ``f`` keys, all 0..1 except bpm:

    bpm, four_on_floor, offbeat_hats, syncopation, harmonic_ratio, brightness, pad,
    bass16, percussive, density, repetition, minor (1 = minor key).
    """
    bpm = float(f["bpm"])
    fof, hats, sync = f["four_on_floor"], f["offbeat_hats"], f["syncopation"]
    harm, bright, pad = f["harmonic_ratio"], f["brightness"], f["pad"]
    bass16, perc, dens = f["bass16"], f["percussive"], f["density"]
    rep, minor = f["repetition"], f["minor"]
    # A steady kick on every beat is the strongest single cue. HPSS leaves long kicks partly in
    # the harmonic part, so the percussive share only scales it a little.
    groove = fof * (0.6 + 0.4 * perc)
    drums = max(perc, fof)
    t = {g: _tempo_fit(bpm, *w) for g, w in TEMPO_WINDOWS.items()}
    t["Drum & Bass"] = _tempo_fit_any(bpm, *TEMPO_WINDOWS["Drum & Bass"])
    s = {
        "Melodic Techno": t["Melodic Techno"] * (0.45 * groove + 0.25 * harm + 0.15 * minor + 0.15 * pad),
        "Hypnotic Techno": t["Hypnotic Techno"] * (0.45 * groove + 0.3 * rep + 0.25 * (1 - harm)),
        "Minimal Techno": t["Minimal Techno"] * (0.4 * groove + 0.3 * (1 - dens) + 0.3 * (1 - harm)),
        "Progressive House": t["Progressive House"] * (0.4 * groove + 0.3 * pad + 0.3 * harm),
        "Deep House": t["Deep House"] * (0.4 * groove + 0.25 * hats + 0.2 * (1 - bright) + 0.15 * harm),
        "Organic House": t["Organic House"] * (0.35 * groove + 0.35 * harm + 0.3 * (1 - bright)),
        "Afro House": t["Afro House"] * (0.4 * groove + 0.4 * sync + 0.2 * perc),
        "Trance": t["Trance"] * (0.35 * groove + 0.35 * pad + 0.3 * bright),
        "Psytrance": t["Psytrance"] * (0.35 * groove + 0.45 * bass16 + 0.2 * (1 - harm)),
        "Breakbeat": t["Breakbeat"] * (0.5 * perc * (1 - fof) + 0.3 * sync + 0.2 * dens),
        "Drum & Bass": t["Drum & Bass"] * (0.5 * perc * (1 - 0.5 * fof) + 0.3 * dens + 0.2 * sync),
        "Ambient": 0.6 * (1 - drums) + 0.25 * pad + 0.15 * (1 - dens),
        "Experimental": 0.30,
    }
    return {g: max(0.0, min(1.0, v)) for g, v in s.items()}


def custom_text(f: Mapping[str, float]) -> str:
    """Hint words for the Custom profile (closed vocabulary, genesis_core.genres)."""
    words: List[str] = []
    words.append("sparse" if f["density"] < 0.3 else "dense" if f["density"] > 0.6 else "")
    words.append("melodic" if f["harmonic_ratio"] > 0.6 else "")
    words.append("syncopated" if f["syncopation"] > 0.45 else "")
    words.append("repetitive" if f["repetition"] > 0.7 else "")
    return " ".join(w for w in words if w)


def classify(f: Mapping[str, float]) -> Tuple[str, float, Dict[str, object]]:
    """(genre, confidence, detail). Genre is one of types.GENRES."""
    raw = scores(f)
    best_name = max(raw, key=lambda g: (raw[g], -GENRES.index(g)))
    exps = {g: math.exp(v / TEMPERATURE) for g, v in raw.items()}
    total = sum(exps.values())
    probs = {g: e / total for g, e in exps.items()}
    ranked = sorted(probs.items(), key=lambda kv: (-kv[1], GENRES.index(kv[0])))
    detail: Dict[str, object] = {
        "method": "heuristic",
        "scores": [[g, round(p, 3)] for g, p in ranked[:5]],
        "features": {k: round(float(v), 3) for k, v in f.items()},
    }
    if raw[best_name] < FIT_FLOOR:
        text = custom_text(f)
        detail["customGenre"] = text
        detail["reason"] = (f"no GENESIS genre fits well (best: {best_name} {raw[best_name]:.2f}); "
                            "using Custom with hint words")
        detail["closest"] = best_name
        return "Custom", round(1.0 - raw[best_name], 3) * 0.5, detail
    return best_name, round(probs[best_name], 3), detail
