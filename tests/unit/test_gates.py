"""Derived gate grammar (spec §4.3) -- simulated; T03, T11 support."""
import pytest
from hypothesis import given, strategies as st

from genesis_core.euclid import euclid, master_onset_ticks
from genesis_core.gates import (GateContext, Q4, Q8, Q16, delayed_master_ticks, lane_triggers,
                                template_candidates)
from genesis_core.types import ALLOWED_TEMPLATES, GateTemplate as G, Lane, LaneGateRule

B = 15360


def ctx_16x7(div=240):
    return GateContext(master_onset_ticks(euclid(16, 7, 0), div, B), div, 16, B)


def ticks(template, ctx, **kw):
    return [t for t, _ in template_candidates(template, ctx, LaneGateRule(template, **kw))]


def test_window_circular_and_half_open():
    ctx = GateContext((720,), 240, 16, 3840)
    assert ctx.W(720, 1) and not ctx.W(720, 0)
    assert ctx.W(1160, 480) and not ctx.W(1200, 480)
    # t=0 has no pulse at/before it: circular previous pulse 720 - 3840.
    assert ctx.distance_to_previous_pulse(0) == 3120
    assert ctx.W(0, 960) is False and ctx.near(0, 3120)


def test_melody_is_master_exactly():
    ctx = ctx_16x7()
    assert ticks(G.MELODY_M, ctx) == list(ctx.master)


def test_bass_and_pad_templates():
    ctx = ctx_16x7()
    assert ticks(G.BASS_M_Q8, ctx) == [t for t in ctx.master if t % 480 == 0]
    assert ticks(G.PAD_M_Q4, ctx) == [t for t in ctx.master if t % 960 == 0]
    for tpl in (G.BASS_Q8_W, G.PAD_Q4_W, G.PAD_Q4_OR_Q8_W, G.BASS_M_Q8_OR_Q16_W, G.COUNTER_M_OR_Q8_W):
        got = ticks(tpl, ctx, window_ticks=300)
        assert all(t % 40 == 0 and ctx.W(t, 300) or t in ctx.master for t in got)
    got = ticks(G.BASS_M_Q8_OR_Q16_W, ctx, window_ticks=300)
    assert set(ticks(G.BASS_M_Q8, ctx)) <= set(got)
    assert all(Q16(t) for t in got)


def test_counter_offgrid_disjoint_chances():
    ctx = ctx_16x7()
    rule = LaneGateRule(G.COUNTER_OFFGRID_W_NOT_M, window_ticks=960, chance=0.3, chance_q16=0.7)
    cands = template_candidates(rule.template, ctx, rule)
    assert cands and all(t not in ctx.master_set for t, _ in cands)
    for t, c in cands:
        assert c == (0.3 if Q8(t) else 0.7)
    only16 = lane_triggers(Lane.COUNTER, LaneGateRule(rule.template, window_ticks=960, chance=0.0,
                                                      chance_q16=1.0), ctx, 1.0, 1)
    assert only16 and all(Q16(t) and not Q8(t) for t in only16)


def test_master_delayed_wraps_inside_phrase():
    ctx = GateContext((0, 3600), 240, 16, 3840)
    assert delayed_master_ticks(ctx, 0) == (0, 240)  # 3600+240 wraps to 0
    assert delayed_master_ticks(ctx, 20) == (40, 3640)  # snapped to lattice, min 40
    assert ticks(G.COUNTER_M_DELAYED, ctx) == [0, 240]


def test_no_master_pulse_suppresses_everything():
    ctx = GateContext((), 240, 16, B)
    for lane, tpls in ALLOWED_TEMPLATES.items():
        for tpl in tpls:
            assert lane_triggers(lane, LaneGateRule(tpl, window_ticks=960), ctx, 1.0, 3) == ()


def test_activity_zero_and_full():
    ctx = ctx_16x7()
    rule = LaneGateRule(G.BASS_M_Q8_OR_Q16_W, window_ticks=480)
    assert lane_triggers(Lane.BASS, rule, ctx, 0.0, 1) == ()
    assert list(lane_triggers(Lane.BASS, rule, ctx, 1.0, 1)) == ticks(rule.template, ctx, window_ticks=480)


@given(st.floats(0, 1), st.floats(0, 1), st.integers(0, 2**64 - 1))
def test_activity_thinning_monotonic_and_stable(a, b, seed):
    lo, hi = sorted((a, b))
    ctx = ctx_16x7()
    rule = LaneGateRule(G.PAD_Q4_OR_Q8_W, window_ticks=960)
    tl = lane_triggers(Lane.PAD, rule, ctx, lo, seed)
    th = lane_triggers(Lane.PAD, rule, ctx, hi, seed)
    assert set(tl) <= set(th)
    assert tl == lane_triggers(Lane.PAD, rule, ctx, lo, seed)


def test_user_bar_mask_and_suggested_mask_and_step_mask():
    ctx = ctx_16x7()
    rule = LaneGateRule(G.MELODY_M, suggested_bar_mask=(True, True, False, True))
    got = lane_triggers(Lane.MELODY, rule, ctx, 1.0, 1, user_bar_mask=(False, True, True, True))
    assert got and all(t // 3840 == 1 or t // 3840 == 3 for t in got)
    got = lane_triggers(Lane.MELODY, LaneGateRule(G.MELODY_M), ctx, 1.0, 1, step_mask=(False,) + (True,) * 15)
    assert all(t % 3840 != 0 for t in got)
    # Mask shorter than phrase repeats per group (bar 2 of each two bars).
    got = lane_triggers(Lane.MELODY, LaneGateRule(G.MELODY_M, suggested_bar_mask=(False, True)), ctx, 1.0, 1)
    assert {t // 3840 for t in got} == {1, 3}


def test_secondaries_derive_from_master_grid():
    ctx = ctx_16x7(div=480)
    for lane, tpls in ALLOWED_TEMPLATES.items():
        for tpl in tpls:
            for t in lane_triggers(lane, LaneGateRule(tpl, window_ticks=960), ctx, 1.0, 9):
                assert t % 40 == 0 and 0 <= t < B


def test_template_from_string():
    ctx = ctx_16x7()
    assert template_candidates("M", ctx, LaneGateRule(G.MELODY_M)) == template_candidates(G.MELODY_M, ctx, LaneGateRule(G.MELODY_M))
    with pytest.raises(ValueError):
        template_candidates("M|rm -rf", ctx, LaneGateRule(G.MELODY_M))


def test_quantizers():
    assert Q4(0) and Q4(960) and not Q4(480)
    assert Q8(480) and not Q8(240) and Q16(240) and not Q16(120)
