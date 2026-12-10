"""Fake GENESIS Bridge (simulated, NOT Bitwig) for host-delivery tests.

Speaks the v2 wire protocol of docs/bridge.md on an ephemeral loopback port
(never 58017): length-prefixed requests, newline-delimited JSON replies,
token hello. Each slot feeds a ``bank_protocol.Decoder`` (the reference model
of the device decoder), so tests can assert what the device would accept.
"""
from __future__ import annotations

import json
import socket
import struct
import threading
import time
from typing import Dict, List, Optional

from genesis_service import bridge_protocol as bpr
from genesis_service.delivery import bank_protocol as bp


class FakeBridge:
    def __init__(self, token: str, *, slots_ready=(1, 2, 3, 4)):
        self.token = token
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.lock = threading.Lock()
        self.connections = 0
        self.ops: List[tuple] = []               # (conn, op, authenticated)
        self.decoders: Dict[int, bp.Decoder] = {k: bp.Decoder() for k in range(1, 5)}
        self.symbols: Dict[int, list] = {k: [] for k in range(1, 5)}
        self.params: List[tuple] = []            # (slot, at_next_bar, [(id, v)])
        self.cleared: List[int] = []
        self.ready = set(slots_ready)
        self.playing = True
        self.beat = 0.0
        self.beat_step = 0.25                    # advanced on every status request
        self.bar_beats = 4.0
        self.revert_edges = {k: 0 for k in range(1, 5)}
        self.presses = {k: [0, 0, 0] for k in range(1, 5)}   # rhythm, melody, composition edges
        self.track_index = {k: k - 1 for k in range(1, 5)}  # bank index of each slot's track
        self.values = {k: {} for k in range(1, 5)}            # device values (normalized)
        self.drop_after_notes: Optional[int] = None   # close the connection after this many N (once)
        self.note_delay = 0.0
        self.on_note_message = None              # callback(slot) after each N
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def close(self):
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass

    # -- helpers for tests --------------------------------------------------------------
    def results(self, slot: int):
        return list(self.decoders[slot].result)

    def op_names(self):
        return [o for _, o, _ in self.ops]

    # -- server ---------------------------------------------------------------------------
    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with self.lock:
                self.connections += 1
                cid = self.connections
            threading.Thread(target=self._client, args=(conn, cid), daemon=True).start()

    def _recv_exact(self, conn, n):
        buf = b""
        while len(buf) < n:
            more = conn.recv(n - len(buf))
            if not more:
                raise ConnectionError
            buf += more
        return buf

    def _reply(self, conn, seq, op, ok=True, **extra):
        body = {"seq": seq, "op": op, "ok": ok, **extra}
        conn.sendall(json.dumps(body).encode() + b"\n")

    def _client(self, conn, cid):
        auth = False
        notes_seen = 0
        try:
            while True:
                size = struct.unpack(">I", self._recv_exact(conn, 4))[0]
                data = self._recv_exact(conn, size)
                op, seq = chr(data[0]), struct.unpack(">H", data[1:3])[0]
                body = data[3:]
                with self.lock:
                    self.ops.append((cid, op, auth))
                if not auth:
                    text = body.decode("ascii", "replace")
                    if op == "H" and text == f"{bpr.HELLO_MAGIC} {self.token}":
                        auth = True
                        self._reply(conn, seq, "H", proto=2, slots=4, testOps=False)
                        continue
                    self._reply(conn, seq, op, ok=False, error="auth_failed")
                    conn.close()
                    return
                if op == "Q":
                    with self.lock:
                        if self.playing:
                            self.beat += self.beat_step
                        slots = [{"slot": k, "track": f"T{k}", "ready": k in self.ready,
                                  "trackIndex": self.track_index[k] if k in self.ready else -1,
                                  "problem": None if k in self.ready else "slot_unbound", "devices": 1,
                                  "deferred": 0, "revertEdges": self.revert_edges[k], "paramIds": 9,
                                  **({"presses": list(self.presses[k]), "values": dict(self.values[k])}
                                     if k in self.ready else {})}
                                 for k in range(1, 5)]
                        st = dict(proto=2, playing=self.playing, beat=self.beat, barBeats=self.bar_beats,
                                  testOps=False, symbols=0, rejected=0, slots=slots)
                    self._reply(conn, seq, "Q", **st)
                elif op == "N":
                    slot = body[0]
                    pairs = [(body[i], body[i + 1]) for i in range(1, len(body), 2)]
                    if self.note_delay:
                        time.sleep(self.note_delay)
                    with self.lock:
                        for key, vel in pairs:
                            self.decoders[slot].feed(key, vel)
                            self.symbols[slot].append((key, vel))
                    notes_seen += 1
                    self._reply(conn, seq, "N", symbols=len(pairs))
                    if self.on_note_message:
                        self.on_note_message(slot)
                    if self.drop_after_notes is not None and notes_seen >= self.drop_after_notes:
                        self.drop_after_notes = None
                        conn.close()
                        return
                elif op == "P":
                    slot, flags, count = body[0], body[1], body[2]
                    i, writes = 3, []
                    for _ in range(count):
                        v = struct.unpack(">d", body[i:i + 8])[0]
                        n = body[i + 8]
                        writes.append((body[i + 9:i + 9 + n].decode(), v))
                        i += 9 + n
                    with self.lock:
                        self.params.append((slot, bool(flags & 1), writes))
                    self._reply(conn, seq, "P", writes=count, deferred=bool(flags & 1))
                elif op == "C":
                    with self.lock:
                        self.cleared.append(body[0])
                    self._reply(conn, seq, "C")
                else:
                    self._reply(conn, seq, op, ok=False, error="unknown_op")
        except (ConnectionError, OSError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass
