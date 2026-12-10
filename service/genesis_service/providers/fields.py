"""Strict whitelist + range validation of provider-proposed field values (spec §5.1, §6.4).

Everything a model returns is untrusted. Field ids must be in MUTABLE_FIELDS for
the request kind (``{lane}`` expanded), minus locked fields. Values must be in
range; anything else raises ``FieldError`` - we never repair model output.
The core search module validates again before use.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, List, Mapping, Optional, Sequence, Tuple

from genesis_core.providers import MUTABLE_FIELDS
from genesis_core.types import (
    ALLOWED_TEMPLATES, DIVISION_TICKS, Lane, MAX_DURATION, MIN_DURATION,
    PHRASE_BARS_ALLOWED, RequestKind,
)

LANES = tuple(l.value for l in Lane)
MAX_TRANSFORMS = 6


class FieldError(ValueError):
    pass


@dataclass(frozen=True)
class FieldContext:
    phrase_bars: int = 4
    scale_len: int = 7
    pad_voice_limit: int = 3


def coerce_kind(kind: Any) -> RequestKind:
    if isinstance(kind, RequestKind):
        return kind
    try:
        return RequestKind(str(kind))
    except ValueError as exc:
        raise FieldError(f"unknown request kind") from exc


def expand_fields(templates: Iterable[str]) -> Tuple[str, ...]:
    out: List[str] = []
    for t in templates:
        if "{lane}" in t:
            out.extend(t.replace("{lane}", lane) for lane in LANES)
        else:
            out.append(t)
    return tuple(dict.fromkeys(out))


def _is_locked(fid: str, locks: Sequence[str]) -> bool:
    return any(fid == l or fid.startswith(l + ".") for l in locks if isinstance(l, str) and l)


def allowed_field_ids(kind: Any, requested: Optional[Iterable[str]] = None,
                      locks: Sequence[str] = ()) -> Tuple[str, ...]:
    """Whitelist for the kind; ``requested`` can only narrow it, never widen it."""
    base = expand_fields(MUTABLE_FIELDS[coerce_kind(kind)])
    if requested is not None:
        req = set(expand_fields(requested))
        base = tuple(f for f in base if f in req)
    return tuple(f for f in base if not _is_locked(f, locks))


def context_from_request(request: Mapping[str, Any]) -> FieldContext:
    settings = request.get("settings") if isinstance(request.get("settings"), Mapping) else {}
    bars = settings.get("phraseBars", request.get("phraseBars", 4))
    scale = settings.get("scale", request.get("scale", (0,) * 7))
    pvl = request.get("padVoiceLimit", 3)
    bars = bars if isinstance(bars, int) and bars in PHRASE_BARS_ALLOWED else 4
    k = len(scale) if isinstance(scale, (list, tuple)) and 1 <= len(scale) <= 12 else 7
    pvl = pvl if isinstance(pvl, int) and 1 <= pvl <= 3 else 3
    return FieldContext(phrase_bars=bars, scale_len=k, pad_voice_limit=pvl)


# --- scalar checks -------------------------------------------------------------
def _int(v: Any, lo: int, hi: int, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        else:
            raise FieldError(f"{name}: expected integer")
    if not lo <= v <= hi:
        raise FieldError(f"{name}: out of range [{lo},{hi}]")
    return v


def _num(v: Any, lo: float, hi: float, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise FieldError(f"{name}: expected finite number")
    if not lo <= v <= hi:
        raise FieldError(f"{name}: out of range [{lo},{hi}]")
    return float(v)


def _list(v: Any, name: str, min_len: int, max_len: int) -> list:
    if not isinstance(v, list) or not min_len <= len(v) <= max_len:
        raise FieldError(f"{name}: expected list of length {min_len}..{max_len}")
    return v


NUMERIC_SCALARS = {
    "rhythm.steps", "rhythm.pulses", "rhythm.rotation", "pitch.octaveUpProbability",
    "pitch.transitionBias",
    "windowTicks", "chance", "chanceQ16", "durationTicks", "velocity", "preferRootFifth",
    "padVoices",
}


def _lane_parts(fid: str) -> Tuple[str, Optional[str], str]:
    parts = fid.split(".")
    if len(parts) == 4 and parts[1] == "lane":
        if parts[2] not in LANES:
            raise FieldError(f"{fid}: unknown lane")
        return parts[0], parts[2], parts[3]
    return parts[0], None, ".".join(parts[1:])


def is_numeric_scalar(fid: str) -> bool:
    _, lane, leaf = _lane_parts(fid)
    return fid in NUMERIC_SCALARS or (lane is not None and leaf in NUMERIC_SCALARS)


def validate_point(fid: str, v: Any, ctx: FieldContext) -> Any:
    """Validate a single concrete value for field ``fid``. Returns the normalized value."""
    domain, lane, leaf = _lane_parts(fid)
    B = ctx.phrase_bars
    if domain == "rhythm" and lane is None:
        if leaf == "steps":
            return _int(v, 4, 32, fid)
        if leaf == "pulses":
            return _int(v, 0, 32, fid)
        if leaf == "rotation":
            return _int(v, 0, 31, fid)
        if leaf == "divisionTicks":
            iv = _int(v, 1, 1920, fid)
            if iv not in DIVISION_TICKS.values():
                raise FieldError(f"{fid}: not an allowed division")
            return iv
    elif domain == "rhythm":
        lane_enum = Lane(lane)
        if leaf == "template":
            allowed = [t.value for t in ALLOWED_TEMPLATES[lane_enum]]
            if not isinstance(v, str) or v not in allowed:
                raise FieldError(f"{fid}: template not allowed for lane")
            return v
        if leaf == "windowTicks":
            return _int(v, 0, 960, fid)
        if leaf in ("chance", "chanceQ16"):
            return _num(v, 0.0, 1.0, fid)
        if leaf == "durationTicks":
            return _int(v, MIN_DURATION, MAX_DURATION, fid)
        if leaf == "velocity":
            return _int(v, 1, 127, fid)
        if leaf == "suggestedBarMask":
            lst = _list(v, fid, B, B)
            if not all(isinstance(x, bool) for x in lst):
                raise FieldError(f"{fid}: expected booleans")
            return lst
    elif domain == "pitch" and lane is None:
        if leaf == "degreeWeights":
            lst = [_num(x, 0.0, 1.0, fid) for x in _list(v, fid, ctx.scale_len, ctx.scale_len)]
            if not any(x > 0 for x in lst):
                raise FieldError(f"{fid}: all weights zero")
            return lst
        if leaf == "octaveUpProbability":
            return _num(v, 0.0, 1.0, fid)
        if leaf == "transitionBias":
            return _num(v, 0.0, 1.0, fid)
        if leaf == "harmonicAnchor":
            lst = _list(v, fid, 1, B)
            return [_int(x, 0, ctx.scale_len - 1, fid) for x in lst]
        if leaf == "regenerateBars":
            lst = _list(v, fid, 1, B)
            bars = [_int(x, 0, B - 1, fid) for x in lst]
            if len(set(bars)) != len(bars):
                raise FieldError(f"{fid}: duplicate bars")
            return sorted(bars)
    elif domain == "pitch":
        if leaf == "transformProbs":
            if not isinstance(v, Mapping) or len(v) > MAX_TRANSFORMS:
                raise FieldError(f"{fid}: expected object with <= {MAX_TRANSFORMS} entries")
            out = {}
            for k, p in v.items():
                if k != "third":
                    try:
                        semis = int(k)
                    except (TypeError, ValueError):
                        raise FieldError(f"{fid}: bad transform key") from None
                    if str(semis) != k or not -24 <= semis <= 24:
                        raise FieldError(f"{fid}: bad transform key")
                out[k] = _num(p, 0.0, 1.0, fid)
            return out
        if leaf == "preferRootFifth":
            if lane != Lane.BASS.value:
                raise FieldError(f"{fid}: bass only")
            return _num(v, 0.0, 1.0, fid)
        if leaf == "padVoices":
            if lane != Lane.PAD.value:
                raise FieldError(f"{fid}: pad only")
            return _int(v, 1, ctx.pad_voice_limit, fid)
    raise FieldError(f"{fid}: unknown field")


def validate_recipe_entry(fid: str, mode: str, value: Any, ctx: FieldContext) -> Any:
    """fixed -> value; range -> {"min","max"}; choices -> {"choices": [...]}."""
    if mode == "fixed":
        return validate_point(fid, value, ctx)
    if mode == "range":
        if not is_numeric_scalar(fid):
            raise FieldError(f"{fid}: range only allowed for numeric scalar fields")
        if not isinstance(value, Mapping) or set(value.keys()) != {"min", "max"}:
            raise FieldError(f"{fid}: range must be {{min,max}}")
        lo = validate_point(fid, value["min"], ctx)
        hi = validate_point(fid, value["max"], ctx)
        if lo > hi:
            raise FieldError(f"{fid}: min > max")
        return {"min": lo, "max": hi}
    if mode == "choices":
        lst = _list(value, fid, 1, 16)
        return {"choices": [validate_point(fid, x, ctx) for x in lst]}
    raise FieldError(f"{fid}: unknown mode")


def describe_field(fid: str, ctx: FieldContext) -> str:
    """Human-readable type/range rule sent to the model (mirrors validate_point)."""
    _, lane, leaf = _lane_parts(fid)
    B, K = ctx.phrase_bars, ctx.scale_len
    rules = {
        "steps": "integer 4..32", "pulses": "integer 0..32 (<= steps)", "rotation": "integer 0..steps-1",
        "divisionTicks": "one of " + ",".join(str(t) for t in DIVISION_TICKS.values()),
        "windowTicks": "integer 0..960", "chance": "number 0..1", "chanceQ16": "number 0..1",
        "durationTicks": f"integer {MIN_DURATION}..{MAX_DURATION}", "velocity": "integer 1..127",
        "suggestedBarMask": f"array of exactly {B} booleans",
        "degreeWeights": f"array of exactly {K} numbers 0..1, not all zero",
        "octaveUpProbability": "number 0..1",
        "transitionBias": "number 0..1 (strength of voice-leading transition bias)",
        "harmonicAnchor": f"array of 1..{B} scale-degree indices 0..{K - 1}",
        "regenerateBars": f"array of 1..{B} unique bar indices 0..{B - 1}",
        "transformProbs": "object of up to 6 entries: key \"third\" or semitone string \"-24\"..\"24\" -> probability 0..1",
        "preferRootFifth": "number 0..1 (bass lane only)",
        "padVoices": f"integer 1..{ctx.pad_voice_limit} (pad lane only)",
    }
    if leaf == "template" and lane is not None:
        return "one of " + ", ".join(t.value for t in ALLOWED_TEMPLATES[Lane(lane)])
    return rules.get(leaf, "see schema")
