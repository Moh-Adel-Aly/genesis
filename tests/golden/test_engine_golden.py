"""Golden vectors for the reference engine (simulated) -- spec §10 T01 + fixtures.

Fixtures in ``engine_v1/`` were derived independently of ``genesis_core`` by
plain arithmetic (bank cell values, E(16,7) steps, lane duration/velocity
rules), never by dumping renderer output.
"""
import json
from pathlib import Path

import pytest

from genesis_core.euclid import euclid
from genesis_core.prng import PCG32
from genesis_core.render import render
from genesis_core.types import (CELLS_PER_BAR, Constraints, GateTemplate, Lane, LaneGateRule,
                                LanePitchRule, PitchDomain, RhythmDomain, Settings, Snapshot)

GOLDEN = Path(__file__).parent / "engine_v1"


def load(name):
    return json.loads((GOLDEN / name).read_text(encoding="utf-8"))


def test_pcg32_known_answer():
    fx = load("pcg32_known_answer.json")
    rng = PCG32(fx["seed"], fx["stream"])
    assert [rng.next_u32() for _ in fx["u32"]] == fx["u32"]


@pytest.mark.parametrize("case", load("euclid.json")["cases"], ids=lambda c: f"N{c['n']}P{c['p']}R{c['r']}")
def test_T01_euclid_fixture(case):
    pat = euclid(case["n"], case["p"], case["r"])
    if "pattern" in case:
        assert [int(x) for x in pat] == case["pattern"]
    else:
        assert [i for i, x in enumerate(pat) if x] == case["pulse_indices"]


def snapshot_from_fixture(fx) -> Snapshot:
    bars = fx["phraseBars"]
    seq = fx["bankPattern"]
    bank = tuple(seq[i % len(seq)] for i in range(bars * CELLS_PER_BAR))
    gates = {}
    for lane_name, g in fx["gates"].items():
        gates[Lane(lane_name)] = LaneGateRule(GateTemplate(g["template"]), chance=fx["chance"],
                                              chance_q16=fx["chance"], duration_ticks=g["durationTicks"],
                                              velocity=g["velocity"], accent_velocity=g["accentVelocity"],
                                              activity=fx["activity"])
    rules = {Lane.MELODY: LanePitchRule(60, 83), Lane.BASS: LanePitchRule(36, 59)}
    return Snapshot(
        settings=Settings(phrase_bars=bars),
        pitch=PitchDomain(bank=bank, lane_rules=rules, pitch_seed=fx["seed"]),
        rhythm=RhythmDomain(steps=fx["steps"], pulses=fx["pulses"], rotation=fx["rotation"],
                            division_ticks=fx["divisionTicks"], lane_gates=gates, rhythm_seed=fx["seed"]),
        constraints=Constraints(),
    )


@pytest.mark.parametrize("name", ["lane_bank_7cycle.json", "one_pulse.json", "all_rest.json"])
def test_lane_fixture(name):
    fx = load(name)
    events = render(snapshot_from_fixture(fx))
    got = [[e.tick, e.lane.value, e.pitch, e.duration, e.velocity, e.channel, e.voice_index] for e in events]
    assert got == fx["expected"]


def test_lane_fixture_has_expected_shape():
    fx = load("lane_bank_7cycle.json")
    mel = [e for e in fx["expected"] if e[1] == "melody"]
    assert len(mel) == 4 * 7
    assert [e[0] for e in mel[:7]] == [0, 720, 1200, 1680, 2400, 2880, 3360]
