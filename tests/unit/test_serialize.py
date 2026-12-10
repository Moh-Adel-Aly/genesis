"""Wire round trips, payload limit, checksum (spec §5.2, §6.1, §6.2, §8). Covers T16, T19, T27 (simulated)."""
import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from genesis_core.canonical import canonical_json
from genesis_core.serialize import (
    MAX_PAYLOAD_BYTES, ChecksumMismatch, DeviceState, PayloadTooLarge, SerializationError,
    UnsupportedVersion, device_state_from_dict, device_state_to_dict, dumps, loads,
    note_event_from_dict, note_event_to_dict, parse_snapshot_document, request_from_dict,
    request_to_dict, seed_from_str, seed_to_str, snapshot_document, snapshot_from_dict,
    snapshot_to_dict, verify_checksum, with_checksum,
)
from genesis_core.types import (
    ALLOWED_TEMPLATES, Constraints, EffectiveControls, Lane, LaneGateRule, LanePitchRule,
    NoteEvent, PitchDomain, RhythmDomain, Settings, Snapshot,
)

FIX = Path(__file__).resolve().parents[2] / "contracts" / "fixtures"


def fixture(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def base_snapshot() -> Snapshot:
    return snapshot_from_dict(fixture("snapshot.valid.starter.json"))


# --- hypothesis strategy: representable (not necessarily musically valid) snapshots
unit = st.floats(0, 1, allow_nan=False)
u64 = st.integers(0, 2**64 - 1)
small = st.integers(0, 127)
lanes = st.sampled_from(list(Lane))


def lane_map(values):
    return st.fixed_dictionaries({lane: values for lane in Lane})


@st.composite
def snapshots(draw):
    bars = draw(st.sampled_from([2, 4]))
    k = draw(st.integers(1, 12))
    scale = tuple(sorted({0} | set(draw(st.lists(st.integers(1, 11), max_size=k - 1)))))
    k = len(scale)
    lpr = st.builds(LanePitchRule, low=small, high=small, offset_ticks=st.integers(0, 1000),
                    transform_probs=st.lists(st.tuples(st.sampled_from(["7", "12", "19", "third"]), unit),
                                             max_size=3).map(tuple),
                    pad_voices=st.integers(1, 3), prefer_root_fifth=unit,
                    harmonic_anchor=st.lists(st.integers(0, k - 1), max_size=4).map(tuple))
    gates = {lane: draw(st.builds(LaneGateRule, template=st.sampled_from(ALLOWED_TEMPLATES[lane]),
                                  window_ticks=st.integers(0, 960), delay_ticks=st.integers(0, 1920),
                                  chance=unit, chance_q16=unit,
                                  duration_ticks=st.sampled_from([0, 10, 240, 3840]),
                                  velocity=st.integers(1, 127), accent_velocity=st.integers(1, 127),
                                  suggested_bar_mask=st.lists(st.booleans(), min_size=bars, max_size=bars).map(tuple),
                                  activity=unit)) for lane in Lane}
    tf = draw(st.none() | st.lists(st.lists(st.floats(0, 2, allow_nan=False), min_size=k, max_size=k).map(tuple),
                                   min_size=k, max_size=k).map(tuple))
    steps = draw(st.integers(4, 32))
    pitch = PitchDomain(bank=tuple(draw(st.lists(small, min_size=bars * 384, max_size=bars * 384))),
                        degree_weights=tuple(draw(st.lists(unit, min_size=k, max_size=k))),
                        transition_factors=tf, octave_up_probability=draw(unit), anchor=draw(small),
                        lane_rules={lane: draw(lpr) for lane in Lane}, pitch_seed=draw(u64))
    rhythm = RhythmDomain(steps=steps, pulses=draw(st.integers(0, steps)),
                          rotation=draw(st.integers(0, steps - 1)),
                          division_ticks=draw(st.sampled_from([120, 160, 240, 320, 480, 960, 1920])),
                          lane_gates=gates, rhythm_seed=draw(u64),
                          force_steps=tuple(draw(st.lists(st.sampled_from([-1, 0, 1]), max_size=steps))))
    cons = Constraints(
        pitch_mask=tuple(draw(st.lists(st.booleans(), min_size=k, max_size=k))),
        rest_masks=draw(st.dictionaries(lanes, st.lists(st.booleans(), min_size=bars, max_size=bars).map(tuple))),
        step_mask=tuple(draw(st.lists(st.booleans(), max_size=steps))),
        channels=draw(lane_map(st.integers(1, 16))),
        latency_offsets_ms=draw(lane_map(st.integers(-100, 100))),
        ranges=draw(lane_map(st.tuples(small, small))),
        pad_voice_limit=draw(st.integers(1, 3)), chromatic_tension=draw(st.booleans()),
        locks=tuple(draw(st.lists(st.sampled_from(["pitch", "rhythm.steps", "pitch.degreeWeights"]),
                                  unique=True))))
    settings_ = Settings(genre=draw(st.sampled_from(["Trance", "Custom"])), custom_genre=draw(st.text(max_size=20)),
                         root=draw(st.integers(0, 11)), scale=scale, phrase_bars=bars)
    return Snapshot(settings=settings_, pitch=pitch, rhythm=rhythm, constraints=cons,
                    generation_id="3f2b8c1e-5d4a-4e6b-9c7d-0a1b2c3d4e5f",
                    parent_revision=draw(st.integers(0, 2**53 - 1)), request_id="")


@settings(max_examples=60, deadline=None)
@given(snapshots())
def test_property_snapshot_round_trip_exact(s):
    d = snapshot_to_dict(s)
    assert snapshot_from_dict(d) == s
    # survives the real wire: canonical bytes -> parse -> same object and same bytes
    b = canonical_json(d)
    d2 = json.loads(b)
    assert snapshot_from_dict(d2) == s
    assert canonical_json(snapshot_to_dict(snapshot_from_dict(d2))) == b


def test_fixture_dict_round_trip_exact():
    for name in ("snapshot.valid.starter.json", "snapshot.valid.two_bars.json"):
        d = fixture(name)
        assert snapshot_to_dict(snapshot_from_dict(d)) == d


def test_starter_round_trip_if_engine_present():
    starter = pytest.importorskip("genesis_core.starter")
    for seed in (1, 2, 99):
        s = starter.starter_snapshot(seed)
        assert snapshot_from_dict(snapshot_to_dict(s)) == s


def test_wire_names_are_camel_case_and_seeds_strings():
    d = snapshot_to_dict(base_snapshot())
    assert isinstance(d["pitch"]["pitchSeed"], str) and isinstance(d["rhythm"]["rhythmSeed"], str)
    assert "laneGates" in d["rhythm"] and "durationTicks" in d["rhythm"]["laneGates"]["bass"]
    assert set(d["constraints"]["latencyOffsetMs"]) == {"melody", "pad", "bass", "counter"}


def test_unknown_and_missing_fields_rejected():
    d = fixture("snapshot.valid.starter.json")
    d2 = copy.deepcopy(d); d2["rhythm"]["swing"] = 0.1
    with pytest.raises(SerializationError):
        snapshot_from_dict(d2)
    d3 = copy.deepcopy(d); del d3["constraints"]["latencyOffsetMs"]
    with pytest.raises(SerializationError):
        snapshot_from_dict(d3)
    d4 = copy.deepcopy(d); d4["rhythm"]["laneGates"]["drums"] = d4["rhythm"]["laneGates"]["bass"]
    with pytest.raises(SerializationError):
        snapshot_from_dict(d4)


def test_version_gate():
    d = fixture("snapshot.valid.starter.json")
    d["schemaVersion"] = 2
    with pytest.raises(UnsupportedVersion):
        snapshot_from_dict(d)


@pytest.mark.parametrize("good", ["0", "1", "18446744073709551615"])
def test_seed_strings_ok(good):
    assert seed_to_str(seed_from_str(good)) == good


@pytest.mark.parametrize("bad", ["", "01", "-1", "18446744073709551616", "1e3", " 1", 5, "١"])
def test_seed_strings_rejected(bad):
    with pytest.raises(SerializationError):
        seed_from_str(bad)


def test_document_hashes_and_checksum():
    s = base_snapshot()
    ev = [NoteEvent(0, 168, 60, 112, Lane.MELODY, 1)]
    doc = snapshot_document(s, event_schedule=ev, review={"metrics": {"score": 0.7}, "reviewerProvider": "local",
                                                          "algorithmVersion": "genesis-core/1", "accepted": True})
    verify_checksum(doc)
    parsed = parse_snapshot_document(doc)
    assert parsed.snapshot == s and parsed.event_schedule == tuple(ev)
    tampered = copy.deepcopy(doc); tampered["pitch"]["bank"][0] = 62
    with pytest.raises(ChecksumMismatch):
        parse_snapshot_document(tampered)
    # hashes alone (no checksum) are also verified
    no_sum = {k: v for k, v in tampered.items() if k != "checksum"}
    with pytest.raises(ChecksumMismatch):
        parse_snapshot_document(no_sum)


def test_checksum_excludes_itself():
    d = with_checksum({"a": 1})
    assert with_checksum(d) == d
    d["checksum"] = "sha256:" + "0" * 64
    with pytest.raises(ChecksumMismatch):
        verify_checksum(d)


def test_payload_limit():
    big = {"x": "a" * (MAX_PAYLOAD_BYTES)}
    with pytest.raises(PayloadTooLarge):
        dumps(big)
    with pytest.raises(PayloadTooLarge):
        loads(b" " * (MAX_PAYLOAD_BYTES + 1))
    assert len(dumps(snapshot_to_dict(base_snapshot()))) < MAX_PAYLOAD_BYTES


def test_max_size_snapshot_fits_limit():
    s = base_snapshot()
    s16 = replace(s, settings=replace(s.settings, phrase_bars=16),
                  pitch=replace(s.pitch, bank=(127,) * 6144))
    assert len(dumps(snapshot_document(s16))) <= MAX_PAYLOAD_BYTES


@pytest.mark.parametrize("raw", [b'{"a": NaN}', b'{"a": Infinity}', b'{"a": 1, "a": 2}'])
def test_loads_rejects_non_finite_and_duplicates(raw):
    with pytest.raises(SerializationError):
        loads(raw)


def test_note_event_round_trip():
    e = NoteEvent(480, 312, 43, 115, Lane.BASS, 3, 0)
    assert note_event_from_dict(note_event_to_dict(e)) == e
    assert note_event_to_dict(e)["voiceIndex"] == 0


@pytest.mark.parametrize("name", ["request.valid.composition_ref.json", "request.valid.rhythm_with_snapshot.json"])
def test_request_round_trip(name):
    d = fixture(name)
    r = request_from_dict(d)
    assert request_to_dict(r) == d
    assert request_from_dict(request_to_dict(r)) == r
    assert r.controls.variation == 0.5 and r.seed == 123456789


def test_request_parsed_fields():
    r = request_from_dict(fixture("request.valid.rhythm_with_snapshot.json"))
    assert r.kind.value == "rhythm" and r.active_snapshot is not None
    assert r.channels[Lane.PAD] == 2 and r.held_notes[0].off_tick == 27000
    assert r.rest_masks[Lane.COUNTER] == (False, True, False, False)
    assert r.controls == EffectiveControls(density=0.4375, steps=16, rotation=0, division="1/16",
                                           bass_activity=0.65, pad_activity=0.35, counter_activity=0.25,
                                           variation=0.5)


def test_device_state_round_trip_with_and_without_previous():
    for name in ("device_state.valid.with_previous.json", "device_state.valid.fresh.json"):
        d = fixture(name)
        st_ = device_state_from_dict(d)
        assert device_state_to_dict(st_) == d
    st_ = device_state_from_dict(fixture("device_state.valid.fresh.json"))
    assert st_.previous_snapshot is None
    tampered = fixture("device_state.valid.with_previous.json")
    tampered["previousSnapshot"]["pitch"]["bank"][3] = 60 if tampered["previousSnapshot"]["pitch"]["bank"][3] != 60 else 62
    with pytest.raises(ChecksumMismatch):
        device_state_from_dict(tampered)


def test_device_state_object_round_trip():
    s = base_snapshot()
    st_ = DeviceState("9b2d5f3a-1c4e-4a6b-8d7f-112233445566", s, replace(s, parent_revision=3),
                      EffectiveControls(density=0.25, division="1/8"), pending_settings=Settings(root=5))
    assert device_state_from_dict(device_state_to_dict(st_)) == st_
