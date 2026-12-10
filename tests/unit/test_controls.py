"""Simulated reference tests: overrides, pending/active settings, staleness.
Covers T09 (manual change while request in flight), T18 (structural edits need
joint request), T28 (masks/forced steps are user constraints, not overrides)."""
from genesis_core import controls as c
from genesis_core.types import (
    Constraints, EffectiveControls, Lane, LaneGateRule, GateTemplate, PitchDomain,
    RequestKind, RhythmDomain, Settings, Snapshot,
)


def snap(**rhythm):
    r = RhythmDomain(lane_gates={Lane.BASS: LaneGateRule(GateTemplate.BASS_M_Q8, activity=0.8)}, **rhythm)
    return Snapshot(Settings(), PitchDomain(bank=(60,) * 1536), r, Constraints(), generation_id="g0")


def test_knob_latches_immediately_applies_at_boundary():
    cs = c.ControlState()
    s = snap()
    cs.set_knob("rhythm.density", 0.0, apply_tick=240)
    assert cs.latched()["rhythm.density"] == 0.0
    assert cs.effective(s).density is None            # not audible yet
    assert cs.hints(s).density == 0.0                 # but a job would see it
    assert cs.next_apply_tick(0) == 240
    assert not cs.apply_due(239)
    assert cs.apply_due(240)
    assert cs.effective(s).density == 0.0


def test_newer_turn_replaces_pending_turn():
    cs = c.ControlState()
    cs.set_knob("lane.pad.activity", 0.2, 3840)
    cs.set_knob("lane.pad.activity", 0.9, 3840)
    cs.apply_due(3840)
    assert cs.overrides() == {"lane.pad.activity": 0.9}


def test_rotation_normalized_retained_when_steps_change():
    cs = c.ControlState()
    s = snap(steps=16, rotation=15)               # normalized 1.0
    cs.set_knob("rhythm.steps", 0.0, None)        # -> 4 steps
    eff = cs.effective(s)
    assert eff.steps == 4 and eff.rotation == 3
    cs.set_knob("rhythm.rotation", 0.5, None)
    assert cs.effective(s).rotation == 2          # round_half_up(0.5*3)=2


def test_release_on_commit_rhythm_and_composition_not_melody():
    s = snap()
    for kind, expect_released in ((RequestKind.MELODY, False), (RequestKind.RHYTHM, True),
                                  (RequestKind.COMPOSITION, True)):
        cs = c.ControlState()
        cs.set_knob("rhythm.density", 0.1, None)
        cs.set_knob("lane.bass.activity", 0.0, None)
        cs.set_knob("generation.variation", 0.9, None)
        released = cs.release_for_commit(kind)
        assert bool(released) is expect_released
        assert (cs.effective(s).density is None) is expect_released
        assert cs.variation == 0.9                 # never AI controlled


def test_pending_turn_survives_release():
    cs = c.ControlState()
    cs.set_knob("rhythm.density", 0.1, None)
    cs.set_knob("rhythm.density", 0.3, 7680)      # turned after the request, not applied yet
    cs.release_for_commit(RequestKind.RHYTHM)
    cs.apply_due(7680)
    assert cs.overrides()["rhythm.density"] == 0.3


def test_display_shows_active_state_only():
    cs = c.ControlState()
    s = snap(steps=16, pulses=7)
    d = cs.display(s)
    assert abs(d["rhythm.density"] - 7 / 16) < 1e-12 and d["lane.bass.activity"] == 0.8
    assert d["lane.pad.activity"] == 0.35        # registry default when no rule
    cs.set_knob("rhythm.density", 0.25, 999)
    assert abs(cs.display(s)["rhythm.density"] - 7 / 16) < 1e-12   # pending not displayed
    assert list(d) == list(c.KNOB_IDS)


def test_T18_structural_pending_requires_composition():
    st = c.SettingsState(Settings())
    k = Constraints()
    assert st.allowed(RequestKind.RHYTHM, k) == (True, "")
    st.edit(genre="Trance")
    assert not st.structural_mismatch()
    assert st.allowed(RequestKind.MELODY, k)[0]
    assert st.job_settings(RequestKind.RHYTHM).genre == "Trance"       # pending genre ok
    st.edit(root=2)
    assert st.active == Settings()                                      # active unchanged
    for kind in (RequestKind.RHYTHM, RequestKind.MELODY):
        ok, reason = st.allowed(kind, k)
        assert not ok and reason == c.REASON_STRUCTURAL
    assert st.allowed(RequestKind.COMPOSITION, k) == (True, "")
    assert st.job_settings(RequestKind.COMPOSITION).root == 2
    for f in ("scale", "phrase_bars"):
        st2 = c.SettingsState(Settings())
        st2.edit(**{f: (0, 2, 4, 5, 7, 9, 11) if f == "scale" else 8})
        assert not st2.allowed(RequestKind.RHYTHM, k)[0]


def test_all_pitch_degrees_disabled_blocks_generation():
    st = c.SettingsState(Settings())
    ok, reason = st.allowed(RequestKind.COMPOSITION, Constraints(pitch_mask=(False,) * 7))
    assert not ok and reason == c.REASON_NO_PITCH


def test_T09_review_affecting_knobs():
    for kind in RequestKind:
        assert c.knob_affects(kind, "rhythm.density")
        assert c.knob_affects(kind, "lane.counter.activity")
        assert not c.knob_affects(kind, "generation.variation")


def test_T09_restart_budget_one_per_bar_max_two():
    b = c.RestartBudget()
    assert b.request(10) == "scheduled"
    assert b.request(10) == "coalesced"     # same bar: one restart per bar
    b.dispatched()
    assert b.request(11) == "scheduled"
    b.dispatched()
    assert b.request(12) == "exhausted"     # max 2, then fresh press required


def test_build_effective_defaults_to_snapshot():
    assert c.build_effective({}, snap(), 0.5) == EffectiveControls()


def test_T29_revert_target_keeps_user_constraints_and_forced_steps():
    prev = snap(pulses=3)
    cur_constraints = Constraints(pitch_mask=(True, False) * 3 + (True,), locks=("x",))
    from dataclasses import replace
    cur = replace(snap(pulses=9, force_steps=(1, 0, -1)), constraints=cur_constraints, generation_id="g1")
    t = c.revert_target(prev, cur)
    assert t.generation_id == "g0" and t.rhythm.pulses == 3 and t.pitch == prev.pitch
    assert t.constraints == cur_constraints and t.rhythm.force_steps == (1, 0, -1)
