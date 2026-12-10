"""``python -m genesis_service analyze <file>`` - analyze a song locally (docs/analysis.md).

Examples::

    python -m genesis_service analyze "C:\\Music\\track.mp3"            # readable summary
    python -m genesis_service analyze track.mp3 --json --out result.json
    python -m genesis_service analyze track.mp3 --full --midi notes.mid  # whole song + MIDI

Exit codes: 0 ok, 2 bad input (file type, size, unreadable, too short), 3 the ``analysis``
extra is not installed. Progress goes to stderr; with ``--progress-json`` each line is
``PROGRESS {"stage", "fraction", "message"}`` (the launcher reads these).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import features, mapping
from .model import SongAnalysis

RESULT_SCHEMA = "genesis-analysis-result/1"


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="genesis_service analyze",
                                description="Analyze a song locally and map it to GENESIS settings")
    p.add_argument("file", type=Path, help="audio file (wav, flac, ogg, mp3, aif)")
    length = p.add_mutually_exclusive_group()
    length.add_argument("--seconds", type=float, default=features.DEFAULT_MAX_SECONDS,
                        help=f"analyze at most this many seconds (default {features.DEFAULT_MAX_SECONDS:.0f}, "
                             "of the main part with a beat)")
    length.add_argument("--full", action="store_true", help="analyze the whole song (slower)")
    notes = p.add_mutually_exclusive_group()
    notes.add_argument("--notes", dest="notes", action="store_true", default=None,
                       help="transcribe notes with basic-pitch (default: on when installed)")
    notes.add_argument("--no-notes", dest="notes", action="store_false")
    p.add_argument("--tempo", type=float, default=None, metavar="BPM",
                   help="use this tempo instead of estimating it (e.g. one of the alternatives)")
    p.add_argument("--no-sections", dest="sections", action="store_false",
                   help="skip the whole-song section map (faster on very long files)")
    p.add_argument("--midi", type=Path, default=None, help="also write the detected notes as MIDI")
    p.add_argument("--groups", default=",".join(sorted(mapping.DEFAULT_GROUPS)),
                   help="groups to apply: " + ",".join(mapping.GROUP_NAMES))
    p.add_argument("--json", action="store_true", help="print the full result as JSON")
    p.add_argument("--out", type=Path, default=None, help="write the JSON result to this file")
    p.add_argument("--progress-json", action="store_true", help=argparse.SUPPRESS)
    return p.parse_args(argv)


def result_dict(a: SongAnalysis, groups) -> dict:
    items = mapping.plan(a, groups)
    return {"schema": RESULT_SCHEMA, "analysis": a.to_dict(),
            "plan": [i.to_dict() for i in items], "preset": mapping.preset(a),
            "deviceSettings": mapping.device_settings(a),
            "deviceSettingsConfidence": mapping.device_settings_confidence(a)}


def summary(a: SongAnalysis, groups) -> str:
    def c(x: float) -> str:
        return f"{x:.2f}"
    lines = [f"GENESIS song analysis: {a.file_name} ({a.analyzed_s:.0f} s of {a.duration_s:.0f} s)", ""]
    src = " (your choice)" if a.tempo.detail.get("source") == "chosen" else ""
    lines.append(f"  Tempo   {float(a.tempo.value):7.2f} bpm{src}  conf {c(a.tempo.confidence)}  "
                 "(Bitwig transport tempo; not a device setting)")
    alts = [x for x in a.tempo.detail.get("alternatives", []) if x.get("strength") is None
            or x["strength"] >= 0.5][:4]
    if alts:
        lines.append("          also plausible: " + "; ".join(f"{x['bpm']:.1f} ({x['why']})" for x in alts)
                     + "  -> rerun with --tempo BPM")
    lines.append(f"  Meter   {a.meter.value}/4          conf {c(a.meter.confidence)}")
    lines.append(f"  Key     {a.key.detail.get('label', a.key.value):<15} conf {c(a.key.confidence)}  "
                 f"scale conf {c(a.scale.confidence)} ({a.scale.detail.get('source', '')})")
    g = a.genre
    extra = f" ('{g.detail.get('customGenre')}', closest {g.detail.get('closest')})" if g.value == "Custom" else ""
    lines.append(f"  Genre   {g.value}{extra}  conf {c(g.confidence)}  (heuristic)")
    lines.append(f"  Phrase  {a.phrase.value} bars          conf {c(a.phrase.confidence)}")
    lines.append(f"  Rhythm  density {float(a.density.value):.2f}, grid {a.division.value}  "
                 f"conf {c(a.density.confidence)}/{c(a.division.confidence)}")
    lanes = ", ".join(f"{k} {float(v.value):.2f}" for k, v in a.lanes.items())
    lines.append(f"  Lanes   {lanes}")
    sec = a.sections or {}
    if sec.get("list"):
        from .sections import describe_time as dt
        an = sec.get("analyzed", {})
        lines.append(f"  Parts   {len(sec['list'])} section(s); analyzed {dt(an.get('start', 0))}-"
                     f"{dt(an.get('end', 0))} ({an.get('reason', '')})")
        for x in sec["list"]:
            bpm = f"{x['bpm']:6.1f} bpm" if x.get("bpm") and x.get("beat") else "  no beat "
            lines.append(f"          {dt(x['start']):>5}-{dt(x['end']):<5} {x['label']:<16} {bpm}  "
                         f"{x['keyLabel']:<20} {x['relLoudnessDb']:+5.1f} dB")
    if a.notes and "noteCount" in a.notes:
        n = a.notes
        lines.append(f"  Notes   {n['noteCount']} notes; melody {n.get('melody', {}).get('noteCount', 0)}, "
                     f"bass {n.get('bass', {}).get('noteCount', 0)}; key from notes "
                     f"{n.get('keyFromNotes', {}).get('label', '-')}")
    elif a.notes:
        lines.append(f"  Notes   skipped: {a.notes.get('skipped')}")
    lines += ["", "  Device settings (apply = yes when its group is chosen and confident enough):"]
    for i in mapping.plan(a, groups):
        mark = "yes" if i.apply else " no"
        lines.append(f"    [{mark}] {i.label:<17} {i.display:<16} conf {c(i.confidence)}  {i.reason}")
    if a.warnings:
        lines += ["", "  Warnings:"] + [f"    - {w}" for w in a.warnings]
    lines.append(f"\n  took {a.timings_s.get('total', 0):.1f} s, all on this computer")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    groups = [g.strip() for g in args.groups.split(",") if g.strip()]

    def progress(stage: str, fraction: float, message: str) -> None:
        if args.progress_json:
            print("PROGRESS " + json.dumps({"stage": stage, "fraction": round(fraction, 3),
                                            "message": message}), file=sys.stderr, flush=True)
        else:
            print(f"[{fraction:4.0%}] {message}", file=sys.stderr, flush=True)

    notes = args.notes
    if notes is None:
        notes = features.notes_available()[0]
    try:
        a = features.analyze(args.file, max_seconds=None if args.full else args.seconds,
                             notes=bool(notes or args.midi), midi_out=args.midi, progress=progress,
                             sections=args.sections, tempo=args.tempo)
        result = result_dict(a, groups)
    except features.AnalysisUnavailable as exc:
        print(f"genesis_service analyze: {exc}", file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"genesis_service analyze: {exc}", file=sys.stderr)
        return 2
    if args.out:
        args.out.write_text(json.dumps(result, indent=1), encoding="utf-8")
    if args.json:
        print(json.dumps(result, indent=1))
    elif not args.progress_json:            # the launcher reads the --out file, not stdout
        try:
            print(summary(a, groups))
        except UnicodeEncodeError:
            print(summary(a, groups).encode("ascii", "replace").decode("ascii"))
    return 0
