"""Wire (camelCase JSON) <-> frozen dataclass conversion (spec §6.1, §6.2, §8).

Wire field names are the mechanical camelCase of the Python field names in
``types.py`` (``pitch.laneRules``, ``rhythm.laneGates`` ...); see
contracts/README.md for the mapping to the prose names used in the spec.

Round trips are exact: ``snapshot_from_dict(snapshot_to_dict(s)) == s`` and,
for any document produced by ``snapshot_to_dict``,
``snapshot_to_dict(snapshot_from_dict(d)) == d``.

uint64 seeds travel as decimal strings. Optional derived data
(``eventSchedule``, ``review``, ``hashes``, ``checksum``) is not part of the
``Snapshot`` dataclass; use :func:`snapshot_document` / :func:`parse_snapshot_document`.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from .canonical import canonical_json
from .types import (
    SCHEMA_VERSION, Constraints, EffectiveControls, GateTemplate, Lane, LaneGateRule,
    LanePitchRule, NoteEvent, PitchDomain, RequestKind, RhythmDomain, Settings, Snapshot,
)

MAX_PAYLOAD_BYTES = 256 * 1024
UINT64_MAX = 2**64 - 1
SHA_PREFIX = "sha256:"

__all__ = [
    "MAX_PAYLOAD_BYTES", "UINT64_MAX", "SerializationError", "PayloadTooLarge",
    "ChecksumMismatch", "UnsupportedVersion",
    "settings_to_dict", "settings_from_dict", "snapshot_to_dict", "snapshot_from_dict",
    "snapshot_document", "parse_snapshot_document", "SnapshotDocument",
    "note_event_to_dict", "note_event_from_dict",
    "controls_to_dict", "controls_from_dict",
    "GenerationRequest", "HeldNote", "request_to_dict", "request_from_dict",
    "dumps", "loads", "check_payload_size", "document_checksum", "with_checksum",
    "verify_checksum", "seed_to_str", "seed_from_str", "migrate", "MIGRATIONS",
]


class SerializationError(ValueError):
    pass


class PayloadTooLarge(SerializationError):
    pass


class ChecksumMismatch(SerializationError):
    pass


class UnsupportedVersion(SerializationError):
    pass


# --- primitives -------------------------------------------------------------
def seed_to_str(seed: int) -> str:
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= UINT64_MAX:
        raise SerializationError(f"seed must be uint64, got {seed!r}")
    return str(seed)


def seed_from_str(s: Any) -> int:
    if not isinstance(s, str) or not s.isascii() or not s.isdigit() or (len(s) > 1 and s[0] == "0"):
        raise SerializationError(f"seed must be a decimal uint64 string, got {s!r}")
    v = int(s)
    if v > UINT64_MAX:
        raise SerializationError("seed exceeds uint64")
    return v


def _num(x: Any, what: str) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise SerializationError(f"{what}: expected number, got {x!r}")
    f = float(x)
    if not math.isfinite(f):
        raise SerializationError(f"{what}: non-finite number")
    return f


def _int(x: Any, what: str) -> int:
    if isinstance(x, bool):
        raise SerializationError(f"{what}: expected integer, got bool")
    if isinstance(x, float) and x.is_integer():
        x = int(x)
    if not isinstance(x, int):
        raise SerializationError(f"{what}: expected integer, got {x!r}")
    return x


def _bool(x: Any, what: str) -> bool:
    if not isinstance(x, bool):
        raise SerializationError(f"{what}: expected boolean, got {x!r}")
    return x


def _str(x: Any, what: str) -> str:
    if not isinstance(x, str):
        raise SerializationError(f"{what}: expected string, got {x!r}")
    return x


def _obj(x: Any, what: str, allowed: Optional[set] = None, required: Tuple[str, ...] = ()) -> Mapping:
    if not isinstance(x, Mapping):
        raise SerializationError(f"{what}: expected object")
    if allowed is not None:
        extra = set(x) - allowed
        if extra:
            raise SerializationError(f"{what}: unknown field(s) {sorted(extra)}")
    for r in required:
        if r not in x:
            raise SerializationError(f"{what}: missing field {r!r}")
    return x


def _list(x: Any, what: str) -> list:
    if not isinstance(x, (list, tuple)):
        raise SerializationError(f"{what}: expected array")
    return list(x)


def _lane(x: Any, what: str) -> Lane:
    try:
        return Lane(x)
    except ValueError:
        raise SerializationError(f"{what}: unknown lane {x!r}") from None


def _lane_map(x: Any, what: str, conv: Callable[[Any, str], Any]) -> Dict[Lane, Any]:
    m = _obj(x, what)
    return {_lane(k, what): conv(v, f"{what}.{k}") for k, v in m.items()}


def _lane_map_out(m: Mapping[Lane, Any], conv: Callable[[Any], Any]) -> Dict[str, Any]:
    return {Lane(k).value: conv(v) for k, v in m.items()}


# --- settings ----------------------------------------------------------------
_SETTINGS_KEYS = {"genre", "customGenre", "root", "scale", "phraseBars"}


def settings_to_dict(s: Settings) -> Dict[str, Any]:
    return {
        "genre": s.genre, "customGenre": s.custom_genre, "root": s.root,
        "scale": list(s.scale), "phraseBars": s.phrase_bars,
    }


def settings_from_dict(d: Any, what: str = "settings") -> Settings:
    d = _obj(d, what, _SETTINGS_KEYS, tuple(_SETTINGS_KEYS))
    return Settings(
        genre=_str(d["genre"], f"{what}.genre"),
        custom_genre=_str(d["customGenre"], f"{what}.customGenre"),
        root=_int(d["root"], f"{what}.root"),
        scale=tuple(_int(v, f"{what}.scale") for v in _list(d["scale"], f"{what}.scale")),
        phrase_bars=_int(d["phraseBars"], f"{what}.phraseBars"),
    )


# --- pitch -------------------------------------------------------------------
_LPR_KEYS = {"low", "high", "offsetTicks", "transformProbs", "padVoices",
             "preferRootFifth", "harmonicAnchor"}


def _lpr_to_dict(r: LanePitchRule) -> Dict[str, Any]:
    return {
        "low": r.low, "high": r.high, "offsetTicks": r.offset_ticks,
        "transformProbs": [{"transform": k, "probability": p} for k, p in r.transform_probs],
        "padVoices": r.pad_voices, "preferRootFifth": r.prefer_root_fifth,
        "harmonicAnchor": list(r.harmonic_anchor),
    }


def _lpr_from_dict(d: Any, what: str) -> LanePitchRule:
    d = _obj(d, what, _LPR_KEYS, tuple(_LPR_KEYS))
    tps = []
    for i, tp in enumerate(_list(d["transformProbs"], f"{what}.transformProbs")):
        tp = _obj(tp, f"{what}.transformProbs[{i}]", {"transform", "probability"},
                  ("transform", "probability"))
        tps.append((_str(tp["transform"], "transform"), _num(tp["probability"], "probability")))
    return LanePitchRule(
        low=_int(d["low"], f"{what}.low"), high=_int(d["high"], f"{what}.high"),
        offset_ticks=_int(d["offsetTicks"], f"{what}.offsetTicks"),
        transform_probs=tuple(tps),
        pad_voices=_int(d["padVoices"], f"{what}.padVoices"),
        prefer_root_fifth=_num(d["preferRootFifth"], f"{what}.preferRootFifth"),
        harmonic_anchor=tuple(_int(v, f"{what}.harmonicAnchor")
                              for v in _list(d["harmonicAnchor"], f"{what}.harmonicAnchor")),
    )


_PITCH_KEYS = {"bankResolutionTicks", "bank", "degreeWeights", "transitionFactors",
               "octaveUpProbability", "anchor", "laneRules", "pitchSeed"}


def _pitch_to_dict(p: PitchDomain) -> Dict[str, Any]:
    d: Dict[str, Any] = {
        "bankResolutionTicks": p.bank_resolution_ticks,
        "bank": list(p.bank),
        "degreeWeights": list(p.degree_weights),
        "octaveUpProbability": p.octave_up_probability,
        "anchor": p.anchor,
        "laneRules": _lane_map_out(p.lane_rules, _lpr_to_dict),
        "pitchSeed": seed_to_str(p.pitch_seed),
    }
    if p.transition_factors is not None:
        d["transitionFactors"] = [list(row) for row in p.transition_factors]
    return d


def _pitch_from_dict(d: Any, what: str = "pitch") -> PitchDomain:
    d = _obj(d, what, _PITCH_KEYS, tuple(_PITCH_KEYS - {"transitionFactors"}))
    tf = None
    if "transitionFactors" in d:
        tf = tuple(tuple(_num(v, f"{what}.transitionFactors") for v in _list(row, "row"))
                   for row in _list(d["transitionFactors"], f"{what}.transitionFactors"))
    return PitchDomain(
        bank=tuple(_int(v, f"{what}.bank") for v in _list(d["bank"], f"{what}.bank")),
        degree_weights=tuple(_num(v, f"{what}.degreeWeights")
                             for v in _list(d["degreeWeights"], f"{what}.degreeWeights")),
        transition_factors=tf,
        octave_up_probability=_num(d["octaveUpProbability"], f"{what}.octaveUpProbability"),
        anchor=_int(d["anchor"], f"{what}.anchor"),
        lane_rules=_lane_map(d["laneRules"], f"{what}.laneRules", _lpr_from_dict),
        pitch_seed=seed_from_str(d["pitchSeed"]),
        bank_resolution_ticks=_int(d["bankResolutionTicks"], f"{what}.bankResolutionTicks"),
    )


# --- rhythm ------------------------------------------------------------------
_LGR_KEYS = {"template", "windowTicks", "delayTicks", "chance", "chanceQ16", "durationTicks",
             "velocity", "accentVelocity", "suggestedBarMask", "activity"}


def _lgr_to_dict(g: LaneGateRule) -> Dict[str, Any]:
    return {
        "template": GateTemplate(g.template).value, "windowTicks": g.window_ticks,
        "delayTicks": g.delay_ticks, "chance": g.chance, "chanceQ16": g.chance_q16,
        "durationTicks": g.duration_ticks, "velocity": g.velocity,
        "accentVelocity": g.accent_velocity,
        "suggestedBarMask": list(g.suggested_bar_mask), "activity": g.activity,
    }


def _lgr_from_dict(d: Any, what: str) -> LaneGateRule:
    d = _obj(d, what, _LGR_KEYS, tuple(_LGR_KEYS))
    try:
        tpl = GateTemplate(d["template"])
    except ValueError:
        raise SerializationError(f"{what}.template: unknown template {d['template']!r}") from None
    return LaneGateRule(
        template=tpl, window_ticks=_int(d["windowTicks"], f"{what}.windowTicks"),
        delay_ticks=_int(d["delayTicks"], f"{what}.delayTicks"),
        chance=_num(d["chance"], f"{what}.chance"),
        chance_q16=_num(d["chanceQ16"], f"{what}.chanceQ16"),
        duration_ticks=_int(d["durationTicks"], f"{what}.durationTicks"),
        velocity=_int(d["velocity"], f"{what}.velocity"),
        accent_velocity=_int(d["accentVelocity"], f"{what}.accentVelocity"),
        suggested_bar_mask=tuple(_bool(v, f"{what}.suggestedBarMask")
                                 for v in _list(d["suggestedBarMask"], f"{what}.suggestedBarMask")),
        activity=_num(d["activity"], f"{what}.activity"),
    )


_RHYTHM_KEYS = {"steps", "pulses", "rotation", "divisionTicks", "laneGates", "rhythmSeed",
                "forceSteps"}


def _rhythm_to_dict(r: RhythmDomain) -> Dict[str, Any]:
    return {
        "steps": r.steps, "pulses": r.pulses, "rotation": r.rotation,
        "divisionTicks": r.division_ticks,
        "laneGates": _lane_map_out(r.lane_gates, _lgr_to_dict),
        "rhythmSeed": seed_to_str(r.rhythm_seed),
        "forceSteps": list(r.force_steps),
    }


def _rhythm_from_dict(d: Any, what: str = "rhythm") -> RhythmDomain:
    d = _obj(d, what, _RHYTHM_KEYS, tuple(_RHYTHM_KEYS))
    return RhythmDomain(
        steps=_int(d["steps"], f"{what}.steps"), pulses=_int(d["pulses"], f"{what}.pulses"),
        rotation=_int(d["rotation"], f"{what}.rotation"),
        division_ticks=_int(d["divisionTicks"], f"{what}.divisionTicks"),
        lane_gates=_lane_map(d["laneGates"], f"{what}.laneGates", _lgr_from_dict),
        rhythm_seed=seed_from_str(d["rhythmSeed"]),
        force_steps=tuple(_int(v, f"{what}.forceSteps") for v in _list(d["forceSteps"], "forceSteps")),
    )


# --- constraints -------------------------------------------------------------
_CONSTRAINT_KEYS = {"pitchMask", "restMasks", "stepMask", "channels", "latencyOffsetMs", "ranges",
                    "padVoiceLimit", "chromaticTension", "locks"}


def _bools(x: Any, what: str) -> Tuple[bool, ...]:
    return tuple(_bool(v, what) for v in _list(x, what))


def _constraints_to_dict(c: Constraints) -> Dict[str, Any]:
    return {
        "pitchMask": list(c.pitch_mask),
        "restMasks": _lane_map_out(c.rest_masks, list),
        "stepMask": list(c.step_mask),
        "channels": _lane_map_out(c.channels, lambda v: v),
        "latencyOffsetMs": _lane_map_out(c.latency_offsets_ms, lambda v: v),
        "ranges": _lane_map_out(c.ranges, lambda v: [v[0], v[1]]),
        "padVoiceLimit": c.pad_voice_limit,
        "chromaticTension": c.chromatic_tension,
        "locks": list(c.locks),
    }


def _range_from(x: Any, what: str) -> Tuple[int, int]:
    lst = _list(x, what)
    if len(lst) != 2:
        raise SerializationError(f"{what}: range must be [low, high]")
    return (_int(lst[0], what), _int(lst[1], what))


def _constraints_from_dict(d: Any, what: str = "constraints") -> Constraints:
    d = _obj(d, what, _CONSTRAINT_KEYS, tuple(_CONSTRAINT_KEYS))
    return Constraints(
        pitch_mask=_bools(d["pitchMask"], f"{what}.pitchMask"),
        rest_masks=_lane_map(d["restMasks"], f"{what}.restMasks", _bools),
        step_mask=_bools(d["stepMask"], f"{what}.stepMask"),
        channels=_lane_map(d["channels"], f"{what}.channels", _int),
        latency_offsets_ms=_lane_map(d["latencyOffsetMs"], f"{what}.latencyOffsetMs", _int),
        ranges=_lane_map(d["ranges"], f"{what}.ranges", _range_from),
        pad_voice_limit=_int(d["padVoiceLimit"], f"{what}.padVoiceLimit"),
        chromatic_tension=_bool(d["chromaticTension"], f"{what}.chromaticTension"),
        locks=tuple(_str(v, f"{what}.locks") for v in _list(d["locks"], f"{what}.locks")),
    )


# --- note events -------------------------------------------------------------
_EVENT_KEYS = {"tick", "duration", "pitch", "velocity", "lane", "channel", "voiceIndex"}


def note_event_to_dict(e: NoteEvent) -> Dict[str, Any]:
    return {"tick": e.tick, "duration": e.duration, "pitch": e.pitch, "velocity": e.velocity,
            "lane": Lane(e.lane).value, "channel": e.channel, "voiceIndex": e.voice_index}


def note_event_from_dict(d: Any, what: str = "event") -> NoteEvent:
    d = _obj(d, what, _EVENT_KEYS, tuple(_EVENT_KEYS))
    return NoteEvent(tick=_int(d["tick"], "tick"), duration=_int(d["duration"], "duration"),
                     pitch=_int(d["pitch"], "pitch"), velocity=_int(d["velocity"], "velocity"),
                     lane=_lane(d["lane"], what), channel=_int(d["channel"], "channel"),
                     voice_index=_int(d["voiceIndex"], "voiceIndex"))


# --- snapshot ----------------------------------------------------------------
_SNAPSHOT_CORE_KEYS = {"schemaVersion", "algorithmVersion", "generationId", "parentRevision",
                       "requestId", "settings", "pitch", "rhythm", "constraints"}
_SNAPSHOT_DERIVED_KEYS = {"eventSchedule", "hashes", "review", "checksum"}
SNAPSHOT_KEYS = _SNAPSHOT_CORE_KEYS | _SNAPSHOT_DERIVED_KEYS


def snapshot_to_dict(s: Snapshot) -> Dict[str, Any]:
    """Authoritative snapshot content only (no derived cache, hashes, review)."""
    return {
        "schemaVersion": s.schema_version,
        "algorithmVersion": s.algorithm_version,
        "generationId": s.generation_id,
        "parentRevision": s.parent_revision,
        "requestId": s.request_id,
        "settings": settings_to_dict(s.settings),
        "pitch": _pitch_to_dict(s.pitch),
        "rhythm": _rhythm_to_dict(s.rhythm),
        "constraints": _constraints_to_dict(s.constraints),
    }


def snapshot_from_dict(d: Any) -> Snapshot:
    """Parse a snapshot document. Derived fields (eventSchedule, hashes, review,
    checksum) are accepted but ignored here; see :func:`parse_snapshot_document`."""
    d = migrate(_obj(d, "snapshot"))
    d = _obj(d, "snapshot", SNAPSHOT_KEYS, tuple(_SNAPSHOT_CORE_KEYS))
    return Snapshot(
        settings=settings_from_dict(d["settings"]),
        pitch=_pitch_from_dict(d["pitch"]),
        rhythm=_rhythm_from_dict(d["rhythm"]),
        constraints=_constraints_from_dict(d["constraints"]),
        generation_id=_str(d["generationId"], "generationId"),
        parent_revision=_int(d["parentRevision"], "parentRevision"),
        request_id=_str(d["requestId"], "requestId"),
        schema_version=_int(d["schemaVersion"], "schemaVersion"),
        algorithm_version=_str(d["algorithmVersion"], "algorithmVersion"),
    )


@dataclass(frozen=True)
class SnapshotDocument:
    snapshot: Snapshot
    event_schedule: Optional[Tuple[NoteEvent, ...]] = None
    hashes: Optional[Mapping[str, str]] = None
    review: Optional[Mapping[str, Any]] = None
    checksum: Optional[str] = None


def snapshot_document(s: Snapshot, *, event_schedule=None, review: Optional[Mapping] = None,
                      include_hashes: bool = True, include_checksum: bool = True) -> Dict[str, Any]:
    """Full persisted / wire document: core + optional derived data, hashes and checksum."""
    d = snapshot_to_dict(s)
    if event_schedule is not None:
        d["eventSchedule"] = [note_event_to_dict(e) for e in event_schedule]
    if review is not None:
        d["review"] = dict(review)
    if include_hashes:
        from .hashing import snapshot_hashes
        d["hashes"] = snapshot_hashes(s)
    if include_checksum:
        d = with_checksum(d)
    return d


def parse_snapshot_document(d: Any, *, verify: bool = True) -> SnapshotDocument:
    """Parse a full document; when ``verify``, check checksum and hashes if present."""
    if verify and isinstance(d, Mapping) and "checksum" in d:
        verify_checksum(d)
    snap = snapshot_from_dict(d)
    hashes = d.get("hashes")
    if verify and hashes is not None:
        from .hashing import snapshot_hashes
        if dict(hashes) != snapshot_hashes(snap):
            raise ChecksumMismatch("snapshot hashes do not match content")
    sched = None
    if "eventSchedule" in d:
        sched = tuple(note_event_from_dict(e) for e in _list(d["eventSchedule"], "eventSchedule"))
    return SnapshotDocument(snapshot=snap, event_schedule=sched,
                            hashes=dict(hashes) if hashes is not None else None,
                            review=d.get("review"), checksum=d.get("checksum"))


# --- checksum / size -----------------------------------------------------------
def _sha(b: bytes) -> str:
    return SHA_PREFIX + hashlib.sha256(b).hexdigest()


def document_checksum(d: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of ``d`` with its ``checksum`` member removed."""
    return _sha(canonical_json({k: v for k, v in d.items() if k != "checksum"}))


def with_checksum(d: Mapping[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in d.items() if k != "checksum"}
    out["checksum"] = document_checksum(out)
    return out


def verify_checksum(d: Mapping[str, Any]) -> None:
    if "checksum" not in d:
        raise ChecksumMismatch("checksum missing")
    if d["checksum"] != document_checksum(d):
        raise ChecksumMismatch("checksum does not match content")


def check_payload_size(data: bytes | str) -> None:
    n = len(data.encode("utf-8")) if isinstance(data, str) else len(data)
    if n > MAX_PAYLOAD_BYTES:
        raise PayloadTooLarge(f"payload is {n} bytes; limit is {MAX_PAYLOAD_BYTES}")


def dumps(obj: Any) -> bytes:
    """Canonical JSON bytes, enforcing the payload limit."""
    b = canonical_json(obj)
    check_payload_size(b)
    return b


def _reject_constant(name: str):
    raise SerializationError(f"non-finite number {name} in JSON")


def _no_dup_pairs(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise SerializationError(f"duplicate key {k!r}")
        d[k] = v
    return d


def loads(data: bytes | str) -> Any:
    """Parse JSON with the size limit; rejects NaN/Infinity and duplicate keys."""
    check_payload_size(data)
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    return json.loads(data, parse_constant=_reject_constant, object_pairs_hook=_no_dup_pairs)


# --- migrations (see contracts/migrations/README.md) ----------------------------
# MIGRATIONS[n] upgrades a document from schemaVersion n to n+1. v1 is current.
MIGRATIONS: Dict[int, Callable[[Dict[str, Any]], Dict[str, Any]]] = {}


def migrate(d: Mapping[str, Any]) -> Mapping[str, Any]:
    v = d.get("schemaVersion")
    if isinstance(v, bool) or not isinstance(v, int):
        raise UnsupportedVersion(f"schemaVersion missing or invalid: {v!r}")
    if v > SCHEMA_VERSION or v < 1:
        raise UnsupportedVersion(f"unsupported schemaVersion {v}")
    while v < SCHEMA_VERSION:
        step = MIGRATIONS.get(v)
        if step is None:
            raise UnsupportedVersion(f"no migration from schemaVersion {v}")
        d = step(dict(d))
        v = d["schemaVersion"]
    return d


# --- effective controls -------------------------------------------------------
_CONTROL_KEYS = {"density", "steps", "rotation", "division", "bassActivity", "padActivity",
                 "counterActivity", "variation"}


def controls_to_dict(c: EffectiveControls, *, include_variation: bool = True) -> Dict[str, Any]:
    d: Dict[str, Any] = {}
    for py, wire in (("density", "density"), ("steps", "steps"), ("rotation", "rotation"),
                     ("division", "division"), ("bass_activity", "bassActivity"),
                     ("pad_activity", "padActivity"), ("counter_activity", "counterActivity")):
        v = getattr(c, py)
        if v is not None:
            d[wire] = v
    if include_variation:
        d["variation"] = c.variation
    return d


def controls_from_dict(d: Any, *, variation: Optional[float] = None) -> EffectiveControls:
    d = _obj(d, "effectiveControls", _CONTROL_KEYS)
    opt = lambda k, f: f(d[k], k) if k in d else None  # noqa: E731
    var = d.get("variation", variation if variation is not None else 0.5)
    return EffectiveControls(
        density=opt("density", _num), steps=opt("steps", _int), rotation=opt("rotation", _int),
        division=opt("division", _str), bass_activity=opt("bassActivity", _num),
        pad_activity=opt("padActivity", _num), counter_activity=opt("counterActivity", _num),
        variation=_num(var, "variation"),
    )


# --- requests (spec §6.1) -------------------------------------------------------
@dataclass(frozen=True)
class HeldNote:
    """Note sounding at the arm point (transition context)."""
    lane: Lane
    channel: int
    pitch: int
    off_tick: int            # absolute transport tick at which it ends


@dataclass(frozen=True)
class GenerationRequest:
    request_id: str
    instance_id: str
    kind: RequestKind
    active_revision: int
    control_revision: int
    config_revision: int
    arm_tick: int
    earliest_reveal_tick: int
    settings: Settings                     # requested settings (structural + genre)
    pitch_mask: Tuple[bool, ...]
    rest_masks: Mapping[Lane, Tuple[bool, ...]]
    controls: EffectiveControls            # includes variation
    seed: int
    locks: Tuple[str, ...] = ()
    active_snapshot_ref: Optional[str] = None
    active_snapshot: Optional[Snapshot] = None
    ranges: Optional[Mapping[Lane, Tuple[int, int]]] = None
    pad_voice_limit: Optional[int] = None
    force_steps: Optional[Tuple[int, ...]] = None
    step_mask: Optional[Tuple[bool, ...]] = None
    channels: Optional[Mapping[Lane, int]] = None
    held_notes: Tuple[HeldNote, ...] = ()
    schema_version: int = SCHEMA_VERSION


_REQ_KEYS = {"schemaVersion", "requestId", "instanceId", "kind", "activeRevision",
             "controlRevision", "configRevision", "armTick", "earliestRevealTick", "settings",
             "activeSnapshotRef", "activeSnapshot", "effectiveControls", "locks", "seed",
             "ranges", "padVoiceLimit", "forceSteps", "stepMask", "routing", "heldNotes"}
_REQ_REQUIRED = ("schemaVersion", "requestId", "instanceId", "kind", "activeRevision",
                 "controlRevision", "configRevision", "armTick", "earliestRevealTick",
                 "settings", "effectiveControls", "locks", "seed")
_REQ_SETTINGS_KEYS = _SETTINGS_KEYS | {"variation", "pitchMask", "restMasks"}


def request_to_dict(r: GenerationRequest) -> Dict[str, Any]:
    s = settings_to_dict(r.settings)
    s["variation"] = r.controls.variation
    s["pitchMask"] = list(r.pitch_mask)
    s["restMasks"] = _lane_map_out(r.rest_masks, list)
    d: Dict[str, Any] = {
        "schemaVersion": r.schema_version, "requestId": r.request_id,
        "instanceId": r.instance_id, "kind": RequestKind(r.kind).value,
        "activeRevision": r.active_revision, "controlRevision": r.control_revision,
        "configRevision": r.config_revision, "armTick": r.arm_tick,
        "earliestRevealTick": r.earliest_reveal_tick, "settings": s,
        "effectiveControls": controls_to_dict(r.controls, include_variation=False),
        "locks": list(r.locks), "seed": seed_to_str(r.seed),
    }
    if r.active_snapshot_ref is not None:
        d["activeSnapshotRef"] = r.active_snapshot_ref
    if r.active_snapshot is not None:
        d["activeSnapshot"] = snapshot_to_dict(r.active_snapshot)
    if r.ranges is not None:
        d["ranges"] = _lane_map_out(r.ranges, lambda v: [v[0], v[1]])
    if r.pad_voice_limit is not None:
        d["padVoiceLimit"] = r.pad_voice_limit
    if r.force_steps is not None:
        d["forceSteps"] = list(r.force_steps)
    if r.step_mask is not None:
        d["stepMask"] = list(r.step_mask)
    if r.channels is not None:
        d["routing"] = _lane_map_out(r.channels, lambda v: v)
    if r.held_notes:
        d["heldNotes"] = [{"lane": Lane(h.lane).value, "channel": h.channel, "pitch": h.pitch,
                           "offTick": h.off_tick} for h in r.held_notes]
    return d


def request_from_dict(d: Any) -> GenerationRequest:
    d = migrate(_obj(d, "request"))
    d = _obj(d, "request", _REQ_KEYS, _REQ_REQUIRED)
    sd = _obj(d["settings"], "settings", _REQ_SETTINGS_KEYS, tuple(_REQ_SETTINGS_KEYS))
    settings = settings_from_dict({k: sd[k] for k in _SETTINGS_KEYS})
    try:
        kind = RequestKind(d["kind"])
    except ValueError:
        raise SerializationError(f"unknown request kind {d['kind']!r}") from None
    held = []
    for i, h in enumerate(_list(d.get("heldNotes", []), "heldNotes")):
        h = _obj(h, f"heldNotes[{i}]", {"lane", "channel", "pitch", "offTick"},
                 ("lane", "channel", "pitch", "offTick"))
        held.append(HeldNote(lane=_lane(h["lane"], "heldNotes"), channel=_int(h["channel"], "channel"),
                             pitch=_int(h["pitch"], "pitch"), off_tick=_int(h["offTick"], "offTick")))
    return GenerationRequest(
        schema_version=_int(d["schemaVersion"], "schemaVersion"),
        request_id=_str(d["requestId"], "requestId"),
        instance_id=_str(d["instanceId"], "instanceId"), kind=kind,
        active_revision=_int(d["activeRevision"], "activeRevision"),
        control_revision=_int(d["controlRevision"], "controlRevision"),
        config_revision=_int(d["configRevision"], "configRevision"),
        arm_tick=_int(d["armTick"], "armTick"),
        earliest_reveal_tick=_int(d["earliestRevealTick"], "earliestRevealTick"),
        settings=settings,
        pitch_mask=_bools(sd["pitchMask"], "settings.pitchMask"),
        rest_masks=_lane_map(sd["restMasks"], "settings.restMasks", _bools),
        controls=controls_from_dict(d["effectiveControls"],
                                    variation=_num(sd["variation"], "settings.variation")),
        seed=seed_from_str(d["seed"]),
        locks=tuple(_str(v, "locks") for v in _list(d["locks"], "locks")),
        active_snapshot_ref=(_str(d["activeSnapshotRef"], "activeSnapshotRef")
                             if "activeSnapshotRef" in d else None),
        active_snapshot=snapshot_from_dict(d["activeSnapshot"]) if "activeSnapshot" in d else None,
        ranges=_lane_map(d["ranges"], "ranges", _range_from) if "ranges" in d else None,
        pad_voice_limit=_int(d["padVoiceLimit"], "padVoiceLimit") if "padVoiceLimit" in d else None,
        force_steps=(tuple(_int(v, "forceSteps") for v in _list(d["forceSteps"], "forceSteps"))
                     if "forceSteps" in d else None),
        step_mask=_bools(d["stepMask"], "stepMask") if "stepMask" in d else None,
        channels=_lane_map(d["routing"], "routing", _int) if "routing" in d else None,
        held_notes=tuple(held),
    )


# --- persisted device state (spec §8, v1.1 Revert) ------------------------------
MAX_STATE_BYTES = 640 * 1024
_STATE_KEYS = {"schemaVersion", "instanceId", "activeRevision", "controlRevision", "configRevision",
               "activeSnapshot", "previousSnapshot", "manualOverlay", "pendingSettings", "checksum"}


@dataclass(frozen=True)
class DeviceState:
    instance_id: str
    active_snapshot: Snapshot
    previous_snapshot: Optional[Snapshot]          # None on a fresh device: Revert unavailable
    manual_overlay: EffectiveControls
    pending_settings: Optional[Settings] = None
    active_revision: int = 0
    control_revision: int = 0
    config_revision: int = 0
    schema_version: int = SCHEMA_VERSION


def device_state_to_dict(st: DeviceState, *, include_checksum: bool = True) -> Dict[str, Any]:
    d: Dict[str, Any] = {
        "schemaVersion": st.schema_version, "instanceId": st.instance_id,
        "activeRevision": st.active_revision, "controlRevision": st.control_revision,
        "configRevision": st.config_revision,
        "activeSnapshot": snapshot_to_dict(st.active_snapshot),
        "previousSnapshot": (snapshot_to_dict(st.previous_snapshot)
                             if st.previous_snapshot is not None else None),
        "manualOverlay": controls_to_dict(st.manual_overlay),
        "pendingSettings": (settings_to_dict(st.pending_settings)
                            if st.pending_settings is not None else None),
    }
    return with_checksum(d) if include_checksum else d


def device_state_from_dict(d: Any, *, verify: bool = True) -> DeviceState:
    d = migrate(_obj(d, "deviceState"))
    d = _obj(d, "deviceState", _STATE_KEYS, tuple(_STATE_KEYS - {"checksum"}))
    if verify and "checksum" in d:
        verify_checksum(d)
    prev = d["previousSnapshot"]
    pend = d["pendingSettings"]
    return DeviceState(
        schema_version=_int(d["schemaVersion"], "schemaVersion"),
        instance_id=_str(d["instanceId"], "instanceId"),
        active_revision=_int(d["activeRevision"], "activeRevision"),
        control_revision=_int(d["controlRevision"], "controlRevision"),
        config_revision=_int(d["configRevision"], "configRevision"),
        active_snapshot=snapshot_from_dict(d["activeSnapshot"]),
        previous_snapshot=snapshot_from_dict(prev) if prev is not None else None,
        manual_overlay=controls_from_dict(d["manualOverlay"]),
        pending_settings=settings_from_dict(pend, "pendingSettings") if pend is not None else None,
    )


__all__ += ["DeviceState", "device_state_to_dict", "device_state_from_dict", "MAX_STATE_BYTES"]
