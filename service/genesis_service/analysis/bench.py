"""Accuracy benchmark: ``python -m genesis_service.analysis.bench [--real truth.json] [--out report.json]``.

Two kinds of cases:

* **synthetic** (always): :func:`synth.benchmark_specs` rendered to temporary WAV files, so
  the true tempo, key, scale, grid and sections are known exactly;
* **real** (optional): a JSON file you keep outside git, e.g.
  ``analysis_samples/truth.json``::

      [{"path": "C:/Music/track.mp3", "bpm": 140, "root": 10, "scale": "Natural Minor",
        "division": "1/16", "source": "where the truth comes from"}]

  Any field may be left out; only given fields are scored.

Scores per case: tempo exact (within 2 %), tempo up to octave/triplet confusion (x0.5, x2,
x2/3, x1.5; the listed alternatives also count), key root, scale, grid, and for synthetic
multi-part songs the number of sections. Prints a table and the totals.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import synth
from .features import analyze

RELATED = (1.0, 0.5, 2.0, 2 / 3, 1.5)


def _close(a: float, b: float, tol: float = 0.02) -> bool:
    return abs(a - b) <= tol * b


def score(result: Dict[str, Any], truth: Dict[str, Any]) -> Dict[str, Optional[bool]]:
    a = result
    bpm = float(a["tempo"]["value"])
    alts = [float(x["bpm"]) for x in a["tempo"].get("detail", {}).get("alternatives", [])
            if isinstance(x, dict)]
    out: Dict[str, Optional[bool]] = {}
    if truth.get("bpm"):
        ts = [float(x) for x in (truth["bpm"] if isinstance(truth["bpm"], list) else [truth["bpm"]])]
        out["tempo"] = any(_close(bpm, t) for t in ts)
        out["tempoFamily"] = any(_close(bpm * r, t) or any(_close(x, t) for x in alts)
                                 for t in ts for r in RELATED)
    if truth.get("root") is not None:
        roots = truth["root"] if isinstance(truth["root"], list) else [truth["root"]]
        out["root"] = int(a["key"]["value"]) in roots
    if truth.get("scale"):
        out["scale"] = a["scale"]["value"] == truth["scale"]
    if truth.get("division"):
        out["division"] = a["division"]["value"] == truth["division"]
    if truth.get("sections"):
        got = len(a.get("sections", {}).get("list", []))
        out["sections"] = got == len(truth["sections"])
    return out


def synthetic_cases(tmp: Path) -> List[Dict[str, Any]]:
    cases = []
    for i, spec in enumerate(synth.benchmark_specs()):
        p = tmp / f"case{i:02d}.wav"
        synth.write(spec, p)
        t = synth.truth(spec)
        drummed = [q for q in spec.parts if q.drums != "none"] or list(spec.parts)
        longest = max(q.seconds for q in drummed)
        mains = [q for q in drummed if q.seconds == longest]
        cases.append({"name": spec.name, "path": str(p), "bpm": sorted({q.bpm for q in mains}),
                      "root": sorted({q.root for q in mains}), "scale": t.scale if len(mains) == 1 else None,
                      "division": t.division if len(mains) == 1 else None,
                      "sections": t.sections if len(spec.parts) > 1 else None})
    return cases


def run(cases: List[Dict[str, Any]], notes: bool, log=print) -> Dict[str, Any]:
    rows = []
    for c in cases:
        try:
            a = analyze(c["path"], max_seconds=c.get("seconds", 150), notes=notes).to_dict()
        except Exception as exc:   # report, keep going
            rows.append({"name": c["name"], "error": f"{type(exc).__name__}: {exc}"})
            log(f"{c['name']:<34} ERROR {exc}")
            continue
        s = score(a, c)
        rows.append({"name": c["name"], "scores": s, "got": {
            "bpm": a["tempo"]["value"], "key": a["key"]["detail"].get("label"),
            "division": a["division"]["value"], "genre": a["genre"]["value"],
            "sections": len(a.get("sections", {}).get("list", []))}})
        marks = " ".join(f"{k}={'ok' if v else 'NO'}" for k, v in s.items())
        log(f"{c['name']:<34} {a['tempo']['value']:7.2f} {a['key']['detail'].get('label', ''):<22} "
            f"{a['division']['value']:<6} {marks}")
    totals: Dict[str, List[int]] = {}
    for r in rows:
        for k, v in r.get("scores", {}).items():
            t = totals.setdefault(k, [0, 0])
            t[0] += int(bool(v))
            t[1] += 1
    log("totals: " + ", ".join(f"{k} {a}/{n}" for k, (a, n) in totals.items()))
    return {"rows": rows, "totals": {k: {"ok": a, "of": n} for k, (a, n) in totals.items()}}


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m genesis_service.analysis.bench")
    p.add_argument("--real", type=Path, help="JSON list of real songs with known values")
    p.add_argument("--no-synthetic", action="store_true")
    p.add_argument("--notes", action="store_true", help="also run note transcription")
    p.add_argument("--only", default="", help="substring filter on case names")
    p.add_argument("--out", type=Path)
    a = p.parse_args(argv)
    import warnings
    warnings.simplefilter("ignore")
    with tempfile.TemporaryDirectory(prefix="genesis-bench-") as tmp:
        cases = [] if a.no_synthetic else synthetic_cases(Path(tmp))
        if a.real:
            for c in json.loads(a.real.read_text(encoding="utf-8")):
                c.setdefault("name", Path(c["path"]).name)
                cases.append(c)
        if a.only:
            cases = [c for c in cases if a.only.lower() in c["name"].lower()]
        report = run(cases, a.notes)
    if a.out:
        a.out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
