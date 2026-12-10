"""T19 randomized fuzz of the reference engine (simulated).

No invalid MIDI, NaN, out-of-range access, illegal channels or unbounded
processing across random snapshots + knob overlays. Example count is set by
``GENESIS_FUZZ_EXAMPLES`` (default 10000; spec T19 asks for 10k cases).
"""
import math
import os
import time

from hypothesis import HealthCheck, event, given, settings, strategies as st

from genesis_core.bank import generate_bank
from genesis_core.render import lane_onsets, render
from genesis_core.types import (ALLOWED_TEMPLATES, DIVISIONS, MAX_EVENTS_PER_PHRASE, Constraints,
                                EffectiveControls, Lane, LaneGateRule, LanePitchRule, NoteEvent,
                                PitchDomain, RhythmDomain, Settings, Snapshot)

N_EXAMPLES = int(os.environ.get("GENESIS_FUZZ_EXAMPLES", "10000"))
SCALES = [(0, 2, 3, 5, 7, 8, 10), (0, 2, 4, 5, 7, 9, 11), (0, 3, 5, 7, 10), (0, 1, 4, 5, 7, 8, 10),
          tuple(range(12))]
_BANKS = {}

unit = st.floats(0, 1, allow_nan=False)
mostly_high = st.one_of(st.just(1.0), st.floats(0.5, 1.0), unit)
knob = st.one_of(st.floats(-0.5, 1.5), st.just(math.nan))


def bank_for(scale, bars, seed):
    key = (scale, bars, seed)
    if key not in _BANKS:
        _BANKS[key] = generate_bank(scale, tuple(0.2 + 0.1 * (i % 7) for i in range(len(scale))),
                                    seed, bars, anchor=48, octave_up_probability=0.4)
    return _BANKS[key]


@st.composite
def gate_rule(draw, lane):
    return LaneGateRule(
        template=draw(st.sampled_from(ALLOWED_TEMPLATES[lane])),
        window_ticks=draw(st.integers(0, 960)), delay_ticks=draw(st.integers(0, 960)),
        chance=draw(mostly_high), chance_q16=draw(mostly_high), duration_ticks=draw(st.integers(-10, 5000)),
        velocity=draw(st.integers(-5, 200)), accent_velocity=draw(st.integers(-5, 200)),
        suggested_bar_mask=draw(st.one_of(st.just(()), st.lists(st.booleans(), max_size=4).map(tuple))), activity=draw(mostly_high))


@st.composite
def snapshots(draw):
    scale = draw(st.sampled_from(SCALES))
    bars = draw(st.sampled_from((2, 4, 4, 8, 16)))
    root = draw(st.integers(0, 11))
    k = len(scale)
    bank = bank_for(scale, bars, draw(st.integers(0, 3)))
    steps = draw(st.integers(4, 32))
    lanes = set(Lane) if draw(st.integers(0, 3)) else draw(st.sets(st.sampled_from(list(Lane))))
    gates = {lane: draw(gate_rule(lane)) for lane in lanes}
    def lo_hi():
        if draw(st.booleans()):  # occasionally narrow or degenerate ranges
            return tuple(sorted(draw(st.lists(st.integers(0, 127), min_size=2, max_size=2))))
        lo = draw(st.integers(0, 100))
        return lo, min(127, lo + draw(st.integers(12, 48)))
    rules = {
        Lane.PAD: LanePitchRule(*lo_hi(), pad_voices=draw(st.integers(1, 3)), offset_ticks=draw(st.integers(0, 960))),
        Lane.BASS: LanePitchRule(*lo_hi(), prefer_root_fifth=draw(unit),
                                 harmonic_anchor=tuple(draw(st.lists(st.integers(0, 6), max_size=4)))),
        Lane.COUNTER: LanePitchRule(*lo_hi(), transform_probs=tuple(
            (key, draw(unit)) for key in draw(st.lists(st.sampled_from(["7", "12", "19", "third", "-5"]), max_size=4)))),
    }
    ranges = {lane: lo_hi() for lane in Lane}
    cons = Constraints(
        pitch_mask=tuple(draw(st.lists(st.booleans(), min_size=k, max_size=k))),
        rest_masks={lane: tuple(draw(st.lists(st.booleans(), min_size=bars, max_size=bars)))
                    for lane in draw(st.sets(st.sampled_from(list(Lane)), max_size=2))},
        step_mask=draw(st.one_of(st.just(()), st.lists(st.booleans(), max_size=32).map(tuple))),
        channels={lane: draw(st.integers(1, 16)) for lane in Lane},
        ranges=ranges, pad_voice_limit=draw(st.integers(1, 3)), chromatic_tension=draw(st.booleans()))
    rhythm = RhythmDomain(steps=steps, pulses=draw(st.one_of(st.integers(1, steps), st.integers(0, steps))), rotation=draw(st.integers(0, steps - 1)),
                          division_ticks=draw(st.sampled_from([t for _, t in DIVISIONS])), lane_gates=gates,
                          rhythm_seed=draw(st.integers(0, 2**64 - 1)),
                          force_steps=draw(st.one_of(st.just(()), st.lists(st.integers(-1, 1), max_size=32).map(tuple))))
    return Snapshot(settings=Settings(root=root, scale=scale, phrase_bars=bars),
                    pitch=PitchDomain(bank=bank, degree_weights=(0.5,) * k, lane_rules=rules,
                                      pitch_seed=draw(st.integers(0, 2**64 - 1))),
                    rhythm=rhythm, constraints=cons)


@st.composite
def controls(draw):
    def opt(s):
        return draw(st.one_of(st.none(), s))
    return EffectiveControls(density=opt(knob), steps=opt(st.integers(0, 40)),
                             rotation=opt(st.integers(-5, 40)), division=opt(st.sampled_from([n for n, _ in DIVISIONS])),
                             bass_activity=opt(unit), pad_activity=opt(unit), counter_activity=opt(unit))


@settings(max_examples=N_EXAMPLES, deadline=None, suppress_health_check=list(HealthCheck))
@given(snapshots(), st.one_of(st.none(), controls()))
def test_T19_fuzz(snap, ctl):
    t0 = time.perf_counter()
    events = render(snap, ctl)
    assert time.perf_counter() - t0 < 2.0  # bounded processing
    B = snap.settings.phrase_bars * 3840
    event(f"events: {'none' if not events else '1-49' if len(events) < 50 else '50+'}")
    assert len(events) <= MAX_EVENTS_PER_PHRASE
    assert events == sorted(events, key=NoteEvent.sort_key)
    pcs = {(snap.settings.root + s) % 12 for i, s in enumerate(snap.settings.scale) if snap.constraints.pitch_mask[i]}
    seen = set()
    for e in events:
        for v in (e.tick, e.duration, e.pitch, e.velocity, e.channel, e.voice_index):
            assert isinstance(v, int) and not (isinstance(v, float) and math.isnan(v))
        assert 0 <= e.tick < B and 10 <= e.duration <= min(3840, B - e.tick)
        assert 0 <= e.pitch <= 127 and 1 <= e.velocity <= 127
        assert e.channel == snap.constraints.channels[e.lane]
        assert 0 <= e.voice_index <= 2
        lo, hi = snap.constraints.ranges[e.lane]
        assert lo <= e.pitch <= hi
        if not (e.lane is Lane.COUNTER and snap.constraints.chromatic_tension):
            assert e.pitch % 12 in pcs
        key = (e.lane, e.tick, e.pitch)
        assert key not in seen  # unique simultaneous pitches per lane
        seen.add(key)
        rm = snap.constraints.rest_masks.get(e.lane)
        if rm:
            assert rm[e.tick // 3840]
            end_bar = (e.tick + e.duration - 1) // 3840
            assert all(rm[b] for b in range(e.tick // 3840, end_bar + 1))
    # Mono lanes: no overlapping notes.
    for lane in (Lane.MELODY, Lane.BASS, Lane.COUNTER):
        mono = [e for e in events if e.lane is lane]
        assert all(a.tick + a.duration <= b.tick for a, b in zip(mono, mono[1:]))
    # Determinism.
    assert render(snap, ctl) == events
    if ctl is None or ctl.density is None:
        return
    if not ctl.density > 0 and ctl.density == ctl.density:
        assert events == []
        assert all(not v for v in lane_onsets(snap, ctl).values())
