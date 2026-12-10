"""Spike B bank note-stream protocol -- simulated (reference decoder only); T07 support.

The Nitro decoder in host/nitro/genesis-bank-spike is checked against this
reference model by that folder's test_dsp.py (exact 6.1.7 compiler IR).
"""
from pathlib import Path
import random
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host" / "nitro" / "genesis-bank-spike"))
import bank_protocol as bp  # noqa: E402

from genesis_core.bank import generate_bank  # noqa: E402
from genesis_core.types import DEFAULT_DEGREE_WEIGHTS, DEFAULT_SCALE  # noqa: E402


def decode(symbols):
    d = bp.Decoder()
    for key, vel in symbols:
        d.feed(key, vel)
    return d


def test_generated_4_bar_bank_roundtrips():
    bank = list(generate_bank(DEFAULT_SCALE, DEFAULT_DEGREE_WEIGHTS, 42, phrase_bars=4))
    assert len(bank) == bp.MAX_CELLS
    d = decode(bp.encode(bank, gen=7))
    assert d.result == [(bp.ST_ACCEPT, 7)]
    assert d.cells == bank


def test_symbol_budget_and_ranges():
    symbols = bp.encode([127] * bp.MAX_CELLS, gen=127)
    assert len(symbols) == bp.MAX_CELLS + 7
    assert all(0 <= k <= 127 and 1 <= v <= 127 for k, v in symbols)
    assert bp.checksum([127] * bp.MAX_CELLS, 127) < 1 << 21


@pytest.mark.parametrize("cell", [0, 1, 700, bp.MAX_CELLS - 1])
def test_single_corrupt_cell_is_refused(cell):
    assert decode(bp.encode([67] * bp.MAX_CELLS, gen=1, corrupt_cell=cell)).result == [(bp.ST_BAD_CHECKSUM, 1)]


def test_drop_duplicate_and_swap_are_refused():
    rng = random.Random(5)
    bank = [rng.randrange(48, 84) for _ in range(500)]
    frame = bp.encode(bank, gen=3)
    for broken in (frame[:100] + frame[101:], frame[:100] + [frame[100]] + frame[100:],
                   frame[:100] + [frame[101], frame[100]] + frame[102:]):
        assert decode(broken).result[0][0] != bp.ST_ACCEPT


def test_latest_begin_wins_and_stray_commit_is_reported():
    a, b = bp.encode([60] * 10, gen=1), bp.encode([62] * 10, gen=2)
    d = decode(a[:5] + b + [(9, bp.OP_COMMIT)])
    assert d.result == [(bp.ST_ACCEPT, 2), (bp.ST_BAD_FRAME, 9)]


def test_invalid_inputs_rejected_by_encoder():
    with pytest.raises(ValueError):
        bp.encode([], gen=0)
    with pytest.raises(ValueError):
        bp.encode([60] * (bp.MAX_CELLS + 1), gen=0)
    with pytest.raises(ValueError):
        bp.encode([128], gen=0)
    with pytest.raises(ValueError):
        bp.encode([60], gen=128)
