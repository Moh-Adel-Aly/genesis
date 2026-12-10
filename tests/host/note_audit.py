"""T15 note-off audit: replay a MIDI capture and report note-state errors per port + channel.

Offline only. Reads a capture written by midi_monitor.py, transport_probe.py or
soak.py (JSONL) and never opens a MIDI port or a socket.

Reported per (port, channel):

* ``orphan_offs``    note-off (or note-on velocity 0) for a pitch that is not held.
                     On hardware an orphan off can kill a newer note of the same pitch.
* ``leading_offs``   note-off before the lane's first note-on: the note started before
                     the capture began. Informational, not a finding.
* ``duplicate_ons``  note-on for a pitch that is already held (retrigger without off).
* ``held_at_end``    notes still held when the capture ends, with their age. A note
                     started shortly before the end is usually just cut by the capture
                     window (host-matrix 6.4/6.7); it is a stuck note only if older than
                     ``--stuck-ms`` at the end of the capture.
* ``stuck_after_stop`` notes still held ``--stop-grace-ms`` after a transport stop
                     (only for captures with transport position records).

    .venv\\Scripts\\python tests\\host\\note_audit.py capture.jsonl
    .venv\\Scripts\\python tests\\host\\note_audit.py capture.jsonl --json report.json --stuck-ms 2000

Exit code 0 = no findings, 1 = findings, 2 = unreadable input.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from typing import Iterable, Iterator

NS_PER_MS = 1_000_000


@dataclass(frozen=True)
class NoteMsg:
    t_ns: int
    port: str
    channel: int  # 1-based
    pitch: int
    velocity: int
    on: bool  # note-on with velocity > 0


@dataclass(frozen=True)
class PosMsg:
    t_ns: int
    playing: bool
    beat: float


def normalize(rec: dict):
    """Map one JSONL record of any supported capture format to NoteMsg / PosMsg / None.

    midi_monitor.py: {"t_ns", "port", "type", "channel", "pitch", "velocity"} (+ summary line)
    transport_probe.py / soak.py: {"t", "kind": "midi"|"pos", ...}
    """
    if rec.get("summary"):
        return None
    t = rec.get("t", rec.get("t_ns"))
    if t is None:
        return None
    kind = rec.get("kind", "midi" if "type" in rec else None)
    if kind == "pos":
        return PosMsg(int(t), bool(rec["playing"]), float(rec["beat"]))
    if kind != "midi" or rec.get("type") not in ("note_on", "note_off"):
        return None
    vel = int(rec.get("velocity", 0))
    return NoteMsg(int(t), str(rec["port"]), int(rec["channel"]), int(rec["pitch"]), vel,
                   rec["type"] == "note_on" and vel > 0)


def read_capture(lines: Iterable[str]) -> list:
    """Parse JSONL lines into time-ordered NoteMsg/PosMsg records (stable for equal times)."""
    out = []
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"line {n}: not JSON ({exc})") from None
        msg = normalize(rec)
        if msg is not None:
            out.append(msg)
    out.sort(key=lambda m: m.t_ns)
    return out


def load_capture(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        return read_capture(f)


def notes_only(events: Iterable) -> Iterator[NoteMsg]:
    return (e for e in events if isinstance(e, NoteMsg))


def _key(port: str, channel: int) -> str:
    return f"{port}|ch{channel}"


def audit(events: list, *, stuck_ms: float = 1000.0, stop_grace_ms: float = 500.0) -> dict:
    """Replay ``events`` (from read_capture) and return the audit report (pure function)."""
    held: dict[tuple[str, int, int], list[int]] = {}  # (port, ch, pitch) -> on times
    lanes: dict[str, dict] = {}
    pending_stop: list[int] = []  # stop times whose grace check is still due
    stuck_after_stop: list[dict] = []
    playing = None
    end_t = events[-1].t_ns if events else 0

    def lane(port: str, ch: int) -> dict:
        return lanes.setdefault(_key(port, ch), {
            "port": port, "channel": ch, "note_ons": 0, "note_offs": 0,
            "orphan_offs": [], "leading_offs": [], "duplicate_ons": [], "held_at_end": [],
            "stuck_at_end": []})

    def check_stops(now: int) -> None:
        while pending_stop and now - pending_stop[0] >= stop_grace_ms * NS_PER_MS:
            t_stop = pending_stop.pop(0)
            for (port, ch, pitch), ons in held.items():
                for t_on in ons:
                    if t_on <= t_stop:
                        stuck_after_stop.append({"port": port, "channel": ch, "pitch": pitch,
                                                 "on_ms": t_on / NS_PER_MS, "stop_ms": t_stop / NS_PER_MS})

    for e in events:
        check_stops(e.t_ns)
        if isinstance(e, PosMsg):
            if playing and not e.playing:
                pending_stop.append(e.t_ns)
            elif e.playing:
                pending_stop.clear()  # transport restarted before the grace elapsed
            playing = e.playing
            continue
        lr = lane(e.port, e.channel)
        k = (e.port, e.channel, e.pitch)
        ons = held.setdefault(k, [])
        if e.on:
            lr["note_ons"] += 1
            if ons:
                lr["duplicate_ons"].append({"pitch": e.pitch, "t_ms": e.t_ns / NS_PER_MS})
            ons.append(e.t_ns)
        else:
            lr["note_offs"] += 1
            if ons:
                ons.pop(0)
            elif lr["note_ons"] == 0:
                # off before this lane's first on: the note began before the capture
                lr["leading_offs"].append({"pitch": e.pitch, "t_ms": e.t_ns / NS_PER_MS})
            else:
                lr["orphan_offs"].append({"pitch": e.pitch, "t_ms": e.t_ns / NS_PER_MS})
    if pending_stop and playing is False:
        # capture ended while stopped: only judge stops whose grace fits in the capture
        check_stops(end_t)

    for (port, ch, pitch), ons in held.items():
        for t_on in ons:
            age_ms = (end_t - t_on) / NS_PER_MS
            item = {"pitch": pitch, "on_ms": t_on / NS_PER_MS, "age_at_end_ms": round(age_ms, 3)}
            lane(port, ch)["held_at_end"].append(item)
            if age_ms >= stuck_ms:
                lane(port, ch)["stuck_at_end"].append(item)

    totals = {name: sum(len(v[name]) for v in lanes.values())
              for name in ("orphan_offs", "leading_offs", "duplicate_ons", "held_at_end", "stuck_at_end")}
    totals["stuck_after_stop"] = len(stuck_after_stop)
    totals["note_ons"] = sum(v["note_ons"] for v in lanes.values())
    totals["note_offs"] = sum(v["note_offs"] for v in lanes.values())
    findings = (totals["orphan_offs"] + totals["duplicate_ons"] + totals["stuck_at_end"]
                + totals["stuck_after_stop"])
    has_pos = any(isinstance(e, PosMsg) for e in events)
    return {
        "test": "T15 note audit (offline replay of a host capture)",
        "params": {"stuck_ms": stuck_ms, "stop_grace_ms": stop_grace_ms},
        "capture_ms": round((end_t - events[0].t_ns) / NS_PER_MS, 3) if events else 0.0,
        "transport_records": has_pos,
        "lanes": dict(sorted(lanes.items())),
        "stuck_after_stop": stuck_after_stop,
        "totals": totals,
        "clean": findings == 0,
    }


def format_report(rep: dict) -> str:
    lines = [f"capture {rep['capture_ms'] / 1000:.1f} s, transport records: "
             f"{'yes' if rep['transport_records'] else 'no (stop check unavailable)'}"]
    lines.append(f"{'port|channel':28s} {'ons':>6s} {'offs':>6s} {'orphan':>6s} {'dup':>5s} "
                 f"{'heldEnd':>7s} {'stuck':>5s}")
    for key, lr in rep["lanes"].items():
        lines.append(f"{key:28s} {lr['note_ons']:6d} {lr['note_offs']:6d} {len(lr['orphan_offs']):6d} "
                     f"{len(lr['duplicate_ons']):5d} {len(lr['held_at_end']):7d} {len(lr['stuck_at_end']):5d}")
    t = rep["totals"]
    if t["leading_offs"]:
        lines.append(f"leading offs (note began before capture, not a finding): {t['leading_offs']}")
    lines.append(f"stuck after stop: {t['stuck_after_stop']}")
    for key, lr in rep["lanes"].items():
        for item in lr["held_at_end"]:
            tag = "STUCK" if item in lr["stuck_at_end"] else "cut by capture end?"
            lines.append(f"  held at end {key} pitch {item['pitch']} age {item['age_at_end_ms']:.0f} ms ({tag})")
    lines.append("result: " + ("no findings" if rep["clean"] else "FINDINGS (see above)"))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("capture", help="JSONL capture (midi_monitor / transport_probe / soak)")
    ap.add_argument("--stuck-ms", type=float, default=1000.0,
                    help="a note held at capture end counts as stuck if older than this (default 1000)")
    ap.add_argument("--stop-grace-ms", type=float, default=500.0,
                    help="notes still held this long after a transport stop are stuck (default 500)")
    ap.add_argument("--json", help="also write the full report as JSON here")
    a = ap.parse_args(argv)
    try:
        events = load_capture(a.capture)
    except (OSError, ValueError, KeyError) as exc:
        print(f"note_audit: {exc}", file=sys.stderr)
        return 2
    rep = audit(events, stuck_ms=a.stuck_ms, stop_grace_ms=a.stop_grace_ms)
    rep["capture"] = a.capture
    print(format_report(rep))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=2)
    return 0 if rep["clean"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
