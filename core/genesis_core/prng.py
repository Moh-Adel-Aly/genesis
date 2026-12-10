"""Deterministic PRNGs for the reference engine (spec §4.1, §4.3).

Two primitives, both fully specified here so other-language ports can match
bit for bit:

* :class:`PCG32` -- M. E. O'Neill's PCG-XSH-RR 64/32 generator, exactly as in
  the reference ``pcg32_srandom_r`` / ``pcg32_random_r`` C code
  (pcg-random.org, ``pcg_basic.c``). 64-bit LCG state, explicit seed and
  stream (sequence) id, 32-bit output.

  - multiplier ``6364136223846793005`` (``0x5851F42D4C957F2D``)
  - increment  ``(stream << 1) | 1`` (always odd)
  - seeding: ``state = 0; step(); state += seed; step()``
  - output: ``xorshifted = ((old >> 18) ^ old) >> 27`` (low 32 bits),
    ``rot = old >> 59``, result ``rotr32(xorshifted, rot)``

  Known answer (pcg32-demo, seed 42, stream 54): first outputs
  ``0xa15c02b7 0x7b47f409 0xba1d3330 0x83d2f293 0xbfa4784b 0xcbed606e``.

* :func:`unit_hash` -- a stateless splitmix64 chain mapping ``(seed, *ints)``
  to a float in ``[0, 1)``. Used where a value must be *stable per
  coordinate* (e.g. the gate thinning ``u`` per ``(lane, tick)``, spec §4.3)
  so it never redraws per loop and does not depend on evaluation order.

Floats are always ``u32 / 2**32`` so they are exactly representable doubles
in every language.
"""
from __future__ import annotations

MASK64 = (1 << 64) - 1
MASK32 = (1 << 32) - 1

PCG_MULTIPLIER = 6364136223846793005  # 0x5851F42D4C957F2D, O'Neill reference
TWO_POW_32 = 4294967296.0

# splitmix64 constants (Steele, Lea, Flood 2014; Vigna's reference code).
SPLITMIX_GAMMA = 0x9E3779B97F4A7C15
SPLITMIX_MUL1 = 0xBF58476D1CE4E5B9
SPLITMIX_MUL2 = 0x94D049BB133111EB


class PCG32:
    """PCG-XSH-RR 64/32 with explicit seed and stream id (spec §4.1)."""

    __slots__ = ("state", "inc")

    def __init__(self, seed: int, stream: int = 0) -> None:
        self.state = 0
        self.inc = (((stream & MASK64) << 1) | 1) & MASK64
        self._step()
        self.state = (self.state + (seed & MASK64)) & MASK64
        self._step()

    def _step(self) -> None:
        self.state = (self.state * PCG_MULTIPLIER + self.inc) & MASK64

    def next_u32(self) -> int:
        old = self.state
        self._step()
        xorshifted = (((old >> 18) ^ old) >> 27) & MASK32
        rot = old >> 59
        return ((xorshifted >> rot) | (xorshifted << ((-rot) & 31))) & MASK32

    def next_float(self) -> float:
        """Uniform float in [0, 1): ``next_u32() / 2**32``."""
        return self.next_u32() / TWO_POW_32

    def bernoulli(self, p: float) -> bool:
        """One draw; true iff ``next_float() < p``. Always consumes one draw."""
        return self.next_float() < p


def splitmix64(x: int) -> int:
    """One splitmix64 output for input state ``x`` (state advanced by gamma)."""
    z = (x + SPLITMIX_GAMMA) & MASK64
    z = ((z ^ (z >> 30)) * SPLITMIX_MUL1) & MASK64
    z = ((z ^ (z >> 27)) * SPLITMIX_MUL2) & MASK64
    return z ^ (z >> 31)


def hash64(seed: int, *values: int) -> int:
    """Stateless 64-bit hash: ``h = sm(seed); h = sm(h ^ v)`` for each value.

    Negative integers are taken as 64-bit two's complement.
    """
    h = splitmix64(seed & MASK64)
    for v in values:
        h = splitmix64(h ^ (v & MASK64))
    return h


def unit_hash(seed: int, *values: int) -> float:
    """Stable float in [0, 1): top 32 bits of :func:`hash64` / 2**32 (spec §4.3)."""
    return (hash64(seed, *values) >> 32) / TWO_POW_32
