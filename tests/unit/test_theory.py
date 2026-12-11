"""Automatic rhythm/melody theory (core/genesis_core/theory.py)."""
from dataclasses import replace

from genesis_core import theory
from genesis_core.genres import get_profile
from genesis_core.render import render
from genesis_core.starter import starter_snapshot
from genesis_core.types import BAR_TICKS, Lane, NoteEvent, RhythmDomain

B4 = 4 * BAR_TICKS


def rhythm(steps=16, pulses=5, rotation=0, division=240, **kw):
    return RhythmDomain(steps=steps, pulses=pulses, rotation=rotation, division_ticks=division, **kw)


def test_wnbd_on_beat_is_zero_and_offbeat_is_positive():
    assert theory.wnbd([0, 960, 1920, 2880], BAR_TICKS) == 0.0
    assert theory.wnbd([240, 1200], BAR_TICKS) > 0.0


def test_bossa_rotation_is_more_syncopated_than_plain_e5_16():
    # E(5,16) rotation 0 = x..x..x..x..x... ; the off-8th share cannot tell rotations apart,
    # WNBD does (Gomez et al. 2005): rank must differ between rotations.
    r0 = theory.syncopation_rank(rhythm(rotation=0), B4)
    ranks = {theory.syncopation_rank(rhythm(rotation=r), B4) for r in range(16)}
    assert r0 is not None and len(ranks) > 2


def test_best_rotation_follows_genre_target_and_prefers_beat_one():
    low = replace(get_profile("Psytrance"), syncopation=(0.1, 0.15))
    high = replace(get_profile("Breakbeat"), syncopation=(0.65, 0.7))
    base = rhythm(rotation=3)
    r_low = theory.best_rotation(base, low, B4)
    r_high = theory.best_rotation(base, high, B4)
    rank = lambda r: theory.syncopation_rank(base, B4, r)  # noqa: E731
    assert rank(r_low) < rank(r_high)
    ticks = theory._master(base, r_low, B4)
    assert any(t % BAR_TICKS == 0 for t in ticks)          # a pulse on beat 1


def test_accents_on_beats_or_real_anticipations():
    snap = starter_snapshot(1)
    r = snap.rhythm
    rule = r.lane_gates[Lane.MELODY]
    acc = rule.accent_velocity

    def ev(t, v):
        return NoteEvent(tick=t, duration=100, pitch=60, velocity=v, lane=Lane.MELODY, channel=1)
    good = [ev(0, acc), ev(840, acc)]            # beat 1; anticipation of beat 2 (left empty)
    bad = [ev(840, acc), ev(960, rule.velocity)]  # off-beat accent with its next beat played
    assert theory.accent_fit(good, r, B4) == 1.0
    assert theory.accent_fit(bad, r, B4) == 0.0


def _spoiled():
    """Starter snapshot whose melody hits the 2nd degree on every beat and at the end."""
    snap = starter_snapshot(1)
    st = snap.settings
    B = st.phrase_bars * BAR_TICKS
    mel = sorted({e.tick for e in render(snap) if e.lane is Lane.MELODY})
    second = 60 + st.root + st.scale[1]          # never a tonic-chord tone, in scale
    bank = list(snap.pitch.bank)
    for t in [t for t in mel if t % 960 == 0] + [mel[-1]]:
        bank[(t % B) // 10] = second
    return theory.with_bank(snap, tuple(bank)), mel


def test_revise_melody_fixes_beats_and_ending():
    snap, mel = _spoiled()
    assert any(t % 960 == 0 for t in mel)
    bank = theory.revise_melody(snap, render(snap))
    assert bank is not None
    revised = theory.with_bank(snap, bank)
    st = snap.settings
    allowed = {(st.root + d) % 12 for d in st.scale}
    after = sorted((e for e in render(revised) if e.lane is Lane.MELODY), key=lambda e: e.tick)
    assert all(e.pitch % 12 in allowed for e in after)
    for e in after:
        if e.tick % 960 == 0:
            assert e.pitch % 12 in theory._chord_pcs(revised, e.tick // BAR_TICKS, allowed)
    assert after[-1].pitch % 12 in {st.root % 12, (st.root + 7) % 12}


def test_revision_changes_only_cells_under_melody_onsets():
    snap, mel = _spoiled()
    bank = theory.revise_melody(snap, render(snap))
    B = snap.settings.phrase_bars * BAR_TICKS
    changed = {i for i, (a, b) in enumerate(zip(snap.pitch.bank, bank)) if a != b}
    assert changed and changed <= {(t % B) // 10 for t in mel}


def test_large_leap_is_followed_by_a_step_back():
    snap = starter_snapshot(1)
    events = [NoteEvent(tick=t, duration=100, pitch=p, velocity=100, lane=Lane.MELODY, channel=1)
              for t, p in ((960, 60), (1200, 72), (1440, 74), (1680, 67))]   # leap, then further up
    bank = theory.revise_melody(snap, events)
    assert bank is not None
    fixed = bank[1440 // 10]
    assert fixed < 72 and 72 - fixed <= 4
