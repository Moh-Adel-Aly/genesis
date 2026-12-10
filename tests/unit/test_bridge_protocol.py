"""GENESIS Bridge wire protocol v2, client side (simulated). Supports T07, T23, T27.

The Java side is checked against the same encoder by host/extension/offline_check_bridge.py.
"""
import json
import math
import struct

import pytest
from hypothesis import given, strategies as st

from genesis_service import bridge_protocol as bpr

TOKEN = "Ab_-" * 11


def test_frame_is_length_prefixed_and_bounded():
    assert bpr.frame(b"Q\x00\x01") == b"\x00\x00\x00\x03Q\x00\x01"
    with pytest.raises(bpr.ProtocolError):
        bpr.frame(b"")
    with pytest.raises(bpr.ProtocolError):
        bpr.frame(b"x" * (bpr.MAX_MESSAGE_BYTES + 1))


def test_hello_layout_and_token_validation():
    m = bpr.hello(7, TOKEN)
    assert m[:3] == b"H\x00\x07" and m[3:].decode() == f"GENESIS-BRIDGE-2 {TOKEN}"
    for bad in ("", "short", "has space" * 3, "x" * 200, "ü" * 20):
        with pytest.raises(bpr.ProtocolError):
            bpr.hello(1, bad)


def test_notes_validation():
    assert bpr.notes(1, 2, [(60, 1), (127, 127)]) == b"N\x00\x01\x02" + bytes([60, 1, 127, 127])
    for pairs in ([], [(60, 0)], [(128, 1)], [(60, 128)], [(1, 1)] * 257):
        with pytest.raises(bpr.ProtocolError):
            bpr.notes(1, 1, pairs)
    for slot in (0, 5):
        with pytest.raises(bpr.ProtocolError):
            bpr.notes(1, slot, [(60, 1)])


def test_params_encoding_and_validation():
    m = bpr.params(3, 1, [("rhythm.density", 0.25)], at_next_bar=True)
    assert m[:6] == b"P\x00\x03\x01\x01\x01"
    assert struct.unpack(">d", m[6:14])[0] == 0.25 and m[14] == len("rhythm.density")
    assert m[15:].decode() == "rhythm.density"
    for bad in ([("CONTENTS/rhythm.density", 0.1)], [("Rhythm.Density", 0.1)], [("density", 0.1)],
                [("rhythm.density", math.nan)], [("rhythm.density", 1.5)], [("a.b", -0.1)], [],
                [("rhythm.density", 0.1)] * 17):
        with pytest.raises(bpr.ProtocolError):
            bpr.params(1, 1, bad, at_next_bar=False)


def test_reply_reader_handles_split_and_joined_lines():
    r = bpr.ReplyReader()
    a = json.dumps({"seq": 1, "op": "Q", "ok": True}).encode() + b"\n"
    b = json.dumps({"seq": 2, "op": "N", "ok": True}).encode() + b"\n"
    joined = a + b
    assert r.feed(joined[:5]) == []
    out = r.feed(joined[5:])
    assert [x["seq"] for x in out] == [1, 2]
    with pytest.raises(bpr.ProtocolError):
        bpr.ReplyReader().feed(b"not json\n")
    with pytest.raises(bpr.ProtocolError):
        bpr.ReplyReader().feed(b"x" * (bpr.MAX_REPLY_BYTES + 1))


def _snap(steps, pulses, rotation, division, acts=(0.65, 0.35, 0.25)):
    gates = {lane: {"activity": a} for lane, a in zip(("bass", "pad", "counter"), acts)}
    return {"rhythm": {"steps": steps, "pulses": pulses, "rotation": rotation, "divisionTicks": division,
                       "laneGates": gates}}


@given(st.integers(4, 32).flatmap(lambda n: st.tuples(st.just(n), st.integers(0, n), st.integers(0, n - 1))),
       st.sampled_from(bpr.DIVISIONS_TICKS))
def test_param_writes_round_trip_through_spec_conversions(rhythm, division):
    """§2.1: the device's own conversion of each written value reproduces the snapshot exactly."""
    steps, pulses, rotation = rhythm
    writes = bpr.snapshot_param_writes(_snap(steps, pulses, rotation, division), "rhythm")
    got = bpr.device_values(writes)
    assert got == {"steps": steps, "pulses": pulses, "rotation": rotation, "divisionTicks": division}
    assert all(0.0 <= v <= 1.0 for _, v in writes)
    assert "generation.variation" not in dict(writes)            # never AI-controlled


def test_melody_writes_nothing_and_bad_rhythm_refused():
    assert bpr.snapshot_param_writes(_snap(16, 7, 0, 240), "melody") == []
    for bad in (_snap(16, 17, 0, 240), _snap(16, 7, 16, 240), _snap(16, 7, 0, 250), _snap(3, 1, 0, 240),
                _snap(16, 7, 0, 240, acts=(1.5, 0, 0))):
        with pytest.raises(bpr.ProtocolError):
            bpr.snapshot_param_writes(bad, "composition")
    with pytest.raises(bpr.ProtocolError):
        bpr.snapshot_param_writes(_snap(16, 7, 0, 240), "drums")
