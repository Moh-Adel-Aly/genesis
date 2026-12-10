"""Deterministic local starter snapshot (spec §2.1, §2.3, §4.1, §4.3, §8).

Used when no valid saved state exists and as the offline baseline. Values are
the spec's proposed defaults, not genre definitions:

* rhythm 16 steps, 7 pulses (density 7/16), rotation 0, 1/16.
* melody ``M`` (activity 1.0, duration auto = 0.7 x division);
  bass ``(M&Q8)|(Q16&W)`` "eighths with sixteenth additions", activity 0.65,
  312 ticks; pad ``(Q4|Q8)&W`` "quarter/eighth anchors, sustained", activity
  0.35, 864 ticks; counter ``(Q8|(Q16&!Q8))&W&!M`` "complementary accents",
  activity 0.25, 144 ticks, suggested bar mask bar 2 of 4 (bar 2 of 2 for
  2-bar phrases; masks repeat per four-bar group for 8/16 bars).
* pitch: C natural-minor weights (or 0.85 root / 0.5 other degrees for other
  scale sizes), octave-up 0.33, anchor MIDI ``60 + root``, counter transforms
  +7 and +12 at 0.25 each (independent), mono pad.
"""
from __future__ import annotations

from .bank import generate_bank
from .types import (DEFAULT_DEGREE_WEIGHTS, DEFAULT_RANGES, Constraints, GateTemplate, Lane,
                    LaneGateRule, LanePitchRule, PitchDomain, RhythmDomain, Settings, Snapshot)


def starter_counter_mask(phrase_bars: int) -> tuple:
    """Initial AI counter window: bar 2 of each four-bar group (bar 2 of 2)."""
    return (False, True) if phrase_bars == 2 else (False, True, False, False)


def starter_snapshot(seed: int = 1, settings: Settings = Settings()) -> Snapshot:
    k = len(settings.scale)
    weights = DEFAULT_DEGREE_WEIGHTS if k == 7 else tuple(0.85 if i == 0 else 0.5 for i in range(k))
    anchor = 60 + settings.root
    pitch_mask = (True,) * k
    bank = generate_bank(settings.scale, weights, seed, settings.phrase_bars, anchor, 0.33, pitch_mask)
    lane_rules = {
        Lane.MELODY: LanePitchRule(*DEFAULT_RANGES[Lane.MELODY]),
        Lane.PAD: LanePitchRule(*DEFAULT_RANGES[Lane.PAD], pad_voices=1),
        Lane.BASS: LanePitchRule(*DEFAULT_RANGES[Lane.BASS], prefer_root_fifth=0.5),
        Lane.COUNTER: LanePitchRule(*DEFAULT_RANGES[Lane.COUNTER],
                                    transform_probs=(("7", 0.25), ("12", 0.25))),
    }
    pitch = PitchDomain(bank=bank, degree_weights=tuple(weights), octave_up_probability=0.33,
                        anchor=anchor, lane_rules=lane_rules, pitch_seed=seed)
    gates = {
        Lane.MELODY: LaneGateRule(GateTemplate.MELODY_M, duration_ticks=0, velocity=100,
                                  accent_velocity=112, activity=1.0),
        Lane.BASS: LaneGateRule(GateTemplate.BASS_M_Q8_OR_Q16_W, window_ticks=480, chance=1.0,
                                chance_q16=0.5, duration_ticks=312, velocity=100,
                                accent_velocity=115, activity=0.65),
        Lane.PAD: LaneGateRule(GateTemplate.PAD_Q4_OR_Q8_W, window_ticks=480, chance=1.0,
                               duration_ticks=864, velocity=80, accent_velocity=90, activity=0.35),
        Lane.COUNTER: LaneGateRule(GateTemplate.COUNTER_OFFGRID_W_NOT_M, window_ticks=480,
                                   chance=1.0, chance_q16=0.5, duration_ticks=144, velocity=90,
                                   accent_velocity=105,
                                   suggested_bar_mask=starter_counter_mask(settings.phrase_bars),
                                   activity=0.25),
    }
    rhythm = RhythmDomain(steps=16, pulses=7, rotation=0, division_ticks=240, lane_gates=gates,
                          rhythm_seed=seed)
    return Snapshot(settings=settings, pitch=pitch, rhythm=rhythm,
                    constraints=Constraints(pitch_mask=pitch_mask))
