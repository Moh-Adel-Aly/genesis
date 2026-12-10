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


# --- v2 additions (GENESIS device, host/nitro/genesis): META block and instance ids ---------
# The device decoder itself is checked against these encoders by host/nitro/genesis/test_dsp.py
# (exact 6.1.7 compiler IR, simulated). Covers the T07/T23 frame plumbing.

from genesis_core.starter import starter_snapshot  # noqa: E402
from genesis_core.types import Lane  # noqa: E402


def test_v1_wire_format_unchanged():
    assert bp.MAX_CELLS == 1536
    assert list(bp.STATUS_NAMES)[:5] == [bp.ST_ACCEPT, bp.ST_BAD_CHECKSUM, bp.ST_BAD_LENGTH,
                                         bp.ST_BAD_SEQUENCE, bp.ST_BAD_FRAME]
    cells = [60 + i % 12 for i in range(1536)]
    assert bp.encode_v2(cells, 5) == bp.encode(cells, 5)      # no META -> identical v1 frame
    assert bp.checksum_v2([], cells, 5) == bp.checksum(cells, 5)


def test_starter_snapshot_meta_frame_roundtrips_through_v2_decoder():
    snap = starter_snapshot(1)
    meta = bp.encode_meta(snap, kind=bp.KIND_RHYTHM, token=9, instance=1234)
    assert len(meta) == bp.META_LEN and all(0 <= v <= 127 for v in meta)
    assert meta[:6] == [1, bp.KIND_RHYTHM, 9, 1234 & 127, 1234 >> 7, 0]
    symbols = bp.encode_snapshot(snap, 4, kind=bp.KIND_RHYTHM, token=9, instance=1234)
    assert all(0 <= k <= 127 and 1 <= v <= 127 for k, v in symbols)
    d = bp.Decoder(v2=True)
    for key, vel in symbols:
        d.feed(key, vel)
    assert d.result == [(bp.ST_ACCEPT, 4)]
    assert d.meta == meta and tuple(d.cells) == snap.pitch.bank
    # the bank spike (v1) refuses a v2 frame and never swaps
    assert decode(symbols).result == [(bp.ST_BAD_FRAME, 4)]


def test_v2_corruption_and_sequence_errors_are_refused():
    snap = starter_snapshot(1)
    meta = bp.encode_meta(snap)
    cells = list(snap.pitch.bank)
    for symbols, code in (
        (bp.encode_v2(cells, 2, meta, corrupt_meta=300), bp.ST_BAD_CHECKSUM),
        (bp.encode_v2(cells, 2, meta, corrupt_cell=17), bp.ST_BAD_CHECKSUM),
    ):
        d = bp.Decoder(v2=True)
        for key, vel in symbols:
            d.feed(key, vel)
        assert d.result == [(code, 2)]
    frame = bp.encode_v2(cells, 2, meta)
    dropped = frame[:3 + 100] + frame[3 + 101:]          # one META symbol lost
    d = bp.Decoder(v2=True)
    for key, vel in dropped:
        d.feed(key, vel)
    assert d.result[0][0] != bp.ST_ACCEPT


def test_meta_layout_fields_and_limits():
    snap = starter_snapshot(1)
    meta = bp.encode_meta(snap)
    assert meta[6] == 4 and meta[8] == 7 and meta[9:16] == [0, 2, 3, 5, 7, 8, 10]
    assert [meta[40 + 9 * i + 4] for i in range(4)] == [1, 2, 3, 4]     # channels by LANE_INDEX
    assert meta[76:80] == [16, 7, 0, 2]
    counter = 284 + 81 * 3
    assert meta[counter + 36] == 2 and meta[counter + 37:counter + 39] == [71, 76]   # "7", "12"
    lanes = sum(1 for spec in bp.META_FIELDS if spec[0].startswith("lane_"))
    assert lanes == 3 and bp.META_FIELDS[-1][1] + bp.META_FIELDS[-1][2] == bp.META_LEN
    from dataclasses import replace
    rule = snap.pitch.lane_rules[Lane.COUNTER]
    too_many = replace(rule, transform_probs=(("7", 0.1),) * 5)
    with pytest.raises(ValueError):
        bp.encode_meta(replace(snap, pitch=replace(snap.pitch, lane_rules={
            **snap.pitch.lane_rules, Lane.COUNTER: too_many})))


def test_probabilities_are_exact_dyadic():
    meta = [0] * 20
    for x in (0.65, 1 / 3, 0.0, 1.0, 5e-300, float("nan"), -2.0, 7.0):
        bp._put_prob(meta, 0, x)
        num = sum(meta[i] << (7 * i) for i in range(8))
        exp = meta[8] + (meta[9] << 7)
        want = 0.0 if x != x or x <= 0 else min(x, 1.0)
        assert num * 2.0 ** -exp == want if exp < 1000 else num / (1 << exp) == want


def test_instance_id_ops():
    lo, mid = 1234 & 127, 1234 >> 7
    assert bp.encode_set_id(1234) == [(lo, bp.OP_ID0), (mid, bp.OP_ID1), (0, bp.OP_ID2),
                                      ((lo + mid) & 127, bp.OP_SET_ID)]
    assert bp.decode_instance([(1234 & 127) + 1, (1234 >> 7) + 1, 1]) == 1234
    for bad in (0, 127, 1 << 21):
        with pytest.raises(ValueError):
            bp.encode_set_id(bad)
    # ID ops inside a frame break the frame (v1 and v2 decoders alike)
    frame = bp.encode([60] * 4, 1)
    broken = frame[:4] + [(1, bp.OP_ID0)] + frame[4:]
    assert decode(broken).result == [(bp.ST_BAD_FRAME, 1)]
