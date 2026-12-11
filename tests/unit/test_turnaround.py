"""Automatic pad turnaround before every 2-bar boundary (render.py, gates.py, pitch.py)."""
from dataclasses import replace

import pytest

from genesis_core.genres import STRONG_TURNAROUND, default_field_specs, get_profile
from genesis_core.render import render, turnaround_ticks
from genesis_core.starter import starter_snapshot
from genesis_core.types import BAR_TICKS, EffectiveControls, Lane, RequestKind, Settings


def pad_snapshot(voices=3, strong=0.0, bars=4, seed=1):
    s = starter_snapshot(seed, Settings(phrase_bars=bars))
    rules = dict(s.pitch.lane_rules)
    rules[Lane.PAD] = replace(rules[Lane.PAD], pad_voices=voices, prefer_root_fifth=strong)
    s = replace(s, pitch=replace(s.pitch, lane_rules=rules),
                constraints=replace(s.constraints, pad_voice_limit=3))
    return s


def pad_chords(snap, controls=None):
    by = {}
    for e in render(snap, controls):
        if e.lane is Lane.PAD:
            by.setdefault(e.tick, set()).add(e.pitch)
    return by


@pytest.mark.parametrize("bars", [2, 4, 8, 16])
def test_turnaround_on_beat_four_of_every_second_bar(bars):
    snap = pad_snapshot(bars=bars)
    expected = tuple(b * BAR_TICKS + 2880 for b in range(1, bars, 2))
    assert turnaround_ticks(snap) == expected
    chords = pad_chords(snap)
    assert all(t in chords for t in expected)


@pytest.mark.parametrize("strong,moved", [(0.0, {1}), (1.0, {2})])
def test_gentle_moves_one_note_strong_moves_two(strong, moved):
    snap = pad_snapshot(voices=3, strong=strong)
    chords = pad_chords(snap)
    ticks = sorted(chords)
    for t in turnaround_ticks(snap):
        i = ticks.index(t)
        before, at = chords[ticks[i - 1]], chords[t]
        assert len(at - before) in moved, (t, sorted(before), sorted(at))


def test_turnaround_chord_differs_and_stays_in_key():
    snap = pad_snapshot(voices=1)
    st = snap.settings
    keys = {(st.root + d) % 12 for d in st.scale}
    chords = pad_chords(snap)
    ticks = sorted(chords)
    for t in turnaround_ticks(snap):
        i = ticks.index(t)
        assert chords[t] != chords[ticks[i - 1]]
        assert all(p % 12 in keys for p in chords[t])


def test_pad_activity_zero_silences_the_turnaround():
    snap = pad_snapshot()
    off = replace(EffectiveControls(), pad_activity=0.0)
    assert turnaround_ticks(snap, off) == ()
    assert not pad_chords(snap, off)


def test_rested_bar_has_no_turnaround():
    snap = pad_snapshot()
    rests = dict(snap.constraints.rest_masks)
    rests[Lane.PAD] = (True, False, True, True)       # bar 2 rested
    snap = replace(snap, constraints=replace(snap.constraints, rest_masks=rests))
    assert BAR_TICKS + 2880 not in turnaround_ticks(snap)
    assert 3 * BAR_TICKS + 2880 in turnaround_ticks(snap)


def test_genre_sets_turnaround_strength():
    strong = default_field_specs(get_profile("Trance"), RequestKind.COMPOSITION, 7, 4)
    gentle = default_field_specs(get_profile("Ambient"), RequestKind.COMPOSITION, 7, 4)
    assert strong["pitch.lane.pad.preferRootFifth"] == 1.0
    assert gentle["pitch.lane.pad.preferRootFifth"] == 0.0
    assert "Trance" in STRONG_TURNAROUND and "Ambient" not in STRONG_TURNAROUND
