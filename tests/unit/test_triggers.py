"""Simulated reference tests: parameter registry, knob conversions, momentary
triggers. Covers T14 (rapid button CC / sustained high) at the edge-detector level
and the stable-ID part of §2.1/§2.2 (T16/T22 IDs); T29 Revert trigger edge."""
import math

import pytest

from genesis_core import triggers as tr
from genesis_core.types import RequestKind


def test_stable_param_ids_in_remote_order():
    assert [p.param_id for p in tr.PARAMS] == [
        "rhythm.density", "rhythm.steps", "rhythm.rotation", "rhythm.division",
        "lane.bass.activity", "lane.pad.activity", "lane.counter.activity",
        "generation.variation",
    ]
    assert [p.remote for p in tr.PARAMS] == list(range(1, 9))
    assert dict(tr.ACTION_IDS) == {
        "action.ai_rhythm": RequestKind.RHYTHM,
        "action.new_melody": RequestKind.MELODY,
        "action.new_composition": RequestKind.COMPOSITION,
    }
    assert tr.REVERT_ID == "action.revert" and tr.REVERT_ID in tr.TRIGGER_IDS
    assert len(set(tr.ALL_PARAM_IDS)) == 12


def test_defaults_round_trip_to_documented_values():
    d = tr.PARAM_BY_ID
    assert tr.knob_to_steps(d["rhythm.steps"].default) == 16
    assert tr.knob_to_pulses(d["rhythm.density"].default, 16) == 7
    assert tr.knob_to_rotation(d["rhythm.rotation"].default, 16) == 0
    assert tr.knob_to_division(d["rhythm.division"].default) == "1/16"
    assert tr.knob_to_division_ticks(d["rhythm.division"].default) == 240
    assert d["lane.bass.activity"].default == 0.65
    assert d["generation.variation"].apply == tr.APPLY_REQUEST
    assert d["rhythm.steps"].apply == tr.APPLY_BAR and d["rhythm.division"].apply == tr.APPLY_BAR
    assert d["rhythm.density"].apply == tr.APPLY_STEP


@pytest.mark.parametrize("x,steps,expected", [
    (0.0, 16, 0), (1.0, 16, 16), (0.5, 16, 8), (1 / 32, 16, 1),  # 0.5 rounds half up
    (-3.0, 16, 0), (9.0, 16, 16), (float("nan"), 16, 0),
])
def test_density_round_half_up_and_clamp(x, steps, expected):
    assert tr.knob_to_pulses(x, steps) == expected


def test_steps_rotation_division_ranges():
    assert tr.knob_to_steps(0) == 4 and tr.knob_to_steps(1) == 32
    assert all(4 <= tr.knob_to_steps(i / 100) <= 32 for i in range(101))
    assert tr.knob_to_rotation(1.0, 16) == 15 and tr.knob_to_rotation(1.0, 5) == 4
    assert [tr.knob_to_division(i / 6) for i in range(7)] == ["1/32", "1/16T", "1/16", "1/8T", "1/8", "1/4", "1/2"]
    # inverse helpers are consistent
    for s in range(4, 33):
        assert tr.knob_to_steps(tr.steps_to_knob(s)) == s
    for ticks in (120, 160, 240, 320, 480, 960, 1920):
        assert tr.knob_to_division_ticks(tr.division_ticks_to_knob(ticks)) == ticks


def test_T14_momentary_rising_edge_and_rearm():
    t = tr.MomentaryTrigger()
    seq = [0.0, 0.5, 1.0, 1.0, 0.7, 0.51, 0.49, 0.6, 1.0, 0.0, 1.0]
    fired = [t.feed(v) for v in seq]
    assert fired == [False, True, False, False, False, False, False, True, False, False, True]


def test_T14_sustained_high_never_retriggers_and_nan_ignored():
    t = tr.MomentaryTrigger()
    assert t.feed(1.0)
    assert not any(t.feed(1.0) for _ in range(1000))
    assert not t.feed(math.nan)        # NaN neither fires nor re-arms
    assert not t.feed(1.0)
    t.feed(0.0)
    assert not t.feed(math.nan)
    assert t.feed(0.5)


def test_T14_trigger_bank_independent_per_action():
    b = tr.TriggerBank()
    assert b.feed("action.ai_rhythm", 1.0) is RequestKind.RHYTHM
    assert b.feed("action.ai_rhythm", 1.0) is None
    assert b.feed("action.new_composition", 1.0) is RequestKind.COMPOSITION
    assert b.feed("rhythm.density", 1.0) is None
    assert not b.is_action("rhythm.density")


def test_T29_revert_trigger_same_edge_rules():
    b = tr.TriggerBank()
    assert b.is_action("action.revert")
    assert b.feed("action.revert", 0.9) == tr.REVERT
    assert b.feed("action.revert", 1.0) is None          # held high: no retrigger
    b.feed("action.revert", 0.2)
    assert b.feed("action.revert", 0.5) == tr.REVERT
