"""GENESIS Bridge wire protocol v2 (client side). Spec: docs/bridge.md.

Pure functions, no I/O. The Java side is
host/extension/genesis-bridge/src/genesis/bridge/BridgeProtocol.java; both are
checked against each other by tests/unit/test_bridge_protocol.py (Python) and
host/extension/offline_check.py (real extension classes, simulated host).

Transport facts (host-verified, docs/host-matrix.md §6.5):
* client -> bridge: every message is a 4-byte big-endian length + payload
  (Bitwig RemoteSocket framing);
* bridge -> client: ``RemoteConnection.send`` bytes arrive WITHOUT a length
  prefix, so every reply is one UTF-8 JSON object terminated by ``\\n``;
* bytes sent within ~500 ms of connect can be lost: wait before the hello.

Payload: ``op (1 byte) | seq (u16 BE) | body``.

====  ===========================================================  ==============
op    body                                                         notes
====  ===========================================================  ==============
H     ASCII ``GENESIS-BRIDGE-2 <token>``                            must be first
Q     (empty)                                                      status
N     slot u8, then (key, velocity) byte pairs, 1..256 pairs       bank symbols
P     slot u8, flags u8 (bit0 = at next bar), count u8 (1..16),    param writes
      count x (value f64 BE, idLen u8, id ASCII)
C     slot u8                                                      drop deferred P
T     test-only transport ops (bridge preference, default off)     never used here
====  ===========================================================  ==============
"""
from __future__ import annotations

import json
import math
import re
import struct
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

HELLO_MAGIC = "GENESIS-BRIDGE-2"
PROTOCOL_VERSION = 2
DEFAULT_PORT = 58017
CONNECT_WAIT_S = 0.5            # host 2026-12-10: earlier bytes are lost
MAX_MESSAGE_BYTES = 1024
MAX_PAIRS_PER_MESSAGE = 256
MAX_PARAMS_PER_MESSAGE = 16
MAX_SLOTS = 4
MAX_REPLY_BYTES = 16384
FLAG_AT_NEXT_BAR = 0x01
PARAM_ID_RE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,3}")
MAX_PARAM_ID = 64


class ProtocolError(ValueError):
    pass


def frame(payload: bytes) -> bytes:
    if not 1 <= len(payload) <= MAX_MESSAGE_BYTES:
        raise ProtocolError(f"payload must be 1..{MAX_MESSAGE_BYTES} bytes")
    return struct.pack(">I", len(payload)) + payload


def _head(op: str, seq: int) -> bytes:
    if not 0 <= seq <= 0xFFFF:
        raise ProtocolError("seq must be 0..65535")
    return op.encode("ascii") + struct.pack(">H", seq)


def _slot(slot: int) -> bytes:
    if not 1 <= slot <= MAX_SLOTS:
        raise ProtocolError(f"slot must be 1..{MAX_SLOTS}")
    return bytes([slot])


def hello(seq: int, token: str) -> bytes:
    if not token or not re.fullmatch(r"[A-Za-z0-9_\-]{16,128}", token):
        raise ProtocolError("token must be 16..128 url-safe characters")
    return _head("H", seq) + f"{HELLO_MAGIC} {token}".encode("ascii")


def status(seq: int) -> bytes:
    return _head("Q", seq)


def notes(seq: int, slot: int, pairs: Sequence[Tuple[int, int]]) -> bytes:
    if not 1 <= len(pairs) <= MAX_PAIRS_PER_MESSAGE:
        raise ProtocolError(f"1..{MAX_PAIRS_PER_MESSAGE} pairs per message")
    body = bytearray()
    for key, vel in pairs:
        if not (0 <= key <= 127 and 1 <= vel <= 127):
            raise ProtocolError("key 0..127, velocity 1..127")
        body += bytes((key, vel))
    return _head("N", seq) + _slot(slot) + bytes(body)


def check_param_id(pid: str) -> str:
    if not isinstance(pid, str) or len(pid) > MAX_PARAM_ID or not PARAM_ID_RE.fullmatch(pid):
        raise ProtocolError(f"invalid stable parameter id {pid!r}")
    return pid


def params(seq: int, slot: int, writes: Sequence[Tuple[str, float]], *, at_next_bar: bool) -> bytes:
    if not 1 <= len(writes) <= MAX_PARAMS_PER_MESSAGE:
        raise ProtocolError(f"1..{MAX_PARAMS_PER_MESSAGE} writes per message")
    body = bytearray(_slot(slot))
    body += bytes((FLAG_AT_NEXT_BAR if at_next_bar else 0, len(writes)))
    for pid, value in writes:
        check_param_id(pid)
        v = float(value)
        if not (math.isfinite(v) and 0.0 <= v <= 1.0):
            raise ProtocolError("normalized value must be finite 0..1")
        raw = pid.encode("ascii")
        body += struct.pack(">d", v) + bytes((len(raw),)) + raw
    out = _head("P", seq) + bytes(body)
    if len(out) > MAX_MESSAGE_BYTES:
        raise ProtocolError("message too large")
    return out


def clear_deferred(seq: int, slot: int) -> bytes:
    return _head("C", seq) + _slot(slot)


def chunk_pairs(pairs: Sequence[Tuple[int, int]], size: int = 64) -> Iterable[Sequence[Tuple[int, int]]]:
    if not 1 <= size <= MAX_PAIRS_PER_MESSAGE:
        raise ProtocolError("bad chunk size")
    for i in range(0, len(pairs), size):
        yield pairs[i:i + size]


class ReplyReader:
    """Splits the bridge's unframed byte stream into JSON replies (one per line)."""

    def __init__(self) -> None:
        self._buf = b""

    def feed(self, data: bytes) -> List[Dict[str, Any]]:
        self._buf += data
        out: List[Dict[str, Any]] = []
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            if not line.strip():
                continue
            try:
                obj = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise ProtocolError("malformed bridge reply") from exc
            if not isinstance(obj, dict):
                raise ProtocolError("bridge reply is not an object")
            out.append(obj)
        if len(self._buf) > MAX_REPLY_BYTES:
            raise ProtocolError("bridge reply too long")
        return out


# -- snapshot -> parameter writes (spec §2.1, inverse of the device's conversions) ----------
DIVISIONS_TICKS = (120, 160, 240, 320, 480, 960, 1920)   # enum order of rhythm.division
RHYTHM_PARAM_IDS = ("rhythm.density", "rhythm.steps", "rhythm.rotation", "rhythm.division",
                    "lane.bass.activity", "lane.pad.activity", "lane.counter.activity")


def snapshot_param_writes(snapshot: Mapping[str, Any], kind: str) -> List[Tuple[str, float]]:
    """Normalized Remote Control values that reproduce the snapshot's rhythm domain.

    * melody: none (New Melody preserves rhythm/activity overrides, spec §2.4);
    * rhythm / composition: the seven rhythm/activity parameters (AI Rhythm and New
      Composition release ordinary overrides on commit). ``generation.variation`` is
      never written (never AI-controlled).
    Each value round-trips through the §2.1 device conversion exactly.
    """
    if kind == "melody":
        return []
    if kind not in ("rhythm", "composition"):
        raise ProtocolError(f"unknown kind {kind!r}")
    r = snapshot["rhythm"]
    steps, pulses, rotation = int(r["steps"]), int(r["pulses"]), int(r["rotation"])
    if not 4 <= steps <= 32 or not 0 <= pulses <= steps or not 0 <= rotation < steps:
        raise ProtocolError("rhythm out of range")
    division = int(r["divisionTicks"])
    if division not in DIVISIONS_TICKS:
        raise ProtocolError("unsupported division")
    gates = r["laneGates"]
    writes = [
        ("rhythm.density", pulses / steps),
        ("rhythm.steps", (steps - 4) / 28.0),
        ("rhythm.rotation", rotation / (steps - 1)),
        ("rhythm.division", DIVISIONS_TICKS.index(division) / (len(DIVISIONS_TICKS) - 1)),
        ("lane.bass.activity", float(gates["bass"]["activity"])),
        ("lane.pad.activity", float(gates["pad"]["activity"])),
        ("lane.counter.activity", float(gates["counter"]["activity"])),
    ]
    for pid, v in writes:
        if not (math.isfinite(v) and 0.0 <= v <= 1.0):
            raise ProtocolError(f"{pid} out of range")
    return writes


def device_values(writes: Sequence[Tuple[str, float]]) -> Dict[str, int]:
    """Forward §2.1 conversions (what the device will compute), for round-trip tests."""
    w = dict(writes)
    steps = 4 + math.floor(28 * w["rhythm.steps"] + 0.5)
    return {
        "steps": steps,
        "pulses": math.floor(w["rhythm.density"] * steps + 0.5),
        "rotation": math.floor(w["rhythm.rotation"] * (steps - 1) + 0.5),
        "divisionTicks": DIVISIONS_TICKS[math.floor(w["rhythm.division"] * 6 + 0.5)],
    }
