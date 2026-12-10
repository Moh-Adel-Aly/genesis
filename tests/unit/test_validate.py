"""Hard validation (spec §5.2), simulated. Covers T04, T05, T11, T12, T13, T19, T27, T28 validator parts."""
import json
import math
import random
from dataclasses import replace
from pathlib import Path

import pytest

from genesis_core.hashing import pitch_sha256, rhythm_sha256
from genesis_core.serialize import request_from_dict, snapshot_from_dict
from genesis_core.types import (
    DIVISION_TICKS, EffectiveControls, GateTemplate, Lane, NoteEvent, RequestKind, Settings,
)
from genesis_core.validate import (
    Violation, master_onsets, validate_device_state, validate_request, validate_review,
    validate_snapshot, validate_snapshot_document,
)

FIX = Path(__file__).resolve().parents[2] / "contracts" / "fixtures"
MASTER_16_7 = [0, 720, 1200, 1680, 2400, 2880, 3360]  # E(16,7,0) at 1/16 within one bar


def fx(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def snap():
    return snapshot_from_dict(fx("snapshot.valid.starter.json"))


def codes(vs):
    return {v.code for v in vs}


def mel(tick, pitch=60, dur=100, vel=100, ch=1):
    return NoteEvent(tick, dur, pitch, vel, Lane.MELODY, ch, 0)


def check(s, events, **kw):
    return codes(validate_snapshot(s, events=events, **kw))


# --- structure ----------------------------------------------------------------------
def test_valid_fixture_passes_structurally():
    assert validate_snapshot(snap(), render_events=False) == []


def test_violation_is_frozen_dataclass():
    v = Violation("X", "m")
    assert (v.lane, v.tick) == (None, None)
    with pytest.raises(Exception):
        v.code = "Y"


@pytest.mark.parametrize("mutate, code", [
    (lambda s: replace(s, pitch=replace(s.pitch, bank=s.pitch.bank[:-1])), "BANK_LENGTH"),
    (lambda s: replace(s, pitch=replace(s.pitch, bank=(128,) + s.pitch.bank[1:])), "BANK_CELL_RANGE"),
    (lambda s: replace(s, pitch=replace(s.pitch, bank=(61,) + s.pitch.bank[1:])), "BANK_CELL_SCALE"),
    (lambda s: replace(s, pitch=replace(s.pitch, degree_weights=(math.nan,) * 7)), "RANGE"),
    (lambda s: replace(s, pitch=replace(s.pitch, degree_weights=(0.0,) * 7)), "ZERO_PROBABILITY"),
    (lambda s: replace(s, pitch=replace(s.pitch, octave_up_probability=math.inf)), "RANGE"),
    (lambda s: replace(s, pitch=replace(s.pitch, transition_factors=((2.5,) * 7,) * 7)), "RANGE"),
    (lambda s: replace(s, pitch=replace(s.pitch, pitch_seed=2**64)), "RANGE"),
    (lambda s: replace(s, rhythm=replace(s.rhythm, pulses=17)), "RANGE"),
    (lambda s: replace(s, rhythm=replace(s.rhythm, rotation=16)), "RANGE"),
    (lambda s: replace(s, rhythm=replace(s.rhythm, division_ticks=200)), "ENUM"),
    (lambda s: replace(s, rhythm=replace(s.rhythm, force_steps=(2,) * 16)), "ENUM"),
    (lambda s: replace(s, rhythm=replace(s.rhythm, force_steps=(1,) * 3)), "LENGTH"),
    (lambda s: replace(s, settings=replace(s.settings, scale=(2, 0))), "SCALE"),
    (lambda s: replace(s, settings=replace(s.settings, genre="Polka")), "ENUM"),
    (lambda s: replace(s, settings=replace(s.settings, genre="Custom", custom_genre="")), "CUSTOM_GENRE_EMPTY"),
    (lambda s: replace(s, settings=replace(s.settings, phrase_bars=3)), "ENUM"),
    (lambda s: replace(s, schema_version=2), "SCHEMA_VERSION"),
    (lambda s: replace(s, algorithm_version="genesis-core/0"), "ALGORITHM_VERSION"),
    (lambda s: replace(s, generation_id="nope"), "FORMAT"),
    (lambda s: replace(s, constraints=replace(s.constraints, pitch_mask=(True,) * 6)), "MASK_LENGTH"),
    (lambda s: replace(s, constraints=replace(s.constraints, rest_masks={Lane.PAD: (True,) * 3})), "MASK_LENGTH"),
    (lambda s: replace(s, constraints=replace(s.constraints, step_mask=(True,) * 5)), "MASK_LENGTH"),
    (lambda s: replace(s, constraints=replace(s.constraints, pad_voice_limit=4)), "RANGE"),
    (lambda s: replace(s, constraints=replace(s.constraints, ranges={**s.constraints.ranges, Lane.BASS: (60, 40)})), "RANGE"),
    (lambda s: replace(s, constraints=replace(s.constraints, latency_offsets_ms={**s.constraints.latency_offsets_ms, Lane.PAD: -101})), "LATENCY_RANGE"),
])
def test_structural_violations(mutate, code):
    assert code in codes(validate_snapshot(mutate(snap()), render_events=False))


def test_routing_unique_and_in_range():  # T13
    s = snap()
    dup = replace(s, constraints=replace(s.constraints, channels={**s.constraints.channels, Lane.PAD: 1}))
    assert "ROUTING" in codes(validate_snapshot(dup, render_events=False))
    bad = replace(s, constraints=replace(s.constraints, channels={**s.constraints.channels, Lane.PAD: 0}))
    assert "ROUTING" in codes(validate_snapshot(bad, render_events=False))
    missing = replace(s, constraints=replace(s.constraints, channels={Lane.MELODY: 1}))
    assert "ROUTING" in codes(validate_snapshot(missing, render_events=False))


def test_template_must_belong_to_lane():
    s = snap()
    gates = {**s.rhythm.lane_gates, Lane.PAD: replace(s.rhythm.lane_gates[Lane.PAD], template=GateTemplate.BASS_M_Q8)}
    assert "TEMPLATE" in codes(validate_snapshot(replace(s, rhythm=replace(s.rhythm, lane_gates=gates)),
                                                 render_events=False))
    gates2 = {k: v for k, v in s.rhythm.lane_gates.items() if k is not Lane.COUNTER}
    assert "MISSING_LANE" in codes(validate_snapshot(replace(s, rhythm=replace(s.rhythm, lane_gates=gates2)),
                                                     render_events=False))


def test_chromatic_tension_permits_off_scale_bank():
    s = snap()
    s2 = replace(s, pitch=replace(s.pitch, bank=(61,) + s.pitch.bank[1:]),
                 constraints=replace(s.constraints, chromatic_tension=True))
    assert validate_snapshot(s2, render_events=False) == []


def test_pad_voices_over_limit():
    s = snap()
    rules = {**s.pitch.lane_rules, Lane.PAD: replace(s.pitch.lane_rules[Lane.PAD], pad_voices=3)}
    assert "VOICE_LIMIT" in codes(validate_snapshot(replace(s, pitch=replace(s.pitch, lane_rules=rules)),
                                                    render_events=False))


def test_short_masks_tile_like_engine():
    s = snap()
    s8 = replace(s, settings=replace(s.settings, phrase_bars=8), pitch=replace(s.pitch, bank=s.pitch.bank * 2),
                 constraints=replace(s.constraints, rest_masks={Lane.COUNTER: (False, True, False, False)}))
    assert validate_snapshot(s8, render_events=False) == []


# --- master and events ----------------------------------------------------------------
def test_master_onsets_formula():  # T01-compatible
    s = snap()
    assert master_onsets(s)[:7] == MASTER_16_7
    assert len(master_onsets(s)) == 28
    assert master_onsets(s, EffectiveControls(density=0.0)) == []
    forced = replace(s, rhythm=replace(s.rhythm, force_steps=(-1, 1) + (0,) * 14))
    assert master_onsets(forced)[:3] == [240, 720, 1200]
    masked = replace(s, constraints=replace(s.constraints, step_mask=(False,) + (True,) * 15))
    assert master_onsets(masked)[0] == 720


def test_good_events_pass():
    assert check(snap(), [mel(0), mel(720, 63)]) == set()


@pytest.mark.parametrize("events, code", [
    ([mel(0, ch=2)], "EVENT_CHANNEL"),
    ([mel(0, pitch=48)], "EVENT_REGISTER"),
    ([mel(0, pitch=61)], "EVENT_SCALE"),               # C# not in C minor (T12)
    ([mel(0, vel=0)], "EVENT_VELOCITY"),
    ([mel(0, dur=5)], "EVENT_DURATION"),
    ([mel(15360 - 240, dur=480)], "EVENT_DURATION"),   # crosses phrase end
    ([mel(15360)], "EVENT_TICK"),
    ([mel(0), mel(0)], "DUPLICATE_PITCH"),
    ([mel(0, dur=1000), mel(720, 63)], "VOICE_LIMIT"),  # monophonic lane overlap
    ([mel(720), mel(0)], "EVENT_ORDER"),
    ([mel(40)], "PROVENANCE"),                          # not a master onset
    ([mel(0), NoteEvent(250, 100, 48, 100, Lane.BASS, 3)], "PROVENANCE"),  # off lattice
    ([mel(0), NoteEvent(0, 100, 48, 100, Lane.BASS, 3, voice_index=1)], "EVENT_VOICE_INDEX"),
    ([NoteEvent(0, 100, 48, 100, Lane.BASS, 3)], "MELODY_SILENT"),
    ([], "MELODY_SILENT"),
])
def test_event_violations(events, code):
    assert code in check(snap(), events)


def test_event_budget():
    evs = [NoteEvent(t, 10, 60, 100, Lane.MELODY, 1) for t in range(0, 15360, 3)][:4097]
    assert "EVENT_BUDGET" in check(snap(), evs)


def test_pad_polyphony_respects_limit():
    s = snap()
    pad = [NoteEvent(0, 500, 51, 90, Lane.PAD, 2, 0), NoteEvent(0, 500, 55, 90, Lane.PAD, 2, 1)]
    assert "VOICE_LIMIT" in check(s, [mel(0)] + pad) or "EVENT_VOICE_INDEX" in check(s, [mel(0)] + pad)
    s2 = replace(s, constraints=replace(s.constraints, pad_voice_limit=2))
    assert check(s2, [mel(0)] + pad) == set()


def test_rest_window_and_boundary_crossing():  # T11
    s = snap()
    s2 = replace(s, constraints=replace(s.constraints, rest_masks={Lane.MELODY: (True, False, True, True)}))
    assert "EVENT_REST_WINDOW" in check(s2, [mel(3840)])        # inside forbidden bar 2
    assert "EVENT_REST_WINDOW" in check(s2, [mel(3360, dur=600)])  # crosses into it
    assert check(s2, [mel(3360, dur=480)]) == set()             # ends exactly at the boundary


def test_pitch_mask_on_events():  # T28
    s = snap()
    s2 = replace(s, constraints=replace(s.constraints, pitch_mask=(True, False) + (True,) * 5))
    assert "EVENT_PITCH_MASK" in check(s2, [mel(0, 62)])
    all_off = replace(s, constraints=replace(s.constraints, pitch_mask=(False,) * 7))
    assert "PITCH_MASK_EMPTY" in check(all_off, [mel(0)])
    assert check(all_off, []) == set()  # silent output is valid


def test_density_zero_requires_silence():  # T11
    s = snap()
    c = EffectiveControls(density=0.0)
    assert check(s, [], controls=c) == set()
    assert "PROVENANCE" in check(s, [mel(0)], controls=c)
    silent = replace(s, rhythm=replace(s.rhythm, pulses=0))
    assert check(silent, []) == set()


def test_melody_not_required_when_constraints_forbid():
    s = snap()
    s2 = replace(s, constraints=replace(s.constraints, rest_masks={Lane.MELODY: (False,) * 4}))
    assert check(s2, []) == set()


# --- request-relative checks --------------------------------------------------------------
def make_request(kind="rhythm"):
    d = fx("request.valid.rhythm_with_snapshot.json")
    d["kind"] = kind
    return request_from_dict(d)


def candidate(req, s=None):
    s = s or req.active_snapshot
    return replace(s, request_id=req.request_id, parent_revision=req.active_revision,
                   generation_id="11111111-2222-4333-8444-555555555555",
                   constraints=replace(s.constraints, rest_masks=dict(req.rest_masks)))


def test_unchanged_candidate_passes_for_every_kind():
    for kind in ("rhythm", "melody", "composition"):
        req = make_request(kind)
        assert validate_snapshot(candidate(req), request=req, render_events=False) == []


def test_ai_rhythm_may_not_touch_pitch():  # T04
    req = make_request("rhythm")
    c = candidate(req)
    ok = replace(c, rhythm=replace(c.rhythm, pulses=9, rhythm_seed=5))
    assert validate_snapshot(ok, request=req, render_events=False) == []
    bad = replace(c, pitch=replace(c.pitch, bank=(62,) + c.pitch.bank[1:]))
    assert "FROZEN_PITCH_CHANGED" in codes(validate_snapshot(bad, request=req, render_events=False))


def test_new_melody_may_not_touch_rhythm():  # T05
    req = make_request("melody")
    c = candidate(req)
    ok = replace(c, pitch=replace(c.pitch, bank=(62,) + c.pitch.bank[1:], pitch_seed=8))
    assert validate_snapshot(ok, request=req, render_events=False) == []
    bad = replace(c, rhythm=replace(c.rhythm, rotation=3))
    assert "FROZEN_RHYTHM_CHANGED" in codes(validate_snapshot(bad, request=req, render_events=False))


def test_composition_may_change_both_but_not_constraints():  # T06
    req = make_request("composition")
    c = candidate(req)
    both = replace(c, rhythm=replace(c.rhythm, rotation=3), pitch=replace(c.pitch, pitch_seed=8))
    assert validate_snapshot(both, request=req, render_events=False) == []
    rerouted = replace(c, constraints=replace(c.constraints, channels={**c.constraints.channels,
                                                                         Lane.PAD: 9}))
    assert "ROUTING_MUTATION" in codes(validate_snapshot(rerouted, request=req, render_events=False))
    unmasked = replace(c, constraints=replace(c.constraints, pitch_mask=(False,) + (True,) * 6))
    assert "CONSTRAINT_MUTATION" in codes(validate_snapshot(unmasked, request=req, render_events=False))
    forced = replace(c, rhythm=replace(c.rhythm, force_steps=(1,) + (0,) * 15))
    assert "FORCE_STEPS_MUTATION" in codes(validate_snapshot(forced, request=req, render_events=False))


def test_structural_settings_immutable_for_single_domain():
    req = make_request("rhythm")
    c = candidate(req)
    moved = replace(c, settings=replace(c.settings, root=2))
    got = codes(validate_snapshot(moved, request=req, render_events=False))
    assert {"STRUCTURAL_CHANGE", "SETTINGS_MISMATCH"} <= got


def test_identity_and_revision_must_match_request():
    req = make_request("composition")
    c = replace(candidate(req), request_id="", parent_revision=0)
    assert {"REQUEST_MISMATCH", "REVISION_MISMATCH"} <= codes(validate_snapshot(c, request=req, render_events=False))


def test_locks():
    req = replace(make_request("composition"), locks=("rhythm.steps", "pitch.lane.counter.transformProbs"))
    c = replace(candidate(req), constraints=replace(candidate(req).constraints, locks=req.locks))
    assert validate_snapshot(replace(c, rhythm=replace(c.rhythm, pulses=5)), request=req, render_events=False) == []
    bad = replace(c, rhythm=replace(c.rhythm, steps=12, rotation=0))
    assert "LOCK_VIOLATED" in codes(validate_snapshot(bad, request=req, render_events=False))
    rules = {**c.pitch.lane_rules, Lane.COUNTER: replace(c.pitch.lane_rules[Lane.COUNTER], transform_probs=())}
    bad2 = replace(c, pitch=replace(c.pitch, lane_rules=rules))
    assert "LOCK_VIOLATED" in codes(validate_snapshot(bad2, request=req, render_events=False))


def test_explicit_frozen_hashes_without_request():
    s = snap()
    assert validate_snapshot(s, frozen_pitch_hash=pitch_sha256(s), frozen_rhythm_hash=rhythm_sha256(s),
                             render_events=False) == []
    got = validate_snapshot(s, frozen_pitch_hash="sha256:" + "0" * 64, render_events=False)
    assert codes(got) == {"FROZEN_PITCH_CHANGED"}


def test_request_dict_accepted():
    d = fx("request.valid.rhythm_with_snapshot.json")
    req = request_from_dict(d)
    assert validate_snapshot(candidate(req), request=d, render_events=False) == []


def test_latency_change_is_not_a_mutation():  # F14: output-stage only
    req = make_request("rhythm")
    c = candidate(req)
    c = replace(c, constraints=replace(c.constraints, latency_offsets_ms={l: -20 for l in Lane}))
    assert validate_snapshot(c, request=req, render_events=False) == []


# --- request / provider validation -------------------------------------------------------
def test_validate_request_fixtures():
    assert validate_request(fx("request.valid.composition_ref.json")) == []
    assert validate_request(fx("request.valid.rhythm_with_snapshot.json")) == []
    assert codes(validate_request({"kind": "rhythm"})) == {"SCHEMA"}
    assert codes(validate_request([])) == {"SCHEMA"}


def test_validate_request_oversize():
    d = fx("request.valid.composition_ref.json")
    d["settings"]["customGenre"] = "x" * 1000
    d["locks"] = ["a" + "b" * 127] * 1
    big = dict(d, heldNotes=[{"lane": "pad", "channel": 2, "pitch": 60, "offTick": 10**15}] * 64)
    assert validate_request(big) == []
    huge = dict(d, activeSnapshot={"pitch": {"bank": [0] * 140000}})
    assert codes(validate_request(huge)) == {"PAYLOAD_TOO_LARGE"}


def test_validate_review_semantics():
    d = fx("review.valid.basic.json")
    assert validate_review(d, candidate_ids=["c03", "c07", "c11"], kind="rhythm") == []
    assert "UNKNOWN_CANDIDATE" in codes(validate_review(d, candidate_ids=["c03"]))
    assert "FIELD_NOT_MUTABLE" in codes(validate_review(d, kind="melody"))


def test_device_state_validation():
    assert validate_device_state(fx("device_state.valid.with_previous.json")) == []
    assert codes(validate_device_state(fx("device_state.semantic.bad_checksum.json"))) == {"CHECKSUM"}


# --- render parity (needs the engine) -----------------------------------------------------
def test_render_parity_and_engine_output_valid():
    starter = pytest.importorskip("genesis_core.starter")
    render = pytest.importorskip("genesis_core.render")
    s = starter.starter_snapshot(1)
    events = render.render(s)
    assert validate_snapshot(s, require_render=True) == []
    assert validate_snapshot(s, event_schedule=events) == []
    shifted = [replace(events[0], velocity=max(1, events[0].velocity - 1))] + list(events[1:])
    assert "RENDER_PARITY" in codes(validate_snapshot(s, event_schedule=shifted))


def test_document_validation_with_cache():
    starter = pytest.importorskip("genesis_core.starter")
    render = pytest.importorskip("genesis_core.render")
    from genesis_core.serialize import snapshot_document
    s = starter.starter_snapshot(4)
    assert validate_snapshot_document(snapshot_document(s, event_schedule=render.render(s))) == []


def test_randomized_engine_output_passes_validator():  # T19-style fuzz (simulated, bounded)
    starter = pytest.importorskip("genesis_core.starter")
    pytest.importorskip("genesis_core.render")
    rng = random.Random(1234)
    for seed in range(1, 60):
        bars = rng.choice([2, 4, 8, 16])
        s = starter.starter_snapshot(seed, Settings(root=rng.randrange(12), phrase_bars=bars))
        limit = rng.choice([1, 2, 3])
        rules = {**s.pitch.lane_rules, Lane.PAD: replace(s.pitch.lane_rules[Lane.PAD], pad_voices=limit)}
        cons = replace(s.constraints, pad_voice_limit=limit,
                       rest_masks={Lane.MELODY: tuple(rng.random() < 0.7 for _ in range(bars)),
                                   Lane.BASS: tuple(rng.random() < 0.5 for _ in range(bars))},
                       pitch_mask=tuple(rng.random() < 0.8 for _ in range(7)),
                       chromatic_tension=rng.random() < 0.2)
        s = replace(s, constraints=cons, pitch=replace(s.pitch, lane_rules=rules),
                    rhythm=replace(s.rhythm, pulses=rng.randrange(17), rotation=rng.randrange(16),
                                   division_ticks=rng.choice(list(DIVISION_TICKS.values())),
                                   force_steps=tuple(rng.choice([-1, 0, 0, 1]) for _ in range(16))))
        ctl = EffectiveControls(density=rng.random(), steps=rng.randrange(4, 33)) if rng.random() < 0.3 else None
        assert validate_snapshot(s, controls=ctl) == [], seed
