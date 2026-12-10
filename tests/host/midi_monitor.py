"""Four-lane MIDI monitor for real-host tests (T13, T15, T26, T30, spike C).

Listens on one or more MIDI input ports (e.g. loopMIDI ports fed by Bitwig)
and writes one JSON line per message with a high-resolution host timestamp.
Evidence only: this never sends MIDI.

    .venv\\Scripts\\python tests\\host\\midi_monitor.py --list
    .venv\\Scripts\\python tests\\host\\midi_monitor.py --port "GENESIS Monitor" --out evidence.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
import time


def main() -> int:
    import mido

    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="list input ports and exit")
    ap.add_argument("--port", action="append", default=[], help="input port name (repeatable)")
    ap.add_argument("--out", default="-", help="JSONL output file, '-' for stdout")
    ap.add_argument("--seconds", type=float, default=0, help="stop after N seconds (0 = until Ctrl+C)")
    a = ap.parse_args()

    if a.list or not a.port:
        for n in mido.get_input_names():
            print(n)
        return 0

    # Windows MME appends an index ("GENESIS Monitor 0"): accept exact or prefix match.
    names = mido.get_input_names()
    resolved = []
    for want in a.port:
        hits = [n for n in names if n == want] or [n for n in names if n.startswith(want + " ")]
        if len(hits) != 1:
            print(f"port {want!r}: expected one match in {names}", file=sys.stderr)
            return 2
        resolved.append(hits[0])
    a.port = resolved
    out = sys.stdout if a.out == "-" else open(a.out, "w", encoding="utf-8")
    ports = [mido.open_input(n) for n in a.port]
    t0 = time.perf_counter_ns()
    held: dict[tuple[str, int, int], int] = {}
    try:
        while not a.seconds or (time.perf_counter_ns() - t0) < a.seconds * 1e9:
            for name, p in zip(a.port, ports):
                for m in p.iter_pending():
                    rec = {"t_ns": time.perf_counter_ns() - t0, "port": name, "type": m.type}
                    if hasattr(m, "channel"):
                        rec["channel"] = m.channel + 1  # 1-based like the spec
                    if m.type in ("note_on", "note_off"):
                        rec.update(pitch=m.note, velocity=m.velocity)
                        key = (name, m.channel, m.note)
                        if m.type == "note_on" and m.velocity > 0:
                            held[key] = held.get(key, 0) + 1
                        else:
                            held[key] = max(0, held.get(key, 0) - 1)
                    out.write(json.dumps(rec) + "\n")
            time.sleep(0.0005)
    except KeyboardInterrupt:
        pass
    finally:
        stuck = {f"{k[0]}|ch{k[1] + 1}|{k[2]}": v for k, v in held.items() if v}
        out.write(json.dumps({"summary": True, "stuck_notes": stuck}) + "\n")
        out.flush()
        for p in ports:
            p.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
