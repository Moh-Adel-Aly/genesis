"""Canonical renderer and starter snapshot (spec §4.2-§4.5, §2.1) -- simulated; T02, T03, T11."""
import hashlib
from dataclasses import replace

import pytest

from genesis_core.render import effective_rhythm, lane_onsets, master_pattern, master_ticks, render
from genesis_core.starter import starter_snapshot
from genesis_core.types import (MAX_DURATION, MIN_DURATION, Constraints, EffectiveControls,
                                GateTemplate as G, Lane, LaneGateRule, Settings, NoteEvent)


def ev_hash(events):
    return hashlib.sha256(repr([(e.tick, e.duration, e.pitch, e.velocity, e.lane.value, e.channel,
                                 e.voice_index) for e in events]).encode()).hexdigest()


def snap_all_full(seed=3, **rhythm_kw):
    """Starter snapshot with every lane at activity/chance 1 and all bars open."""
    s = starter_snapshot(seed)
    gates = {lane: replace(rule, activity=1.0, chance=1.0, chance_q16=1.0, suggested_bar_mask=())
             for lane, rule in s.rhythm.lane_gates.items()}
    return replace(s, rhythm=replace(s.rhythm, lane_gates=gates, **rhythm_kw))


def check_invariants(s, events):
    B = s.settings.phrase_bars * 3840
    assert events == sorted(events, key=NoteEvent.sort_key)
    for e in events:
        assert 0 <= e.tick < B and MIN_DURATION <= e.duration <= min(MAX_DURATION, B - e.tick)
        assert 0 <= e.pitch <= 127 and 1 <= e.velocity <= 127 and 1 <= e.channel <= 16
        lo, hi = s.constraints.ranges[e.lane]
        assert lo <= e.pitch <= hi


def test_starter_defaults():
    s = starter_snapshot()
    assert len(s.pitch.bank) == 1536
    r = s.rhythm
    assert (r.steps, r.pulses, r.rotation, r.division_ticks) == (16, 7, 0, 240)
    assert r.lane_gates[Lane.MELODY].template is G.MELODY_M and r.lane_gates[Lane.MELODY].activity == 1.0
    assert [r.lane_gates[l].activity for l in (Lane.BASS, Lane.PAD, Lane.COUNTER)] == [0.65, 0.35, 0.25]
    assert r.lane_gates[Lane.COUNTER].suggested_bar_mask == (False, True, False, False)
    two = starter_snapshot(1, Settings(phrase_bars=2))
    assert two.rhythm.lane_gates[Lane.COUNTER].suggested_bar_mask == (False, True)
    assert len(two.pitch.bank) == 768
    assert all(rule.template in {G.MELODY_M, G.BASS_M_Q8_OR_Q16_W, G.PAD_Q4_OR_Q8_W, G.COUNTER_OFFGRID_W_NOT_M}
               for rule in r.lane_gates.values())


def test_T02_determinism_100_renders():
    s = starter_snapshot(42)
    h0 = ev_hash(render(s))
    assert all(ev_hash(render(starter_snapshot(42))) == h0 for _ in range(100))
    assert any(ev_hash(render(starter_snapshot(k))) != h0 for k in (43, 44, 45))


def test_starter_render_invariants_and_counter_window():
    for seed in range(1, 30):
        s = starter_snapshot(seed)
        ev = render(s)
        check_invariants(s, ev)
        assert all(e.tick // 3840 == 1 for e in ev if e.lane is Lane.COUNTER)
        assert any(e.lane is Lane.MELODY for e in ev)


def test_melody_follows_master_and_secondaries_derive():
    s = snap_all_full()
    on = lane_onsets(s)
    m = master_ticks(s)
    assert on[Lane.MELODY] == m
    assert set(on[Lane.COUNTER]).isdisjoint(m)  # !M template
    ev = render(s)
    check_invariants(s, ev)


def test_T03_density_changes_positions_not_bank():
    s = starter_snapshot(5)
    bank = s.pitch.bank
    a = render(s, EffectiveControls(density=7 / 16))
    b = render(s, EffectiveControls(density=11 / 16))
    assert [e.tick for e in a if e.lane is Lane.MELODY] != [e.tick for e in b if e.lane is Lane.MELODY]
    assert s.pitch.bank == bank
    assert render(s, EffectiveControls(density=7 / 16)) == render(s)


def test_effective_overlay():
    s = starter_snapshot(1)
    r = effective_rhythm(s, EffectiveControls(steps=8, density=0.5, rotation=30, division="1/8",
                                             bass_activity=0.0, pad_activity=1.0))
    assert (r.steps, r.pulses, r.rotation, r.division_ticks) == (8, 4, 7, 480)
    assert r.lane_gates[Lane.BASS].activity == 0.0 and r.lane_gates[Lane.PAD].activity == 1.0
    assert r.lane_gates[Lane.COUNTER].activity == 0.25
    assert effective_rhythm(s, EffectiveControls(steps=4)).pulses == 4  # snapshot 7 clamped
    ev = render(s, EffectiveControls(division="1/8"))
    assert all(e.duration <= 336 for e in ev if e.lane is Lane.MELODY)  # 0.7 * 480
    assert any(e.duration == 336 for e in ev if e.lane is Lane.MELODY)


def test_T11_density_zero_wins_over_force_on():
    s = snap_all_full()
    s = replace(s, rhythm=replace(s.rhythm, force_steps=(1, 1, 1, 1)))
    assert render(s, EffectiveControls(density=0.0)) == []
    assert master_pattern(s, EffectiveControls(density=0.0)) == (False,) * 16
    assert master_pattern(s)[1] is True


def test_T11_activity_zero_only_that_lane():
    s = snap_all_full()
    full = render(s)
    ev = render(s, EffectiveControls(bass_activity=0.0))
    assert not any(e.lane is Lane.BASS for e in ev)
    # Other lanes keep their onsets (pad pitches may differ: the bass/pad guard sees no bass).
    assert [(e.tick, e.lane) for e in full if e.lane is not Lane.BASS] == [(e.tick, e.lane) for e in ev]
    assert [e for e in full if e.lane is Lane.MELODY] == [e for e in ev if e.lane is Lane.MELODY]


def test_T11_user_bar_mask_suppresses_and_clips():
    s = snap_all_full()
    gates = dict(s.rhythm.lane_gates)
    gates[Lane.PAD] = replace(gates[Lane.PAD], template=G.PAD_Q4_W, window_ticks=960, duration_ticks=3840)
    s = replace(s, rhythm=replace(s.rhythm, lane_gates=gates),
                constraints=replace(s.constraints, rest_masks={Lane.PAD: (True, False, True, True)}))
    ev = render(s)
    pads = [e for e in ev if e.lane is Lane.PAD]
    assert pads and all(e.tick // 3840 != 1 for e in pads)
    for e in pads:
        if e.tick < 3840:
            assert e.tick + e.duration <= 3840
    assert any(e.lane is Lane.MELODY and e.tick // 3840 == 1 for e in ev)  # time keeps running


def test_mono_clip_to_next_onset_and_phrase_end():
    s = snap_all_full()
    gates = dict(s.rhythm.lane_gates)
    gates[Lane.MELODY] = replace(gates[Lane.MELODY], duration_ticks=3840)
    s = replace(s, rhythm=replace(s.rhythm, lane_gates=gates))
    mel = [e for e in render(s) if e.lane is Lane.MELODY]
    for a, b in zip(mel, mel[1:]):
        assert a.tick + a.duration == b.tick
    assert mel[-1].tick + mel[-1].duration == 15360


def test_range_filter_and_channels():
    s = replace(snap_all_full(), constraints=Constraints(channels={Lane.MELODY: 9, Lane.PAD: 10,
                                                                   Lane.BASS: 11, Lane.COUNTER: 12}))
    full = render(s)
    part = render(s, start=3840, end=7680)
    assert part == [e for e in full if 3840 <= e.tick < 7680]
    assert {e.channel for e in full if e.lane is Lane.MELODY} == {9}
    assert {e.channel for e in full} <= {9, 10, 11, 12}


def test_all_masked_pitch_suppresses_but_render_ok():
    s = snap_all_full()
    s = replace(s, constraints=replace(s.constraints, pitch_mask=(False,) * 7))
    assert render(s) == []


def test_pad_voices_and_limit():
    s = snap_all_full()
    rules = dict(s.pitch.lane_rules)
    rules[Lane.PAD] = replace(rules[Lane.PAD], pad_voices=3)
    s3 = replace(s, pitch=replace(s.pitch, lane_rules=rules), constraints=replace(s.constraints, pad_voice_limit=3))
    pads = [e for e in render(s3) if e.lane is Lane.PAD]
    by_tick = {}
    for e in pads:
        by_tick.setdefault(e.tick, []).append(e)
    assert by_tick and all(len(v) == 3 and len({e.pitch for e in v}) == 3 for v in by_tick.values())
    assert all([e.voice_index for e in v] == [0, 1, 2] for v in by_tick.values())
    s1 = replace(s3, constraints=replace(s3.constraints, pad_voice_limit=1))
    assert all(e.voice_index == 0 for e in render(s1) if e.lane is Lane.PAD)


def test_invalid_snapshot_rejected():
    s = starter_snapshot()
    with pytest.raises(ValueError):
        render(replace(s, pitch=replace(s.pitch, bank=s.pitch.bank[:-1])))
    with pytest.raises(ValueError):
        render(replace(s, constraints=Constraints(channels={Lane.MELODY: 17})))


def test_missing_lane_rule_is_silent():
    s = starter_snapshot()
    gates = {Lane.MELODY: LaneGateRule(G.MELODY_M, duration_ticks=0)}
    ev = render(replace(s, rhythm=replace(s.rhythm, lane_gates=gates)))
    assert ev and {e.lane for e in ev} == {Lane.MELODY}
