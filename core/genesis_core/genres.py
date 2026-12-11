"""Genre profiles (spec §5.3, §5.4): tunable target ranges, not genre rules.

A profile serves two purposes:

* **Scoring targets** — ranges for measured features (onset density,
  syncopation, consonance, sparsity, ...). The scorer rewards being inside a
  range and softly penalizes distance outside it, so sparse or dissonant
  genres are judged against their own targets, not a universal rule.
* **Generation defaults** — the bounded search region (master starting
  region, gate templates, windows, durations, pitch weights) used by the
  Local planner and to fill optional recipe fields (spec §5.1 step 2).

``Custom`` maps to a neutral profile adjusted by *hints*: words from the
user's text that match a small closed vocabulary. The text is data only; it
is never interpreted as instructions, and unmatched words are ignored.

All values are seeds for listening calibration (spec T25), not facts.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Mapping, Optional, Tuple

from .types import (
    ALLOWED_TEMPLATES,
    DEFAULT_DEGREE_WEIGHTS,
    GENRES,
    Lane,
    RequestKind,
)

Span = Tuple[float, float]

CUSTOM_TEXT_MAX = 1000


@dataclass(frozen=True)
class GenreProfile:
    name: str
    # --- master starting region (spec §5.4) ---
    steps: Tuple[int, ...]
    divisions: Tuple[int, ...]               # division ticks
    pulse_ratio: Span                        # pulses / steps
    # --- scoring targets ---
    density: Span                            # melody (master) onsets per bar
    syncopation: Span                        # share of melody+bass onsets off the 1/8 grid
    consonance: Span                         # beat/duration-weighted consonance 0..1
    consonance_weight: float                 # 0..1: how much consonance fit matters
    sparsity: Span                           # share of 1/16 slots with no onset in any lane
    coincidence: Span                        # share of secondary onsets coinciding with another lane
    motif_repetition: Span                   # melody interval 3-gram repeat rate
    pc_occupancy: Span                       # distinct melody pitch classes / scale size
    leap_tolerance: float                    # comfortable mean melodic interval, semitones
    melody_register: Span                    # target mean MIDI pitch, melody
    bass_register: Span                      # target mean MIDI pitch, bass
    gate_ratio: Span                         # duration / inter-onset interval
    dissonance_tolerance: float              # 0..1, softens low-register clash penalty
    # --- generation defaults (search region) ---
    templates: Mapping[str, Tuple[str, ...]] = field(default_factory=dict)
    window: Tuple[int, int] = (240, 720)
    chance: Span = (0.6, 1.0)
    durations: Mapping[str, Tuple[int, int]] = field(default_factory=dict)
    velocity: Tuple[int, int] = (90, 112)
    octave_up: Span = (0.2, 0.45)
    transition_bias: Span = (0.0, 0.6)
    bass_root_fifth: Span = (0.3, 0.8)
    counter_transforms: Tuple[Tuple[Tuple[str, float], ...], ...] = (
        (("7", 0.25), ("12", 0.25)),
        (("12", 0.35),),
        (("7", 0.3), ("third", 0.2)),
    )
    degree_weight_choices: Tuple[Tuple[float, ...], ...] = (
        DEFAULT_DEGREE_WEIGHTS,
        (0.90, 0.20, 0.70, 0.30, 0.80, 0.25, 0.35),
        (0.80, 0.40, 0.55, 0.45, 0.70, 0.35, 0.45),
    )
    harmonic_anchor: Tuple[int, ...] = (0, 5, 3, 4)   # scale degree per bar, cycled
    pad_voices: int = 1
    hints: Tuple[str, ...] = ()


_ALL_TEMPLATES = {lane.value: tuple(t.value for t in ALLOWED_TEMPLATES[lane]) for lane in Lane}
_DUR = {"melody": (120, 360), "bass": (200, 400), "pad": (720, 1920), "counter": (100, 240)}

_BASE = GenreProfile(
    name="Custom",
    steps=(8, 16, 32), divisions=(240, 480), pulse_ratio=(0.25, 0.6),
    density=(2.0, 10.0), syncopation=(0.15, 0.7), consonance=(0.5, 1.0),
    consonance_weight=0.5, sparsity=(0.15, 0.8), coincidence=(0.2, 0.9),
    motif_repetition=(0.2, 0.85), pc_occupancy=(0.3, 0.9), leap_tolerance=5.0,
    melody_register=(62.0, 78.0), bass_register=(36.0, 52.0), gate_ratio=(0.3, 1.0),
    dissonance_tolerance=0.5, templates=_ALL_TEMPLATES, durations=_DUR,
)



# Genres whose pad turnaround moves two notes toward the dominant (render.py); the rest
# use the gentle one-note move.
STRONG_TURNAROUND = frozenset({"Melodic Techno", "Hypnotic Techno", "Progressive House", "Trance",
                               "Psytrance", "Breakbeat", "Drum & Bass"})

def _p(name: str, **kw: Any) -> GenreProfile:
    return replace(_BASE, name=name, **kw)


PROFILES: Dict[str, GenreProfile] = {
    p.name: p for p in (
        _p("Melodic Techno", steps=(16,), divisions=(240,), pulse_ratio=(5 / 16, 10 / 16),
           density=(4.0, 10.0), syncopation=(0.2, 0.6), consonance=(0.65, 1.0),
           consonance_weight=0.8, sparsity=(0.2, 0.7), coincidence=(0.3, 0.85),
           motif_repetition=(0.3, 0.8), pc_occupancy=(0.4, 0.9), dissonance_tolerance=0.3),
        _p("Hypnotic Techno", steps=(8, 16, 32), divisions=(240, 480), pulse_ratio=(0.25, 0.55),
           density=(2.0, 8.0), syncopation=(0.15, 0.55), consonance=(0.55, 1.0),
           consonance_weight=0.6, sparsity=(0.3, 0.8), motif_repetition=(0.5, 0.95),
           pc_occupancy=(0.2, 0.7), leap_tolerance=4.0, gate_ratio=(0.25, 0.8)),
        _p("Minimal Techno", steps=(8, 16, 32), divisions=(240, 480), pulse_ratio=(0.2, 0.5),
           density=(1.5, 7.0), syncopation=(0.15, 0.6), consonance=(0.55, 1.0),
           consonance_weight=0.6, sparsity=(0.45, 0.88), motif_repetition=(0.45, 0.95),
           pc_occupancy=(0.15, 0.6), leap_tolerance=4.0, gate_ratio=(0.2, 0.7)),
        _p("Progressive House", steps=(16,), divisions=(240,), pulse_ratio=(5 / 16, 9 / 16),
           density=(4.0, 9.0), syncopation=(0.3, 0.7), consonance=(0.7, 1.0),
           consonance_weight=0.85, sparsity=(0.2, 0.65), motif_repetition=(0.35, 0.8),
           dissonance_tolerance=0.3, gate_ratio=(0.4, 1.0)),
        _p("Deep House", steps=(16,), divisions=(240, 480), pulse_ratio=(0.3, 0.55),
           density=(3.0, 8.0), syncopation=(0.3, 0.7), consonance=(0.6, 0.95),
           consonance_weight=0.75, sparsity=(0.25, 0.7), gate_ratio=(0.5, 1.0)),
        _p("Organic House", steps=(16,), divisions=(240, 320), pulse_ratio=(0.3, 0.55),
           density=(3.0, 8.0), syncopation=(0.3, 0.7), consonance=(0.65, 1.0),
           consonance_weight=0.8, sparsity=(0.25, 0.7), gate_ratio=(0.5, 1.0)),
        _p("Afro House", steps=(16,), divisions=(240, 160), pulse_ratio=(0.35, 0.65),
           density=(5.0, 10.0), syncopation=(0.4, 0.8), consonance=(0.65, 1.0),
           consonance_weight=0.75, sparsity=(0.15, 0.6), coincidence=(0.2, 0.7)),
        _p("Trance", steps=(16,), divisions=(240,), pulse_ratio=(0.45, 0.8),
           density=(7.0, 13.0), syncopation=(0.1, 0.45), consonance=(0.75, 1.0),
           consonance_weight=0.9, sparsity=(0.05, 0.5), motif_repetition=(0.4, 0.85),
           leap_tolerance=6.0, dissonance_tolerance=0.2, octave_up=(0.3, 0.5)),
        _p("Psytrance", steps=(16,), divisions=(240,), pulse_ratio=(9 / 16, 13 / 16),
           density=(9.0, 14.0), syncopation=(0.1, 0.4), consonance=(0.5, 1.0),
           consonance_weight=0.6, sparsity=(0.0, 0.35), coincidence=(0.4, 0.95),
           gate_ratio=(0.2, 0.6), durations={**_DUR, "bass": (100, 200), "pad": (480, 1440)}),
        _p("Breakbeat", steps=(16,), divisions=(240,), pulse_ratio=(0.3, 0.6),
           density=(4.0, 10.0), syncopation=(0.4, 0.85), consonance=(0.6, 1.0),
           consonance_weight=0.7, sparsity=(0.2, 0.7)),
        _p("Drum & Bass", steps=(16, 32), divisions=(240, 120), pulse_ratio=(0.3, 0.6),
           density=(5.0, 14.0), syncopation=(0.35, 0.8), consonance=(0.6, 1.0),
           consonance_weight=0.7, sparsity=(0.15, 0.7), leap_tolerance=6.0),
        _p("Ambient", steps=(8, 16, 32), divisions=(480, 960, 1920), pulse_ratio=(0.12, 0.4),
           density=(0.25, 3.0), syncopation=(0.0, 0.5), consonance=(0.7, 1.0),
           consonance_weight=0.7, sparsity=(0.6, 1.0), coincidence=(0.0, 0.8),
           gate_ratio=(0.75, 1.0), window=(480, 960), chance=(0.4, 0.9),
           durations={"melody": (480, 1920), "bass": (960, 1920), "pad": (1920, 3840),
                      "counter": (480, 960)},
           velocity=(70, 100), transition_bias=(0.3, 0.9)),
        _p("Experimental", steps=(7, 11, 13, 16, 24, 32), divisions=(120, 160, 240, 320, 480, 960),
           pulse_ratio=(0.1, 0.9), density=(0.5, 14.0), syncopation=(0.2, 0.9),
           consonance=(0.2, 0.9), consonance_weight=0.2, sparsity=(0.1, 0.95),
           coincidence=(0.0, 0.9), motif_repetition=(0.0, 0.7), pc_occupancy=(0.3, 1.0),
           leap_tolerance=9.0, gate_ratio=(0.1, 1.0), dissonance_tolerance=0.9,
           transition_bias=(0.0, 0.3)),
        _BASE,
    )
}

assert set(PROFILES) == set(GENRES), "every genre in types.GENRES needs a profile"

# --- Custom hints: closed vocabulary, data only --------------------------------
_HINT_WORDS: Mapping[str, Tuple[str, ...]] = {
    "sparse": ("sparse", "minimal", "ambient", "slow", "calm", "spacious", "airy", "quiet"),
    "dense": ("dense", "busy", "fast", "driving", "energetic", "rolling", "relentless"),
    "dissonant": ("dark", "dissonant", "noisy", "atonal", "industrial", "weird", "abrasive"),
    "consonant": ("melodic", "uplifting", "euphoric", "bright", "consonant", "warm", "dreamy"),
    "repetitive": ("hypnotic", "repetitive", "loop", "loopy", "trance", "mantra"),
    "syncopated": ("syncopated", "broken", "swing", "swung", "funky", "groovy", "shuffle"),
}
_WORD_TO_HINT = {w: h for h, ws in _HINT_WORDS.items() for w in ws}
HINTS = tuple(_HINT_WORDS)


def custom_hints(text: Any) -> Tuple[str, ...]:
    """Extract hint labels from custom genre text (max 1,000 chars).

    Only exact matches against a closed vocabulary count; everything else,
    including instruction-like content, is ignored. Returns sorted labels.
    """
    if not isinstance(text, str):
        return ()
    words = re.findall(r"[a-z]+", text[:CUSTOM_TEXT_MAX].lower())
    return tuple(sorted({_WORD_TO_HINT[w] for w in words if w in _WORD_TO_HINT}))


def _shift(span: Span, delta: float, lo: float, hi: float) -> Span:
    a, b = span
    return (min(max(a + delta, lo), hi), min(max(b + delta, lo), hi))


def _apply_hints(p: GenreProfile, hints: Tuple[str, ...]) -> GenreProfile:
    for h in hints:
        if h == "sparse":
            p = replace(p, pulse_ratio=(0.12, 0.4), density=(0.5, 5.0),
                        sparsity=_shift(p.sparsity, 0.2, 0.0, 1.0), divisions=(240, 480, 960),
                        gate_ratio=(0.5, 1.0))
        elif h == "dense":
            p = replace(p, pulse_ratio=(0.45, 0.8), density=(6.0, 14.0),
                        sparsity=_shift(p.sparsity, -0.2, 0.0, 1.0), divisions=(240,))
        elif h == "dissonant":
            p = replace(p, consonance=(0.3, 0.9), consonance_weight=0.3, dissonance_tolerance=0.8)
        elif h == "consonant":
            p = replace(p, consonance=(0.7, 1.0), consonance_weight=0.85, dissonance_tolerance=0.25)
        elif h == "repetitive":
            p = replace(p, motif_repetition=(0.5, 0.95), pc_occupancy=(0.2, 0.7))
        elif h == "syncopated":
            p = replace(p, syncopation=(0.4, 0.85))
    return replace(p, hints=hints)


def get_profile(genre: Any, custom_text: Any = "") -> GenreProfile:
    """Profile for a genre name; unknown names and Custom get the neutral
    profile (Custom additionally adjusted by validated hints)."""
    if genre == "Custom":
        return _apply_hints(PROFILES["Custom"], custom_hints(custom_text))
    return PROFILES.get(genre if isinstance(genre, str) else "", PROFILES["Custom"])


# --- Default recipe region (fills optional planner fields) ---------------------
def default_counter_mask(phrase_bars: int) -> Tuple[bool, ...]:
    """AI counter window: bar 2 of each four-bar group (bar 2 for 2-bar phrases)."""
    return tuple(i % 4 == 1 for i in range(phrase_bars))


def degree_weight_choices(profile: GenreProfile, k: int) -> Tuple[Tuple[float, ...], ...]:
    if k == 7:
        return profile.degree_weight_choices
    generic = tuple(0.85 if i == 0 else 0.65 if i in (2, 4) else 0.35 for i in range(k))
    return (generic,)


def default_field_specs(profile: GenreProfile, kind: RequestKind, scale_len: int,
                        phrase_bars: int, lanes: Optional[Tuple[Lane, ...]] = None
                        ) -> Dict[str, Any]:
    """Recipe field specs (fixed value, {"min","max"} or {"choices"}) for
    every field mutable by ``kind``. Used by the Local planner and to fill
    optional fields omitted by any planner."""
    lanes = lanes or tuple(Lane)
    out: Dict[str, Any] = {}
    kind = RequestKind(kind)
    if kind in (RequestKind.RHYTHM, RequestKind.COMPOSITION):
        lo_r, hi_r = profile.pulse_ratio
        out["rhythm.steps"] = {"choices": list(profile.steps)}
        max_steps = max(profile.steps)
        out["rhythm.pulses"] = {"min": max(1, int(lo_r * min(profile.steps))),
                                "max": max(1, min(max_steps, round(hi_r * max_steps)))}
        out["rhythm.rotation"] = {"min": 0, "max": max(0, min(profile.steps) - 1)}
        out["rhythm.divisionTicks"] = {"choices": list(profile.divisions)}
        for lane in lanes:
            ln = lane.value
            pre = f"rhythm.lane.{ln}."
            out[pre + "template"] = {"choices": list(profile.templates.get(ln, _ALL_TEMPLATES[ln]))}
            if lane is not Lane.MELODY:
                out[pre + "windowTicks"] = {"min": profile.window[0], "max": profile.window[1]}
                out[pre + "chance"] = {"min": profile.chance[0], "max": profile.chance[1]}
                out[pre + "chanceQ16"] = {"min": profile.chance[0] * 0.5, "max": profile.chance[1]}
            d = profile.durations.get(ln, _DUR[ln])
            out[pre + "durationTicks"] = {"min": d[0], "max": d[1]}
            out[pre + "velocity"] = {"min": profile.velocity[0], "max": profile.velocity[1]}
            if lane is Lane.COUNTER:
                out[pre + "suggestedBarMask"] = list(default_counter_mask(phrase_bars))
    if kind in (RequestKind.MELODY, RequestKind.COMPOSITION):
        out["pitch.degreeWeights"] = {"choices": [list(c) for c in degree_weight_choices(profile, scale_len)]}
        out["pitch.octaveUpProbability"] = {"min": profile.octave_up[0], "max": profile.octave_up[1]}
        out["pitch.transitionBias"] = {"min": profile.transition_bias[0], "max": profile.transition_bias[1]}
        out["pitch.lane.counter.transformProbs"] = {
            "choices": [dict(c) for c in profile.counter_transforms]}
        out["pitch.lane.bass.preferRootFifth"] = {"min": profile.bass_root_fifth[0],
                                                  "max": profile.bass_root_fifth[1]}
        out["pitch.lane.pad.padVoices"] = profile.pad_voices
        # pad turnaround strength (render: gentle < 0.5 <= strong); the AI may override it
        out["pitch.lane.pad.preferRootFifth"] = 1.0 if profile.name in STRONG_TURNAROUND else 0.0
        anchor = [d % scale_len for d in profile.harmonic_anchor]
        out["pitch.harmonicAnchor"] = [anchor[i % len(anchor)] for i in range(phrase_bars)]
    return out
