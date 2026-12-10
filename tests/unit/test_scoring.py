"""Musical fitness scoring (spec §5.3) on hand-built events — simulated.

Covers the scorer side of T25 (genre-relative metrics reported separately);
listening calibration itself is a manual test.
"""
import math

import pytest

from genesis_core import scoring
from genesis_core.genres import get_profile
from genesis_core.types import DEFAULT_CHANNELS, DEFAULT_SCALE, Lane, NoteEvent, RequestKind

CH = DEFAULT_CHANNELS


def ev(tick, pitch, lane=Lane.MELODY, dur=200, vel=100, voice=0):
    return NoteEvent(tick, dur, pitch, vel, lane, CH[lane], voice)


def score(events, genre="Melodic Techno", **kw):
    kw.setdefault("phrase_bars", 1)
    return scoring.score_events(events, profile=get_profile(genre), root=0, scale=DEFAULT_SCALE, **kw)


def phrase(pitches, step=240, lane=Lane.MELODY, dur=200, start=0):
    return [ev(start + i * step, p, lane, dur) for i, p in enumerate(pitches)]


def test_weights_sum_to_one_and_threshold():
    assert math.isclose(sum(scoring.WEIGHTS.values()), 1.0)
    assert scoring.WEIGHTS == {"harmony": .24, "rhythm": .20, "genre": .15, "motif": .15,
                               "loop": .12, "register": .08, "novelty": .06}
    assert scoring.ACCEPT_THRESHOLD == 0.65


def test_fit_function():
    assert scoring.fit(0.5, 0.2, 0.8) == 1.0
    assert scoring.fit(0.0, 0.2, 0.8, 0.4) == pytest.approx(0.5)
    assert scoring.fit(2.0, 0.2, 0.8, 0.4) == 0.0


@pytest.mark.parametrize("events", [
    [],
    [ev(0, 60)],
    phrase([60, 63, 67, 70, 72, 70, 67, 63]),
    phrase([60, 62, 63, 65], step=960) + phrase([36, 43], lane=Lane.BASS, step=1920, dur=1800),
])
def test_features_normalized(events):
    r = score(events)
    assert set(r.features) == set(scoring.WEIGHTS)
    assert all(0.0 <= v <= 1.0 for v in r.features.values())
    assert 0.0 <= r.total <= 1.0
    assert r.total == pytest.approx(sum(scoring.WEIGHTS[k] * v for k, v in r.features.items()))


def test_metric_strength_order():
    s = scoring.metric_strength
    assert s(0) > s(1920) > s(960) > s(480) > s(240) > s(120)


def test_consonant_beats_clashing_harmony():
    mel = phrase([67, 67, 67, 67], step=960, dur=900)
    fifths = mel + phrase([60, 60, 60, 60], lane=Lane.PAD, step=960, dur=900)
    seconds = mel + phrase([66, 66, 66, 66], lane=Lane.PAD, step=960, dur=900)
    a, b = score(fifths), score(seconds)
    assert a.metrics["consonance"] > b.metrics["consonance"]
    assert a.features["harmony"] > b.features["harmony"]


def test_genre_relative_dissonance_not_punished_for_experimental():
    mel = phrase([67, 68, 67, 68], step=960, dur=900)
    clash = mel + phrase([66, 69, 66, 69], lane=Lane.PAD, step=960, dur=900)
    exp, trance = score(clash, "Experimental"), score(clash, "Trance")
    assert exp.features["harmony"] > trance.features["harmony"]


def test_genre_relative_sparsity_and_density():
    sparse = [ev(0, 60, dur=1800), ev(1920, 63, dur=1800)]
    dense = phrase([60, 63, 67, 70, 72, 70, 67, 63, 60, 63, 67, 70, 72, 70, 67, 63], dur=200)
    assert score(sparse, "Ambient").features["genre"] > score(sparse, "Trance").features["genre"]
    assert score(dense, "Trance").features["genre"] > score(dense, "Ambient").features["genre"]


def test_low_register_seconds_softened_by_tolerance():
    evs = phrase([60, 62], step=1920, dur=1800) + [ev(0, 40, Lane.BASS, 1800), ev(0, 42, Lane.PAD, 1800)]
    r_exp, r_tr = score(evs, "Experimental"), score(evs, "Trance")
    assert r_exp.metrics["lowRegisterSeconds"] > 0
    assert r_exp.features["harmony"] > r_tr.features["harmony"]


def test_motif_repetition_measured():
    motif = phrase([60, 63, 67, 63] * 4)
    rnd = phrase([60, 72, 61, 70, 65, 62, 79, 60, 67, 74, 63, 77, 58, 70, 66, 61])
    assert score(motif).metrics["motifRepetition"] > score(rnd).metrics["motifRepetition"]
    assert score(motif, "Hypnotic Techno").features["motif"] > score(rnd, "Hypnotic Techno").features["motif"]


def test_rhythm_complementarity_counter_avoids_melody():
    mel = phrase([60, 63, 67, 70], step=960)
    good = mel + [ev(480 + i * 960, 72, Lane.COUNTER, 150) for i in range(4)]
    bad = mel + [ev(i * 960, 72, Lane.COUNTER, 150) for i in range(4)]
    assert score(good).features["rhythm"] > score(bad).features["rhythm"]


def test_transition_scored_at_actual_reveal_phase():
    old = [ev(0, 60, dur=900), ev(1920, 72, dur=900)]
    new = [ev(0, 60, dur=900), ev(1920, 62, dur=900)]
    early = score(new, old_events=old, reveal_phase=960)    # last old onset before phase: 60
    late = score(new, old_events=old, reveal_phase=3000)    # last old onset before phase: 72
    wrap = score(new, old_events=old, reveal_phase=0)       # phase 0: wraps to last old note (72)
    assert early.metrics["transition"] > late.metrics["transition"]
    assert wrap.metrics["transition"] == pytest.approx(late.metrics["transition"], abs=0.2)
    assert early.features["loop"] > late.features["loop"]


def test_novelty_variation_target_soft_penalty():
    assert scoring.variation_target(0.0) == pytest.approx(0.10)
    assert scoring.variation_target(1.0) == pytest.approx(0.90)
    old = phrase([60, 63, 67, 70])
    same = score(old, old_events=old, kind=RequestKind.RHYTHM, variation=0.0)
    assert same.metrics["distance"] == 0.0
    assert same.features["novelty"] == pytest.approx(1 / (1 + (0.1 / 0.2) ** 2))
    new = phrase([60, 63, 67, 70], start=120)      # every onset moved: d = 1
    far_hi = score(new, old_events=old, kind=RequestKind.RHYTHM, variation=1.0)
    far_lo = score(new, old_events=old, kind=RequestKind.RHYTHM, variation=0.0)
    assert far_hi.features["novelty"] > far_lo.features["novelty"] > 0.0


def test_novelty_domain_by_kind():
    old = phrase([60, 63, 67, 70])
    new = phrase([62, 65, 67, 72])          # same onsets, different pitches
    r = score(new, old_events=old, kind=RequestKind.RHYTHM)
    m = score(new, old_events=old, kind=RequestKind.MELODY)
    c = score(new, old_events=old, kind=RequestKind.COMPOSITION)
    assert r.metrics["distance"] == 0.0
    assert m.metrics["distance"] == pytest.approx(0.75)
    assert c.metrics["distance"] == pytest.approx(0.375)


def test_hard_violation_never_hidden_by_score():
    evs = phrase([60, 63, 67, 70, 67, 63, 60, 63] * 2)
    ok = score(evs)
    bad = score(evs, hard_violations=("register:melody@0",))
    assert bad.total == pytest.approx(ok.total)
    assert not bad.passed
    assert bad.as_dict()["hardViolations"] == ["register:melody@0"]


def test_region_fit_uses_rhythm_domain():
    from genesis_core.types import RhythmDomain
    evs = phrase([60, 63, 67, 70, 67, 63, 60])
    inside = score(evs, rhythm=RhythmDomain(steps=16, pulses=7, division_ticks=240))
    outside = score(evs, rhythm=RhythmDomain(steps=5, pulses=5, division_ticks=1920))
    assert inside.features["genre"] > outside.features["genre"]


def test_reviewer_bonus_capped():
    assert scoring.reviewer_bonus(0, 3) == pytest.approx(0.05)
    assert scoring.reviewer_bonus(2, 3) == pytest.approx(-0.05)
    assert scoring.reviewer_bonus(1, 3) == pytest.approx(0.0)
    assert scoring.reviewer_bonus(0, 1) == pytest.approx(0.05)
    assert scoring.reviewer_bonus(0, 3, cap=0.5) <= 0.5
    for n in range(1, 6):
        for k in range(n):
            assert abs(scoring.reviewer_bonus(k, n)) <= scoring.REVIEWER_BONUS_CAP + 1e-12


def test_metrics_doc_covers_features():
    assert set(scoring.WEIGHTS) <= set(scoring.METRICS_DOC)
