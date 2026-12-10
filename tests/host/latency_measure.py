"""T26 / T30 lane timing: per-port note-on offsets between lanes, from a capture.

Offline only (reads JSONL from midi_monitor.py, transport_probe.py or soak.py; opens
nothing). Two measurements:

1. **Relative (always).** For every port, each note-on is paired with the nearest
   note-on of the reference port within ``--window-ms``; the offset distribution
   (median, mean, stdev, p5/p95, min/max) is that port's timing relative to the
   reference lane. This is what T30 needs: an offset of -100/0/+50 ms on three lanes
   must show up as exactly that difference. Pairing assumes lanes share onsets
   (GENESIS lanes derive from one master pulse); keep ``--window-ms`` below half the
   pulse spacing (1/16 at 120 BPM = 125 ms) and above the largest expected offset.
2. **Grid (only with transport position records).** Each onset's distance to the
   nearest ``--grid`` line, using beat positions interpolated between bridge polls.
   Poll spacing (~50 ms) limits this to roughly +-10 ms: coarse, for sanity only.

Everything measured here includes loopMIDI, the Windows MIDI stack and Python polling;
it is NOT the device's internal sample accuracy (T26 internal = offline bounce analysis).

    .venv\\Scripts\\python tests\\host\\latency_measure.py capture.jsonl
    .venv\\Scripts\\python tests\\host\\latency_measure.py capture.jsonl --ref "GENESIS Melody" \\
        --expect "GENESIS Bass=-100" --expect "GENESIS Pad=50" --tolerance-ms 3

Exit code 0 = all --expect checks pass (or none given), 1 = an expectation failed or
could not be measured, 2 = unreadable input.
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import statistics
import sys

from note_audit import NS_PER_MS, NoteMsg, PosMsg, load_capture


def stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0}
    v = sorted(values)

    def pct(p: float) -> float:
        if len(v) == 1:
            return v[0]
        x = p * (len(v) - 1)
        lo = math.floor(x)
        hi = min(lo + 1, len(v) - 1)
        return v[lo] + (v[hi] - v[lo]) * (x - lo)

    return {"n": len(v), "median": round(statistics.median(v), 3), "mean": round(statistics.fmean(v), 3),
            "stdev": round(statistics.pstdev(v), 3), "p5": round(pct(0.05), 3), "p95": round(pct(0.95), 3),
            "min": round(v[0], 3), "max": round(v[-1], 3)}


def onsets_by_port(events, channels=None) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for e in events:
        if isinstance(e, NoteMsg) and e.on and (channels is None or e.channel in channels):
            out.setdefault(e.port, []).append(e.t_ns)
    for v in out.values():
        v.sort()
    return out


def pair_offsets(ref: list[int], other: list[int], window_ms: float) -> tuple[list[float], int]:
    """Offset (ms, other - ref) of each ``other`` onset to its nearest ``ref`` onset.

    Returns (offsets, unmatched_count). Several simultaneous onsets on one port (chords)
    each pair with the same reference onset.
    """
    offs: list[float] = []
    unmatched = 0
    win = window_ms * NS_PER_MS
    for t in other:
        i = bisect.bisect_left(ref, t)
        best = None
        for j in (i - 1, i):
            if 0 <= j < len(ref):
                d = t - ref[j]
                if best is None or abs(d) < abs(best):
                    best = d
        if best is not None and abs(best) <= win:
            offs.append(best / NS_PER_MS)
        else:
            unmatched += 1
    return offs, unmatched


class Timeline:
    """Transport positions with O(log n) beat lookup by capture time."""

    def __init__(self, pos: list[PosMsg]):
        self.pos = pos
        self.times = [p.t_ns for p in pos]

    def beat_at(self, t: int):
        """Interpolated beat at time t while playing; None when stopped/unknown or across a jump."""
        i = bisect.bisect_right(self.times, t)
        if i == 0 or i >= len(self.pos):
            return None
        a, b = self.pos[i - 1], self.pos[i]
        if not (a.playing and b.playing) or b.beat < a.beat or b.beat - a.beat > 1.0:
            return None
        return a.beat + (t - a.t_ns) / max(1, b.t_ns - a.t_ns) * (b.beat - a.beat)


def tempo_bpm(pos: list[PosMsg]):
    """Median tempo from consecutive playing position samples (None if unavailable)."""
    rates = []
    for a, b in zip(pos, pos[1:]):
        if a.playing and b.playing and b.t_ns > a.t_ns and 0 < b.beat - a.beat <= 1.0:
            rates.append((b.beat - a.beat) / ((b.t_ns - a.t_ns) / 1e9) * 60.0)
    return statistics.median(rates) if rates else None


def grid_offsets(onsets: list[int], pos: list[PosMsg], grid_beats: float) -> list[float]:
    bpm = tempo_bpm(pos)
    if not bpm:
        return []
    ms_per_beat = 60000.0 / bpm
    out = []
    tl = Timeline(pos)
    for t in onsets:
        b = tl.beat_at(t)
        if b is None:
            continue
        frac = b / grid_beats - round(b / grid_beats)
        out.append(frac * grid_beats * ms_per_beat)
    return out


def parse_expect(items) -> dict[str, float]:
    out = {}
    for item in items or []:
        port, sep, val = item.rpartition("=")
        if not sep or not port:
            raise ValueError(f"--expect wants PORT=MS, got {item!r}")
        out[port] = float(val)
    return out


def _match_port(name: str, ports) -> str | None:
    """Exact name, else unique prefix match ('GENESIS Pad' -> 'GENESIS Pad 2')."""
    if name in ports:
        return name
    hits = [p for p in ports if p.startswith(name + " ")]
    return hits[0] if len(hits) == 1 else None


def measure(events, *, ref: str | None = None, window_ms: float = 60.0, grid_beats: float = 0.25,
            channels=None, expect: dict[str, float] | None = None, tolerance_ms: float = 3.0) -> dict:
    """Pure analysis: returns the report dict (see module docstring)."""
    by_port = onsets_by_port(events, channels)
    pos = [e for e in events if isinstance(e, PosMsg)]
    rep: dict = {"test": "T26/T30 lane timing (offline, includes MIDI stack latency)",
                 "params": {"window_ms": window_ms, "grid_beats": grid_beats,
                            "channels": sorted(channels) if channels else "all"},
                 "ports": {}, "expectations": [], "ok": True}
    if not by_port:
        rep["error"] = "no note-ons in capture"
        rep["ok"] = not expect
        return rep
    ref_port = _match_port(ref, by_port) if ref else max(sorted(by_port), key=lambda p: len(by_port[p]))
    if ref_port is None:
        rep["error"] = f"reference port {ref!r} not in capture"
        rep["ok"] = False
        return rep
    rep["reference"] = ref_port
    bpm = tempo_bpm(pos) if pos else None
    rep["tempo_bpm"] = round(bpm, 3) if bpm else None
    for port in sorted(by_port):
        offs, unmatched = pair_offsets(by_port[ref_port], by_port[port], window_ms)
        entry = {"note_ons": len(by_port[port]), "unmatched": unmatched, "relative_ms": stats(offs)}
        if pos:
            entry["grid_ms"] = stats(grid_offsets(by_port[port], pos, grid_beats))
        rep["ports"][port] = entry
    for want, exp_ms in (expect or {}).items():
        port = _match_port(want, rep["ports"])
        if port is None:
            rep["expectations"].append({"port": want, "expected_ms": exp_ms, "measured_ms": None, "pass": False})
            rep["ok"] = False
            continue
        med = rep["ports"][port]["relative_ms"].get("median")
        ok = med is not None and abs(med - exp_ms) <= tolerance_ms
        rep["expectations"].append({"port": port, "expected_ms": exp_ms, "measured_ms": med,
                                    "tolerance_ms": tolerance_ms, "pass": ok})
        rep["ok"] = rep["ok"] and ok
    return rep


def format_report(rep: dict) -> str:
    if "error" in rep:
        return "error: " + rep["error"]
    lines = [f"reference: {rep['reference']}   tempo: {rep['tempo_bpm'] or 'n/a (no transport records)'}",
             f"{'port':22s} {'ons':>5s} {'unm':>4s} {'median':>8s} {'p5':>8s} {'p95':>8s} {'stdev':>7s}  grid median/p95"]
    for port, e in rep["ports"].items():
        r = e["relative_ms"]
        g = e.get("grid_ms", {})
        grid = f"{g['median']:.2f}/{g['p95']:.2f}" if g.get("n") else "-"
        if r.get("n"):
            lines.append(f"{port:22s} {e['note_ons']:5d} {e['unmatched']:4d} {r['median']:8.2f} {r['p5']:8.2f} "
                         f"{r['p95']:8.2f} {r['stdev']:7.2f}  {grid}")
        else:
            lines.append(f"{port:22s} {e['note_ons']:5d} {e['unmatched']:4d} {'(no pairs)':>8s}")
    for x in rep["expectations"]:
        lines.append(f"expect {x['port']} = {x['expected_ms']} ms: measured {x['measured_ms']} -> "
                     f"{'ok' if x['pass'] else 'FAIL'}")
    lines.append("offsets in ms, port minus reference; includes loopMIDI/MME/polling jitter")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("capture")
    ap.add_argument("--ref", help="reference port (default: port with most note-ons)")
    ap.add_argument("--window-ms", type=float, default=60.0, help="max pairing distance (default 60)")
    ap.add_argument("--grid", type=float, default=0.25, help="grid in beats for grid offsets (default 0.25 = 1/16)")
    ap.add_argument("--channel", type=int, action="append", help="only these MIDI channels (1-based, repeatable)")
    ap.add_argument("--expect", action="append", help="PORT=MS expected median offset vs reference (T30)")
    ap.add_argument("--tolerance-ms", type=float, default=3.0)
    ap.add_argument("--json", help="write the full report here")
    a = ap.parse_args(argv)
    try:
        events = load_capture(a.capture)
        expect = parse_expect(a.expect)
    except (OSError, ValueError, KeyError) as exc:
        print(f"latency_measure: {exc}", file=sys.stderr)
        return 2
    rep = measure(events, ref=a.ref, window_ms=a.window_ms, grid_beats=a.grid,
                  channels=set(a.channel) if a.channel else None, expect=expect, tolerance_ms=a.tolerance_ms)
    rep["capture"] = a.capture
    print(format_report(rep))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=2)
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
