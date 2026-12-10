"""Pitch relationships and voicing (spec §4.4) -- simulated; T12."""
from hypothesis import given, strategies as st

from genesis_core.pitch import (VoiceLeader, allowed_pitch_classes, diatonic_shift, fold_to_range,
                                legal_pitches, low_register_seconds, map_to_lane, nearest_legal)
from genesis_core.types import DEFAULT_RANGES, Lane, LanePitchRule, Settings

CMIN = Settings()
CMIN_PCS = {0, 2, 3, 5, 7, 8, 10}


def leader(rules=None, mask=(True,) * 7, voices=1, chromatic=False, seed=1):
    rules = rules or {}
    return VoiceLeader(CMIN, mask, rules, dict(DEFAULT_RANGES), voices, seed, chromatic)


def test_nearest_legal_tie_lower():
    legal = legal_pitches(frozenset(CMIN_PCS), 60, 83)
    assert nearest_legal(69, legal) == 68  # A -> Ab (tie with Bb resolves lower)
    assert nearest_legal(61, legal) == 60
    assert nearest_legal(10, legal) == 60 and nearest_legal(120, legal) == 82
    assert nearest_legal(60, ()) is None


def test_fold_preserves_pitch_class():
    assert fold_to_range(96, 60, 83) == 72 and fold_to_range(30, 36, 59) == 42
    assert map_to_lane(97, legal_pitches(frozenset(CMIN_PCS), 60, 83), 60, 83) == 72  # C#->C


def test_T12_counter_fifth_on_D():
    rules = {Lane.COUNTER: LanePitchRule(60, 95, transform_probs=(("7", 1.0),))}
    for t in range(0, 3840, 40):
        ps = leader(rules).counter(62, t)
        assert ps == (68,)
        assert all(p % 12 != 9 for p in ps)
    # Chromatic tension (off in MVP) keeps the literal fifth.
    assert leader(rules, chromatic=True).counter(62, 0) == (69,)


def test_counter_transforms_sum_and_third():
    both = {Lane.COUNTER: LanePitchRule(60, 95, transform_probs=(("7", 1.0), ("12", 1.0)))}
    assert leader(both).counter(60, 0) == (79,)  # 60+19 = G
    third = {Lane.COUNTER: LanePitchRule(60, 95, transform_probs=(("third", 1.0),))}
    assert leader(third).counter(60, 0) == (63,)  # C -> Eb diatonic third
    assert leader(third).counter(67, 0) == (70,)


def test_counter_transform_probability_is_stable_per_tick():
    rules = {Lane.COUNTER: LanePitchRule(60, 95, transform_probs=(("12", 0.25),))}
    a = [leader(rules).counter(60, t) for t in range(0, 15360, 40)]
    b = [leader(rules).counter(60, t) for t in range(0, 15360, 40)]
    assert a == b
    share = sum(p == (72,) for p in a) / len(a)
    assert 0.15 < share < 0.35


def test_bass_register_and_root_fifth_preference():
    lv = leader({Lane.BASS: LanePitchRule(36, 59)})
    assert lv.assign(0, Lane.BASS, 63, 300) == (39,)
    assert lv.assign(480, Lane.BASS, 82, 300) == (46,)  # closest octave to previous
    lv = leader({Lane.BASS: LanePitchRule(36, 59, prefer_root_fifth=1.0)})
    assert lv.bass(65, 960)[0] % 12 == 7        # F -> fifth G (2 semitones) beats root C (5)
    assert lv.bass(65, 240)[0] % 12 == 5        # off-beat keeps sampled class
    lv = leader({Lane.BASS: LanePitchRule(36, 59, prefer_root_fifth=1.0, harmonic_anchor=(4,))})
    assert lv.bass(60, 0)[0] % 12 in (7, 2)     # anchor degree 4 (G): root G, fifth D


def test_pad_voicing_triad_closest_inversion():
    lv = leader({Lane.PAD: LanePitchRule(48, 83, pad_voices=3)}, voices=3)
    c1 = lv.assign(0, Lane.PAD, 60, 900)
    assert c1 == (55, 60, 63)                # C minor triad closest to anchor C4 (dist 5+0+3)
    c2 = lv.assign(960, Lane.PAD, 65, 900)   # F minor triad F Ab C, closest inversion to c1
    assert sorted(p % 12 for p in c2) == [0, 5, 8]
    assert c2 == (56, 60, 65)
    assert max(c2) - min(c2) <= 12 and len(set(c2)) == 3


def test_pad_voice_limit_caps_voices():
    lv = leader({Lane.PAD: LanePitchRule(48, 83, pad_voices=3)}, voices=1)
    assert len(lv.pad(60, 0)) == 1


def test_pitch_mask_applies_to_all_lanes():
    mask = (True, False, True, False, True, False, False)  # C Eb G only
    rules = {Lane.COUNTER: LanePitchRule(60, 95, transform_probs=(("7", 1.0),))}
    lv = leader(rules, mask=mask)
    assert lv.melody(62) == (63,)  # D -> Eb (1 semitone) rather than C (2)
    assert allowed_pitch_classes(CMIN, mask) == {0, 3, 7}
    assert lv.counter(60, 0)[0] % 12 in {0, 3, 7}


def test_all_masked_suppresses():
    lv = leader(mask=(False,) * 7)
    for lane in Lane:
        assert lv.assign(0, lane, 60, 100) == ()


def test_low_register_second_guard():
    assert low_register_seconds((50,), (52,)) == 1 and low_register_seconds((70,), (72,)) == 0
    lv = leader({Lane.PAD: LanePitchRule(48, 83), Lane.BASS: LanePitchRule(36, 59)})
    lv.assign(0, Lane.PAD, 51, 3000)          # pad holds Eb3 (51)
    lv.prev[Lane.BASS] = (50,)                # voice leading alone would keep D3 (50)
    b = lv.assign(480, Lane.BASS, 50, 300)    # 50 vs held 51 is a low second -> 38
    assert b == (38,)


@given(st.integers(0, 127), st.sampled_from(list(Lane)), st.integers(0, 15320))
def test_assign_always_legal(sampled, lane, tick):
    rules = {Lane.PAD: LanePitchRule(48, 83, pad_voices=3),
             Lane.COUNTER: LanePitchRule(60, 95, transform_probs=(("7", .5), ("12", .5), ("third", .5)))}
    ps = leader(rules, voices=3).assign(tick, lane, sampled, 40)
    lo, hi = DEFAULT_RANGES[lane]
    assert ps and all(lo <= p <= hi and p % 12 in CMIN_PCS for p in ps)
    assert len(set(ps)) == len(ps)


def test_diatonic_shift():
    assert diatonic_shift(60, CMIN, 2) == 63 and diatonic_shift(70, CMIN, 2) == 74  # Bb -> D
    assert diatonic_shift(61, CMIN, 2) == 63  # snaps C# down to C first
