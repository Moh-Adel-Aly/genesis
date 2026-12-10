"""PCG32 and stable hash (spec §4.1, §4.3) -- simulated; supports T02."""
from hypothesis import given, strategies as st

from genesis_core.prng import PCG32, hash64, splitmix64, unit_hash

M64 = 2**64 - 1


def ref_pcg32(seed, seq, n):
    """Second, independently written transcription of pcg_basic.c."""
    state, inc = 0, ((seq << 1) | 1) & M64

    def rnd():
        nonlocal state
        old = state
        state = (old * 0x5851F42D4C957F2D + inc) % 2**64
        x = (((old >> 18) ^ old) >> 27) % 2**32
        r = old >> 59
        return ((x >> r) | (x << ((32 - r) % 32))) % 2**32

    rnd()
    state = (state + seed) % 2**64
    rnd()
    return [rnd() for _ in range(n)]


def test_published_demo_vector():
    r = PCG32(42, 54)
    assert [r.next_u32() for _ in range(6)] == [
        0xA15C02B7, 0x7B47F409, 0xBA1D3330, 0x83D2F293, 0xBFA4784B, 0xCBED606E]


@given(st.integers(0, M64), st.integers(0, 2**63 - 1))
def test_matches_independent_implementation(seed, stream):
    r = PCG32(seed, stream)
    assert [r.next_u32() for _ in range(8)] == ref_pcg32(seed, stream, 8)


def test_streams_are_independent_and_deterministic():
    a = [PCG32(7, 1).next_u32() for _ in range(1)]
    b = [PCG32(7, 2).next_u32() for _ in range(1)]
    assert a != b
    r1, r2 = PCG32(99, 3), PCG32(99, 3)
    assert [r1.next_u32() for _ in range(100)] == [r2.next_u32() for _ in range(100)]


def test_next_float_range_and_resolution():
    r = PCG32(1, 1)
    for _ in range(2000):
        f = r.next_float()
        assert 0.0 <= f < 1.0
        assert f * 2**32 == int(f * 2**32)


def test_splitmix64_reference_value():
    # Vigna's splitmix64 seeded with 0: first output.
    assert splitmix64(0) == 0xE220A8397B1DCDAF


@given(st.integers(0, M64), st.lists(st.integers(-2**63, 2**64 - 1), max_size=4))
def test_unit_hash_stable_and_in_range(seed, vals):
    u = unit_hash(seed, *vals)
    assert 0.0 <= u < 1.0
    assert u == unit_hash(seed, *vals)
    assert 0 <= hash64(seed, *vals) <= M64


def test_unit_hash_depends_on_every_coordinate():
    base = unit_hash(5, 3, 2, 480)
    assert base != unit_hash(6, 3, 2, 480)
    assert base != unit_hash(5, 3, 1, 480)
    assert base != unit_hash(5, 3, 2, 520)


def test_unit_hash_roughly_uniform():
    us = [unit_hash(11, 3, 0, t) for t in range(0, 40 * 4000, 40)]
    mean = sum(us) / len(us)
    assert 0.47 < mean < 0.53
    assert sum(u < 0.25 for u in us) / len(us) == __import__("pytest").approx(0.25, abs=0.03)
