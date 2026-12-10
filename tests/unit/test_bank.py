"""Shared pitch bank (spec §4.1) -- simulated; T02, T03 support."""
import hashlib

import pytest

from genesis_core.bank import BankRejected, bank_index, generate_bank, sample_bank
from genesis_core.types import DEFAULT_DEGREE_WEIGHTS, DEFAULT_SCALE

S = DEFAULT_SCALE
W = DEFAULT_DEGREE_WEIGHTS


def h(bank):
    return hashlib.sha256(bytes(bank)).hexdigest()


def test_length_and_determinism_T02():
    a = generate_bank(S, W, 123)
    assert len(a) == 1536
    assert all(h(generate_bank(S, W, 123)) == h(a) for _ in range(5))
    assert generate_bank(S, W, 124) != a
    assert len(generate_bank(S, W, 1, phrase_bars=16)) == 6144


def test_cells_in_scale_and_register():
    b = generate_bank(S, W, 9)
    pcs = {s % 12 for s in S}
    assert all(p % 12 in pcs and 60 <= p <= 82 for p in b)
    assert b[0] in (60, 72)


def test_all_weights_one_cycles_degrees():
    b = generate_bank(S, (1.0,) * 7, 5, octave_up_probability=0.0)
    assert b[:14] == tuple(60 + S[c % 7] for c in range(14))
    up = generate_bank(S, (1.0,) * 7, 5, octave_up_probability=1.0)
    assert up[:7] == tuple(72 + s for s in S)


def test_octave_stream_separate_from_pitch_stream():
    lo = generate_bank(S, W, 77, octave_up_probability=0.0)
    hi = generate_bank(S, W, 77, octave_up_probability=0.9)
    assert [p % 12 for p in lo] == [p % 12 for p in hi]
    assert lo != hi


def test_pitch_mask_restricts_and_rejects():
    mask = (False, True, False, True, False, True, False)
    b = generate_bank(S, W, 3, pitch_mask=mask)
    allowed = {S[i] for i in range(7) if mask[i]}
    assert {p % 12 for p in b} <= allowed
    assert b[0] in (62, 74)  # first enabled degree when root disabled
    with pytest.raises(BankRejected):
        generate_bank(S, W, 3, pitch_mask=(False,) * 7)
    with pytest.raises(BankRejected):
        generate_bank(S, (0.0, 0.5, 0, 0, 0, 0, 0), 3, pitch_mask=(True, False) + (True,) * 5)
    with pytest.raises(BankRejected):
        generate_bank(S, (0.5,) * 6, 3)


def test_transition_factors_bounded_and_effective():
    k = 7
    # Forbid every move except to the root: bank stays on root forever.
    t = tuple(tuple(5.0 if j == 0 else 0.0 for j in range(k)) for _ in range(k))
    b = generate_bank(S, W, 1, transition_factors=t, octave_up_probability=0.0)
    assert set(b) == {60}


def test_bank_index_and_sampling():
    assert bank_index(0, 4) == 0 and bank_index(15359, 4) == 1535 and bank_index(15360, 4) == 0
    assert bank_index(725, 4) == 72
    b = tuple(range(1536))
    assert sample_bank([x % 128 for x in b], 15360 + 20) == 2
