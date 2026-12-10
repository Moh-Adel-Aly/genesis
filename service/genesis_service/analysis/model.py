"""Result types of a song analysis. JSON form is camelCase, like the rest of the wire contracts.

Every estimate carries a ``confidence`` in 0..1. It is a margin or agreement measure, not a
calibrated probability; docs/analysis.md explains each one. The result never contains audio,
the full input path or anything personal: only the file's base name and derived numbers.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

ANALYSIS_VERSION = "genesis-analysis/1"


@dataclass(frozen=True)
class Estimate:
    value: Any
    confidence: float
    detail: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SongAnalysis:
    file_name: str
    duration_s: float
    analyzed_s: float
    tempo: Estimate             # value: bpm (float)
    meter: Estimate             # value: beats per bar (int); detail.supported
    key: Estimate               # value: root 0..11; detail: rootName, quality, scale, scaleIndex, ...
    scale: Estimate             # value: device scale name
    genre: Estimate             # value: device genre name; detail.scores
    phrase: Estimate            # value: bars (2/4/8/16)
    density: Estimate           # value: 0..1 share of 1/16 slots with a melodic onset
    division: Estimate          # value: division label ("1/16", "1/16T", "1/8", ...)
    lanes: Dict[str, Estimate]  # melody/pad/bass/counter -> activity 0..1
    notes: Optional[Dict[str, Any]] = None      # optional note material (basic-pitch)
    sections: Optional[Dict[str, Any]] = None   # whole-song parts: list, summary, analyzed
    warnings: List[str] = field(default_factory=list)
    libraries: Dict[str, str] = field(default_factory=dict)
    timings_s: Dict[str, float] = field(default_factory=dict)
    version: str = ANALYSIS_VERSION

    def to_dict(self) -> Dict[str, Any]:
        def est(e: Estimate) -> Dict[str, Any]:
            d = {"value": e.value, "confidence": round(float(e.confidence), 3)}
            if e.detail:
                d["detail"] = e.detail
            return d
        return {
            "version": self.version,
            "source": {"fileName": self.file_name, "durationS": round(self.duration_s, 2),
                       "analyzedS": round(self.analyzed_s, 2)},
            "tempo": est(self.tempo), "meter": est(self.meter), "key": est(self.key),
            "scale": est(self.scale), "genre": est(self.genre), "phrase": est(self.phrase),
            "density": est(self.density), "division": est(self.division),
            "lanes": {k: est(v) for k, v in self.lanes.items()},
            "notes": self.notes,
            "sections": self.sections,
            "warnings": list(self.warnings),
            "libraries": dict(self.libraries),
            "timingsS": {k: round(v, 2) for k, v in self.timings_s.items()},
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "SongAnalysis":
        def est(x: Dict[str, Any]) -> Estimate:
            return Estimate(x["value"], float(x["confidence"]), dict(x.get("detail") or {}))
        src = d["source"]
        return cls(
            file_name=src["fileName"], duration_s=float(src["durationS"]),
            analyzed_s=float(src["analyzedS"]),
            tempo=est(d["tempo"]), meter=est(d["meter"]), key=est(d["key"]), scale=est(d["scale"]),
            genre=est(d["genre"]), phrase=est(d["phrase"]), density=est(d["density"]),
            division=est(d["division"]), lanes={k: est(v) for k, v in d["lanes"].items()},
            notes=d.get("notes"), sections=d.get("sections"), warnings=list(d.get("warnings") or []),
            libraries=dict(d.get("libraries") or {}), timings_s=dict(d.get("timingsS") or {}),
            version=d.get("version", ANALYSIS_VERSION))


def as_plain(obj: Any) -> Any:
    """dataclass/tuple -> JSON-friendly structures (used by tests and the CLI)."""
    if hasattr(obj, "__dataclass_fields__"):
        return as_plain(asdict(obj))
    if isinstance(obj, dict):
        return {k: as_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [as_plain(v) for v in obj]
    return obj


Pair = Tuple[str, float]
