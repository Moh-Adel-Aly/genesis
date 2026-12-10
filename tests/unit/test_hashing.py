"""Domain hashes (spec §2.2, §5.2, §6.1, §6.2). Covers T02, T03, T04, T05 hash invariants (simulated), T30 (hashes unchanged by latency)."""
import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path

from hypothesis import given, settings, strategies as st

from genesis_core.canonical import canonical_json
from genesis_core.hashing import (
    effective_rhythm, full_preimage, full_sha256, pitch_preimage, pitch_sha256, rhythm_sha256,
    snapshot_hashes,
)
from genesis_core.serialize import snapshot_document, snapshot_from_dict
from genesis_core.types import EffectiveControls, Lane, NoteEvent

FIX = Path(__file__).resolve().parents[2] / "contracts" / "fixtures"
HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

# Golden values for contracts/fixtures/snapshot.valid.starter.json. A change here means the
# canonicalization or a preimage changed: bump the hash tag and update golden vectors together.
GOLDEN = {
    "pitchSha256": "sha256:6cca2c444d51e93dfa64dc1f733a40b98c423dd8c4d4d29fb2798d3f1e964c84",
    "rhythmSha256": "sha256:8c4a9598380a0464205a74dc59c813dd6af86d8f64eb1789a8b46bc013a58bcb",
    "fullSha256": "sha256:59a45f77d2f8716fb5a8263b855b4406eb81f64e4316b47015ec2959bc635b6e",
}


def snap():
    return snapshot_from_dict(json.loads((FIX / "snapshot.valid.starter.json").read_text(encoding="utf-8")))


def test_golden_hashes():
    assert snapshot_hashes(snap()) == GOLDEN


def test_format_and_preimage_definition():
    s = snap()
    for h in snapshot_hashes(s).values():
        assert HASH_RE.match(h)
    assert pitch_sha256(s) == "sha256:" + hashlib.sha256(canonical_json(pitch_preimage(s))).hexdigest()
    assert full_sha256(s) == "sha256:" + hashlib.sha256(canonical_json(full_preimage(s))).hexdigest()
    assert pitch_preimage(s)["hash"] == "genesis.pitch/1"


def test_deterministic_repeated():
    assert len({full_sha256(snap()) for _ in range(20)}) == 1


def test_rhythm_change_keeps_pitch_hash():  # AI Rhythm invariant (T04)
    s = snap()
    s2 = replace(s, rhythm=replace(s.rhythm, pulses=9, rhythm_seed=77))
    assert pitch_sha256(s2) == pitch_sha256(s)
    assert rhythm_sha256(s2) != rhythm_sha256(s)
    assert full_sha256(s2) != full_sha256(s)


def test_pitch_change_keeps_rhythm_hash():  # New Melody invariant (T05)
    s = snap()
    bank = list(s.pitch.bank); bank[100] = 72 if bank[100] != 72 else 70
    s2 = replace(s, pitch=replace(s.pitch, bank=tuple(bank), pitch_seed=5))
    assert rhythm_sha256(s2) == rhythm_sha256(s)
    assert pitch_sha256(s2) != pitch_sha256(s)


def test_pitch_hash_covers_rules_seed_and_key():
    s = snap()
    rules = dict(s.pitch.lane_rules)
    rules[Lane.COUNTER] = replace(rules[Lane.COUNTER], transform_probs=(("7", 0.5),))
    variants = [
        replace(s, pitch=replace(s.pitch, lane_rules=rules)),
        replace(s, pitch=replace(s.pitch, pitch_seed=s.pitch.pitch_seed + 1)),
        replace(s, pitch=replace(s.pitch, octave_up_probability=0.5)),
        replace(s, settings=replace(s.settings, root=2)),
    ]
    assert len({pitch_sha256(v) for v in variants} | {pitch_sha256(s)}) == len(variants) + 1


def test_rhythm_hash_covers_gates_seed_and_force_steps():
    s = snap()
    gates = dict(s.rhythm.lane_gates)
    gates[Lane.BASS] = replace(gates[Lane.BASS], window_ticks=240)
    variants = [
        replace(s, rhythm=replace(s.rhythm, lane_gates=gates)),
        replace(s, rhythm=replace(s.rhythm, rhythm_seed=s.rhythm.rhythm_seed + 1)),
        replace(s, rhythm=replace(s.rhythm, force_steps=(1,) + (0,) * 15)),
        replace(s, settings=replace(s.settings, phrase_bars=8)),
    ]
    assert len({rhythm_sha256(v) for v in variants} | {rhythm_sha256(s)}) == len(variants) + 1


def test_constraints_outside_domain_hashes_but_in_full():
    s = snap()
    s2 = replace(s, constraints=replace(s.constraints, pitch_mask=(True,) * 6 + (False,)))
    assert pitch_sha256(s2) == pitch_sha256(s) and rhythm_sha256(s2) == rhythm_sha256(s)
    assert full_sha256(s2) != full_sha256(s)


def test_latency_offsets_excluded_from_all_hashes():  # F14 / T30
    s = snap()
    lat = {Lane.MELODY: -100, Lane.PAD: 0, Lane.BASS: 50, Lane.COUNTER: 100}
    s2 = replace(s, constraints=replace(s.constraints, latency_offsets_ms=lat))
    assert snapshot_hashes(s2) == snapshot_hashes(s)


def test_derived_cache_and_review_excluded():
    s = snap()
    a = snapshot_document(s)
    b = snapshot_document(s, event_schedule=[NoteEvent(0, 100, 60, 100, Lane.MELODY, 1)],
                          review={"metrics": {"x": 1.0}, "reviewerProvider": "local",
                                  "algorithmVersion": "genesis-core/1", "accepted": False})
    assert a["hashes"] == b["hashes"] == snapshot_hashes(s)
    assert a["checksum"] != b["checksum"]  # transport checksum does cover them


def test_controls_overlay():
    s = snap()
    same = EffectiveControls(density=7 / 16, steps=16, rotation=0, division="1/16")
    assert rhythm_sha256(s, same) == rhythm_sha256(s)
    c = EffectiveControls(density=0.5, division="1/8", bass_activity=0.0)
    r = effective_rhythm(s.rhythm, c)
    assert (r.pulses, r.division_ticks, r.lane_gates[Lane.BASS].activity) == (8, 480, 0.0)
    assert rhythm_sha256(s, c) == rhythm_sha256(replace(s, rhythm=r))
    assert rhythm_sha256(s, c) != rhythm_sha256(s)
    assert pitch_sha256(s) == pitch_sha256(replace(s, rhythm=r))


def test_overlay_matches_engine_if_present():
    import pytest
    render = pytest.importorskip("genesis_core.render")
    s = snap()
    for c in (EffectiveControls(density=0.3, steps=12, rotation=20), EffectiveControls(division="1/4"),
              EffectiveControls(pad_activity=1.0, counter_activity=0.1), EffectiveControls(steps=40)):
        assert effective_rhythm(s.rhythm, c) == render.effective_rhythm(s, c)


@settings(max_examples=50, deadline=None)
@given(st.integers(0, 2**64 - 1), st.integers(0, 2**64 - 1))
def test_seed_sensitivity(a, b):
    s = snap()
    sa = replace(s, pitch=replace(s.pitch, pitch_seed=a))
    sb = replace(s, pitch=replace(s.pitch, pitch_seed=b))
    assert (pitch_sha256(sa) == pitch_sha256(sb)) == (a == b)
