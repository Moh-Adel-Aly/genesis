"""Master Euclid and knob conversions (spec §2.1, §4.2) -- simulated; T01."""
import math

import pytest
from hypothesis import given, strategies as st

from genesis_core.euclid import (apply_force_steps, division_from_knob, euclid, master_onset_ticks,
                                 master_step_index, master_steps, pulses_from_density,
                                 rotation_from_knob, steps_from_knob)


def idx(p):
    return [i for i, x in enumerate(p) if x]


def test_T01():
    assert idx(euclid(16, 7, 0)) == [0, 3, 5, 7, 10, 12, 14]
    assert idx(euclid(16, 7, 1)) == [1, 4, 6, 8, 11, 13, 15]
    assert idx(euclid(16, 0, 0)) == []
    assert idx(euclid(16, 16, 0)) == list(range(16))


def test_spec_golden_n8():
    assert [int(x) for x in euclid(8, 3, 0)] == [1, 0, 0, 1, 0, 0, 1, 0]
    assert [int(x) for x in euclid(8, 3, 1)] == [0, 1, 0, 0, 1, 0, 0, 1]


@given(st.integers(4, 32).flatmap(lambda n: st.tuples(st.just(n), st.integers(0, n), st.integers(-64, 64))))
def test_rotation_property(args):
    n, p, r = args
    base, rot = euclid(n, p, 0), euclid(n, p, r)
    assert sum(rot) == p
    assert all(rot[i] == base[(i - r) % n] for i in range(n))


def test_invalid_args():
    with pytest.raises(ValueError):
        euclid(8, 9)
    with pytest.raises(ValueError):
        euclid(0, 0)


def test_force_and_density_stop():
    pat = euclid(8, 3, 0)
    forced = apply_force_steps(pat, (-1, 1))
    assert forced[0] is False and forced[1] is True and forced[3] is True
    assert master_steps(8, 3, 0, (1, 1, 1), stopped=True) == (False,) * 8
    assert master_steps(8, 3, 0, (0, 1)) == forced[:0] + (True, True) + pat[2:]


def test_knob_conversions():
    assert pulses_from_density(7 / 16, 16) == 7
    assert pulses_from_density(0.0, 16) == 0 and pulses_from_density(1.0, 16) == 16
    assert pulses_from_density(1 / 32, 16) == 1  # 0.5 rounds half up
    assert pulses_from_density(float("nan"), 16) == 0
    assert pulses_from_density(5.0, 16) == 16
    assert steps_from_knob(0) == 4 and steps_from_knob(1) == 32 and steps_from_knob(0.5) == 18
    assert steps_from_knob(12 / 28) == 16
    assert rotation_from_knob(1.0, 16) == 15 and rotation_from_knob(0.0, 16) == 0
    assert rotation_from_knob(0.5, 16) == 8  # 7.5 rounds half up
    assert [division_from_knob(i / 6) for i in range(7)] == ["1/32", "1/16T", "1/16", "1/8T", "1/8", "1/4", "1/2"]
    assert division_from_knob(-1) == "1/32" and division_from_knob(2) == "1/2"


@given(st.floats(0, 1), st.integers(4, 32))
def test_pulses_formula(x, steps):
    assert pulses_from_density(x, steps) == math.floor(x * steps + 0.5)


def test_master_ticks_phrase_reset_and_truncation():
    # 5 steps of 1/4 = 4800 ticks do not divide a 2-bar phrase: phase restarts each phrase.
    pat = euclid(5, 2, 0)
    ticks = master_onset_ticks(pat, 960, 7680)
    assert ticks == tuple(t for t in range(0, 7680, 960) if pat[(t // 960) % 5])
    assert master_step_index(4800, 960, 5) == 0
