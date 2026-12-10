"""Host probe (Spike B stress): MIDI capture + Bitwig transport position on one clock.

Opens one or more MIDI input ports and a GENESIS Bank Bridge TCP connection, sends 'Q'
every --poll-ms and logs both to a JSONL file with the same perf_counter_ns clock:

  {"t": ns, "kind": "midi", "port", "type", "channel", "pitch", "velocity"}
  {"t": ns, "kind": "pos", "playing": bool, "beat": float}

`analyse()` maps every note-on to the transport beat (linear interpolation between
position samples while playing) so swaps can be checked against real bar lines even
after stop, seek or loop wrap. Run: transport_probe.py --port "GENESIS Pad" --seconds 30 --out f.jsonl
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import struct
import time

import mido

HELLO = b"HGENESIS-BANK-1"
STATUS = re.compile(rb"playing=(true|false) beat=(-?[0-9.E-]+)")


def frame(payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + payload


def capture(ports, seconds, out, host="127.0.0.1", tcp_port=58017, poll_ms=50):
    names = mido.get_input_names()
    ports = [next(n for n in names if n.startswith(want)) for want in ports]  # "GENESIS Pad 2"
    ins = [mido.open_input(n) for n in ports]
    s = socket.create_connection((host, tcp_port), timeout=3)
    time.sleep(0.5)  # receive callback must be installed first (host-matrix 6.5)
    s.sendall(frame(HELLO))
    s.setblocking(False)
    buf = b""
    t0 = time.perf_counter_ns()
    next_q = t0
    with open(out, "w", encoding="utf-8") as f:
        while time.perf_counter_ns() - t0 < seconds * 1e9:
            now = time.perf_counter_ns()
            if now >= next_q:
                s.sendall(frame(b"Q"))
                next_q = now + poll_ms * 1_000_000
            try:
                chunk = s.recv(65536)
                if chunk:
                    buf += chunk
            except BlockingIOError:
                pass
            t = time.perf_counter_ns()
            for m in STATUS.finditer(buf):
                f.write(json.dumps({"t": t, "kind": "pos", "playing": m.group(1) == b"true",
                                    "beat": float(m.group(2))}) + "\n")
            if STATUS.search(buf):
                buf = buf[[m.end() for m in STATUS.finditer(buf)][-1]:]
            for name, p in zip(ports, ins):
                for msg in p.iter_pending():
                    if msg.type in ("note_on", "note_off"):
                        f.write(json.dumps({"t": time.perf_counter_ns(), "kind": "midi", "port": name,
                                            "type": msg.type, "channel": msg.channel + 1,
                                            "pitch": msg.note, "velocity": msg.velocity}) + "\n")
            time.sleep(0.001)
    s.close()
    for p in ins:
        p.close()


def analyse(path, beats_per_bar=4.0):
    rows = [json.loads(line) for line in open(path, encoding="utf-8")]
    pos = [r for r in rows if r["kind"] == "pos"]
    notes = [r for r in rows if r["kind"] == "midi"]

    def beat_at(t):
        before = [p for p in pos if p["t"] <= t]
        after = [p for p in pos if p["t"] > t]
        if not before:
            return None, False
        a = before[-1]
        if not a["playing"]:
            return a["beat"], False
        if after and after[0]["playing"] and after[0]["beat"] >= a["beat"]:
            b = after[0]
            frac = (t - a["t"]) / max(1, b["t"] - a["t"])
            return a["beat"] + frac * (b["beat"] - a["beat"]), True
        return a["beat"], True

    held = {}
    events = []
    prev_pitch = None
    for r in notes:
        key = (r["port"], r["channel"], r["pitch"])
        on = r["type"] == "note_on" and r["velocity"] > 0
        held[key] = held.get(key, 0) + (1 if on else -1)
        if not on:
            continue
        beat, playing = beat_at(r["t"])
        if r["channel"] == 16:
            events.append(("status", r["port"], r["pitch"], r["velocity"], beat))
        elif r["pitch"] != prev_pitch:
            events.append(("pitch", r["port"], r["pitch"], None, beat))
            prev_pitch = r["pitch"]
    jumps = []
    for a, b in zip(pos, pos[1:]):
        if a["playing"] != b["playing"]:
            jumps.append(("play" if b["playing"] else "stop", b["beat"]))
        elif b["playing"] and (b["beat"] < a["beat"] - 0.01 or b["beat"] - a["beat"] > 1.0):
            jumps.append(("jump", a["beat"], b["beat"]))
    stuck = {k: v for k, v in held.items() if v > 0}
    return {"events": events, "transport": jumps, "stuck": stuck, "beats_per_bar": beats_per_bar}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", action="append", required=True)
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--out", required=True)
    ap.add_argument("--poll-ms", type=int, default=50)
    a = ap.parse_args()
    capture(a.port, a.seconds, a.out, poll_ms=a.poll_ms)
    res = analyse(a.out)
    bpb = res["beats_per_bar"]
    for kind, *rest in res["transport"]:
        print("transport", kind, *[f"bar {x / bpb:.3f}" for x in rest])
    for kind, port, pitch, vel, beat in res["events"]:
        where = "?" if beat is None else f"bar {beat / bpb:.3f}"
        label = f"status key {pitch} vel {vel}" if kind == "status" else f"pitch {pitch}"
        print(f"{port:14s} {label:24s} at {where}")
    print("stuck notes:", res["stuck"] or "none")


if __name__ == "__main__":
    main()
