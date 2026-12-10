"""SongAnalysis -> GENESIS settings: request ``settings``/``effectiveControls`` and device writes.

Three consumers:

* :func:`request_settings` / :func:`effective_controls` / :func:`seed_request` produce the
  job-request shape of ``contracts/fixtures/request.valid.composition_ref.json``, so a song
  can seed a New Composition request.
* :func:`plan` lists every device parameter the analysis can set, with its confidence and
  whether it will be applied (confidence gate + the user's group choice). The launcher shows
  this list; :func:`device_writes` turns it into normalized bridge writes
  (``POST /v1/analyze/apply`` -> bridge op ``P``).

Never written: tempo (a Bitwig transport setting, not a device parameter), rotation, steps,
``generation.variation`` (never AI/analysis controlled, spec §2.5), latency, pad voices,
action triggers.

Normalization matches the device conversion (docs/device.md, bridge_protocol.device_values):
integer and choice parameters are ``index / (count - 1)``; the device rounds back with
``floor(x * (count - 1) + 0.5)``.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from genesis_core.genres import default_counter_mask
from genesis_core.types import DIVISIONS, GENRES, PHRASE_BARS_ALLOWED, phrase_ticks

from .model import SongAnalysis
from .scales import DEVICE_SCALE_COUNT, NOTE_NAMES, SCALE_INTERVALS, SCALE_NAMES

DIVISION_LABELS = tuple(n for n, _ in DIVISIONS)

# Group -> what the user sees. Order = order in the launcher list.
GROUPS: Tuple[Tuple[str, str], ...] = (
    ("key", "Key (root note)"),
    ("scale", "Scale"),
    ("genre", "Genre"),
    ("phrase", "Phrase length"),
    ("rhythm", "Density + grid"),
    ("lanes", "Lane activity (bass, pad, counter)"),
)
GROUP_NAMES = tuple(g for g, _ in GROUPS)

# Below these, a value is shown but not applied unless the user ticks it on purpose.
DEFAULT_MIN_CONFIDENCE: Dict[str, float] = {
    "key": 0.35, "scale": 0.30, "genre": 0.45, "phrase": 0.35, "rhythm": 0.30, "lanes": 0.30,
}
# Applied unless the user unticks them. Genre is off by default: it is a heuristic
# guess (docs/analysis.md) and changes a lot of generation behaviour.
DEFAULT_GROUPS = frozenset({"key", "scale", "phrase", "rhythm", "lanes"})

APPLY_PARAM_IDS = frozenset({
    "setup.key", "setup.scale", "setup.genre", "setup.phrase_bars",
    "rhythm.density", "rhythm.division",
    "lane.bass.activity", "lane.pad.activity", "lane.counter.activity",
})


def _idx_norm(index: int, count: int) -> float:
    if not 0 <= index < count:
        raise ValueError("index out of range")
    return index / (count - 1)


def norm_to_index(x: float, count: int) -> int:
    """Device-side rounding (for round-trip tests)."""
    return int(x * (count - 1) + 0.5)


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


@dataclass(frozen=True)
class PlanItem:
    group: str
    param_id: str
    label: str
    display: str
    normalized: float
    confidence: float
    apply: bool
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {"group": self.group, "paramId": self.param_id, "label": self.label,
                "display": self.display, "normalized": round(self.normalized, 6),
                "confidence": round(self.confidence, 3), "apply": self.apply, "reason": self.reason}


def _raw_items(a: SongAnalysis) -> List[Tuple[str, str, str, str, float, float]]:
    key_root = int(a.key.value)
    scale_name = str(a.scale.value)
    genre = str(a.genre.value)
    bars = int(a.phrase.value)
    division = str(a.division.value)
    lanes = a.lanes
    return [
        ("key", "setup.key", "Key", NOTE_NAMES[key_root], _idx_norm(key_root, 12), a.key.confidence),
        ("scale", "setup.scale", "Scale", scale_name,
         _idx_norm(SCALE_NAMES.index(scale_name), DEVICE_SCALE_COUNT), a.scale.confidence),
        ("genre", "setup.genre", "Genre", genre, _idx_norm(GENRES.index(genre), len(GENRES)),
         a.genre.confidence),
        ("phrase", "setup.phrase_bars", "Phrase bars", str(bars),
         _idx_norm(PHRASE_BARS_ALLOWED.index(bars), len(PHRASE_BARS_ALLOWED)), a.phrase.confidence),
        ("rhythm", "rhythm.density", "Density", f"{round(100 * float(a.density.value))} %",
         _clamp01(a.density.value), a.density.confidence),
        ("rhythm", "rhythm.division", "Division", division,
         _idx_norm(DIVISION_LABELS.index(division), len(DIVISION_LABELS)), a.division.confidence),
        ("lanes", "lane.bass.activity", "Bass activity", f"{round(100 * float(lanes['bass'].value))} %",
         _clamp01(lanes["bass"].value), lanes["bass"].confidence),
        ("lanes", "lane.pad.activity", "Pad activity", f"{round(100 * float(lanes['pad'].value))} %",
         _clamp01(lanes["pad"].value), lanes["pad"].confidence),
        ("lanes", "lane.counter.activity", "Counter activity",
         f"{round(100 * float(lanes['counter'].value))} %",
         _clamp01(lanes["counter"].value), lanes["counter"].confidence),
    ]


def plan(a: SongAnalysis, groups: Optional[Iterable[str]] = None, *,
         min_confidence: Optional[Mapping[str, float]] = None,
         force: Iterable[str] = ()) -> List[PlanItem]:
    """Every settable parameter with an apply decision.

    ``groups``: groups the user wants (default :data:`DEFAULT_GROUPS`).
    ``force``: param ids to apply even below the confidence gate (the user ticked them).
    """
    chosen = set(DEFAULT_GROUPS if groups is None else groups)
    unknown = chosen - set(GROUP_NAMES)
    if unknown:
        raise ValueError(f"unknown groups: {sorted(unknown)}")
    gate = dict(DEFAULT_MIN_CONFIDENCE)
    gate.update(min_confidence or {})
    forced = set(force)
    out = []
    for group, pid, label, display, norm, conf in _raw_items(a):
        if group not in chosen:
            apply, reason = False, "group not selected"
        elif pid in forced:
            apply, reason = True, "chosen by user"
        elif conf < gate[group]:
            apply, reason = False, f"confidence {conf:.2f} below {gate[group]:.2f}"
        else:
            apply, reason = True, "ok"
        out.append(PlanItem(group, pid, label, display, norm, float(conf), apply, reason))
    return out


def device_writes(items: Sequence[PlanItem]) -> List[Tuple[str, float]]:
    return [(i.param_id, i.normalized) for i in items if i.apply]


_CHOICE_COUNTS = {
    "setup.key": 12, "setup.scale": DEVICE_SCALE_COUNT, "setup.genre": len(GENRES),
    "setup.phrase_bars": len(PHRASE_BARS_ALLOWED), "rhythm.division": len(DIVISION_LABELS),
}


def check_writes(writes: Sequence[Tuple[str, float]]) -> List[Tuple[str, float]]:
    """Validate writes coming from a client (``POST /v1/analyze/apply``)."""
    out = []
    seen = set()
    for pid, v in writes:
        if pid not in APPLY_PARAM_IDS:
            raise ValueError(f"parameter {pid!r} cannot be set from a song analysis")
        if pid in seen:
            raise ValueError(f"duplicate parameter {pid!r}")
        seen.add(pid)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"{pid}: value must be a number")
        try:
            x = float(v)
        except (ArithmeticError, ValueError):
            raise ValueError(f"{pid}: value out of range") from None
        if not 0.0 <= x <= 1.0:          # also rejects NaN
            raise ValueError(f"{pid}: normalized value must be 0..1")
        count = _CHOICE_COUNTS.get(pid)
        if count is not None:            # choice/int parameter: snap to the device's grid
            index = norm_to_index(x, count)
            if pid == "setup.scale" and index >= len(SCALE_NAMES):
                raise ValueError("setup.scale: 'Active scale' cannot be set from a song analysis")
            x = _idx_norm(index, count)
        out.append((pid, x))
    if not out:
        raise ValueError("no writes")
    return out


# --- job-request shape --------------------------------------------------------------------

def request_settings(a: SongAnalysis, base: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The request ``settings`` block. Fields the analysis does not know come from ``base``
    (variation, user masks) or the defaults; masks are resized when the phrase length changes."""
    base = dict(base or {})
    bars = int(a.phrase.value)
    scale = list(SCALE_INTERVALS[str(a.scale.value)])
    out = {
        "genre": str(a.genre.value),
        "customGenre": str(a.genre.detail.get("customGenre", "")) if a.genre.value == "Custom" else "",
        "root": int(a.key.value),
        "scale": scale,
        "phraseBars": bars,
        "variation": float(base.get("variation", 0.5)),
        "pitchMask": [True] * len(scale),
        "restMasks": {
            "melody": [True] * bars, "pad": [True] * bars, "bass": [True] * bars,
            "counter": list(default_counter_mask(bars)),
        },
    }
    return out


def effective_controls(a: SongAnalysis, steps: int = 16) -> Dict[str, Any]:
    pulses = max(1, min(steps, int(round(float(a.density.value) * steps))))
    return {
        "density": pulses / steps,
        "steps": steps,
        "rotation": 0,
        "division": str(a.division.value),
        "bassActivity": round(_clamp01(a.lanes["bass"].value), 4),
        "padActivity": round(_clamp01(a.lanes["pad"].value), 4),
        "counterActivity": round(_clamp01(a.lanes["counter"].value), 4),
    }


def seed_request(a: SongAnalysis, base_request: Mapping[str, Any]) -> Dict[str, Any]:
    """A copy of ``base_request`` (a valid composition request for the target instance)
    with ``settings`` and ``effectiveControls`` taken from the song."""
    req = copy.deepcopy(dict(base_request))
    req["settings"] = request_settings(a, base_request.get("settings"))
    req["effectiveControls"] = effective_controls(a)
    req["kind"] = "composition"   # key/scale/length changes need New Composition (spec §2.3)
    # The reveal comes at least one (new) phrase after the arm point (spec §3 timeline).
    if isinstance(req.get("armTick"), int):
        min_reveal = req["armTick"] + phrase_ticks(int(a.phrase.value))
        req["earliestRevealTick"] = max(int(req.get("earliestRevealTick") or 0), min_reveal)
    return req


def device_settings(a: SongAnalysis) -> Dict[str, Any]:
    """The setup values by device name: genre, root 0..11, scale, phrase bars."""
    return {"genre": str(a.genre.value), "root": int(a.key.value), "scale": str(a.scale.value),
            "phraseBars": int(a.phrase.value)}


def device_settings_confidence(a: SongAnalysis) -> Dict[str, float]:
    return {"genre": round(float(a.genre.confidence), 3), "root": round(float(a.key.confidence), 3),
            "scale": round(float(a.scale.confidence), 3), "phraseBars": round(float(a.phrase.confidence), 3)}


def preset(a: SongAnalysis) -> Dict[str, Any]:
    """What ``analyze --json`` and the launcher's "Save preset" write next to the analysis."""
    return {
        "settings": request_settings(a),
        "effectiveControls": effective_controls(a),
        "bitwig": {"tempoBpm": round(float(a.tempo.value), 2),
                   "meter": f"{int(a.meter.value)}/4"},
    }
