"""Hard validation (spec §5.2) for snapshots, requests and provider output.

Everything here runs without the host. Checks that need a real Bitwig run
(sample-accurate output, MIDI monitor routing, queue/transport behaviour,
revision staleness) belong to the host adapter / job coordinator.

``validate_snapshot`` returns a list of :class:`Violation`; an empty list
means the snapshot passed. Rendered-event checks use
``genesis_core.render.render`` (imported lazily); pass ``events=`` to check a
specific event list instead, or ``render_events=False`` to skip them.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .types import (
    ALGORITHM_VERSION, ALLOWED_TEMPLATES, BANK_RESOLUTION_TICKS, BAR_TICKS, CELLS_PER_BAR,
    DIVISION_TICKS, GENRES, LATTICE_TICKS, MAX_DURATION,
    MAX_EVENTS_PER_PHRASE, MIN_DURATION, PHRASE_BARS_ALLOWED, SCHEMA_VERSION, EffectiveControls,
    Lane, NoteEvent, RequestKind, Snapshot,
)

__all__ = [
    "Violation", "validate_snapshot", "validate_request", "validate_snapshot_document",
    "validate_recipe", "validate_review", "schema_violations", "load_schema", "master_onsets",
    "SCHEMA_NAMES", "SCHEMA_DIR",
]

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "contracts" / "schemas"
SCHEMA_NAMES = ("request", "snapshot", "note_event", "recipe", "review", "job_status", "device_state")
UINT64_MAX = 2**64 - 1
_UUID_HEX = set("0123456789abcdef")


@dataclass(frozen=True)
class Violation:
    code: str
    message: str
    lane: Optional[str] = None
    tick: Optional[int] = None


# --- JSON Schema -----------------------------------------------------------------
def load_schema(name: str) -> Dict[str, Any]:
    with open(SCHEMA_DIR / f"{name}.v1.json", encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=None)
def _validator(name: str):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    resources = []
    for n in SCHEMA_NAMES:
        sch = load_schema(n)
        resources.append((sch["$id"], Resource.from_contents(sch)))
    registry = Registry().with_resources(resources)
    schema = load_schema(name)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, registry=registry)


def schema_violations(name: str, doc: Any) -> List[Violation]:
    """Validate ``doc`` against contracts/schemas/<name>.v1.json."""
    out = []
    for err in sorted(_validator(name).iter_errors(doc), key=lambda e: list(e.absolute_path)):
        path = "/".join(str(p) for p in err.absolute_path)
        out.append(Violation("SCHEMA", f"{name}: /{path}: {err.message[:300]}"))
    return out


# --- helpers ---------------------------------------------------------------------
def _finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _in(x: Any, lo: float, hi: float) -> bool:
    return _finite(x) and lo <= x <= hi


def _is_uuid(s: Any) -> bool:
    if not isinstance(s, str) or len(s) != 36:
        return False
    parts = s.split("-")
    return [len(p) for p in parts] == [8, 4, 4, 4, 12] and all(c in _UUID_HEX for c in "".join(parts))


class _V:
    def __init__(self) -> None:
        self.items: List[Violation] = []

    def add(self, code: str, msg: str, lane: Any = None, tick: Optional[int] = None) -> None:
        if isinstance(lane, Lane):
            lane = lane.value
        self.items.append(Violation(code, msg, lane, tick))

    def check(self, ok: bool, code: str, msg: str, lane: Any = None, tick: Optional[int] = None) -> bool:
        if not ok:
            self.add(code, msg, lane, tick)
        return ok


def _lane_key(k: Any) -> Optional[Lane]:
    try:
        return Lane(k)
    except ValueError:
        return None


def _full_mask(mask: Sequence[bool], n: int) -> Tuple[bool, ...]:
    """Expand a bar mask to ``n`` bars: empty = all allowed; shorter masks tile
    (bar index mod len), matching the engine's ``gates.bar_allowed``."""
    if not len(mask):
        return (True,) * n
    return tuple(mask[i % len(mask)] for i in range(n))


def _mask_len_ok(length: int, bars: int) -> bool:
    """Bar masks are per bar (len == phraseBars) or a repeating group whose length divides it."""
    return length == 0 or (length <= bars and bars % length == 0)


def _rest_mask(snapshot: Snapshot, lane: Lane) -> Tuple[bool, ...]:
    bars = snapshot.settings.phrase_bars
    m = snapshot.constraints.rest_masks.get(lane, ())
    return _full_mask(m, bars)


def _allowed_pcs(snapshot: Snapshot) -> set:
    s = snapshot.settings
    mask = snapshot.constraints.pitch_mask
    return {(s.root + iv) % 12 for i, iv in enumerate(s.scale) if i < len(mask) and mask[i]}


def _scale_pcs(snapshot: Snapshot) -> set:
    return {(snapshot.settings.root + iv) % 12 for iv in snapshot.settings.scale}


def _euclid(i: int, steps: int, pulses: int, rotation: int) -> bool:
    return (((i - rotation) % steps) * pulses) % steps < pulses


def master_onsets(snapshot: Snapshot, controls: Optional[EffectiveControls] = None, *,
                  honor_force_when_silent: bool = False) -> List[int]:
    """Master onset ticks in one phrase (spec §4.2), after force steps and step mask.

    Effective pulses == 0 is the master stop and wins over force-on unless
    ``honor_force_when_silent`` (used for lenient provenance checks).
    """
    from .hashing import effective_rhythm
    r = effective_rhythm(snapshot.rhythm, controls)
    B = snapshot.settings.phrase_bars * BAR_TICKS
    n, p, rot, div = r.steps, r.pulses, r.rotation, r.division_ticks
    if n <= 0 or div <= 0:
        return []
    fs, sm = r.force_steps, snapshot.constraints.step_mask
    out = []
    for t in range(0, B, div):
        i = (t // div) % n
        on = _euclid(i, n, p, rot)
        if i < len(fs):
            on = True if fs[i] == 1 else False if fs[i] == -1 else on
        if p == 0 and not honor_force_when_silent:
            on = False
        if sm and i < len(sm) and not sm[i]:
            on = False
        if on:
            out.append(t)
    return out


# --- structural checks -----------------------------------------------------------
def _check_settings(v: _V, s) -> bool:
    ok = True
    ok &= v.check(s.genre in GENRES, "ENUM", f"settings.genre {s.genre!r} not allowed")
    ok &= v.check(isinstance(s.custom_genre, str) and len(s.custom_genre) <= 1000,
                  "RANGE", "settings.customGenre must be a string of at most 1000 characters")
    if s.genre == "Custom":
        v.check(bool(s.custom_genre.strip()), "CUSTOM_GENRE_EMPTY", "Custom genre requires customGenre text")
    ok &= v.check(_is_int(s.root) and 0 <= s.root <= 11, "RANGE", "settings.root must be 0..11")
    sc = tuple(s.scale)
    scale_ok = (len(sc) >= 1 and all(_is_int(x) and 0 <= x <= 11 for x in sc)
                and list(sc) == sorted(set(sc)) and sc[0] == 0)
    ok &= v.check(scale_ok, "SCALE", "settings.scale must be unique sorted 0..11 starting with 0")
    ok &= v.check(s.phrase_bars in PHRASE_BARS_ALLOWED, "ENUM", "settings.phraseBars must be 2/4/8/16")
    return ok


def _check_constraints(v: _V, snap: Snapshot, k: int, bars: int) -> None:
    c = snap.constraints
    v.check(len(c.pitch_mask) == k and all(isinstance(b, bool) for b in c.pitch_mask),
            "MASK_LENGTH", f"constraints.pitchMask length {len(c.pitch_mask)} != scale length {k}")
    for key, m in c.rest_masks.items():
        lane = _lane_key(key)
        if lane is None:
            v.add("UNKNOWN_LANE", f"constraints.restMasks has unknown lane {key!r}")
            continue
        v.check(len(m) > 0 and _mask_len_ok(len(m), bars), "MASK_LENGTH",
                f"restMasks.{lane.value} length {len(m)} must equal or divide phraseBars {bars}", lane)
    v.check(len(c.step_mask) in (0, snap.rhythm.steps), "MASK_LENGTH",
            f"constraints.stepMask length must be 0 or steps ({snap.rhythm.steps})")
    chans = {}
    for lane in Lane:
        ch = c.channels.get(lane)
        if not v.check(ch is not None, "ROUTING", f"no channel for lane {lane.value}", lane):
            continue
        v.check(_is_int(ch) and 1 <= ch <= 16, "ROUTING", f"channel {ch!r} not in 1..16", lane)
        chans.setdefault(ch, []).append(lane.value)
    for ch, lanes in chans.items():
        v.check(len(lanes) == 1, "ROUTING", f"channel {ch} shared by lanes {lanes}")
    for key in c.channels:
        v.check(_lane_key(key) is not None, "UNKNOWN_LANE", f"constraints.channels unknown lane {key!r}")
    lat = getattr(c, "latency_offsets_ms", {}) or {}
    for key, ms in lat.items():
        lane = _lane_key(key)
        v.check(lane is not None, "UNKNOWN_LANE", f"constraints.latencyOffsetMs unknown lane {key!r}")
        v.check(_is_int(ms) and -100 <= ms <= 100, "LATENCY_RANGE",
                f"latency offset {ms!r} ms outside -100..+100", lane)
    for lane in Lane:
        rg = c.ranges.get(lane)
        if not v.check(rg is not None and len(rg) == 2, "RANGE", f"no range for lane {lane.value}", lane):
            continue
        lo, hi = rg
        v.check(_is_int(lo) and _is_int(hi) and 0 <= lo <= hi <= 127, "RANGE",
                f"range {tuple(rg)} invalid", lane)
    v.check(_is_int(c.pad_voice_limit) and 1 <= c.pad_voice_limit <= 3, "RANGE",
            "constraints.padVoiceLimit must be 1..3")
    v.check(isinstance(c.chromatic_tension, bool), "TYPE", "constraints.chromaticTension must be bool")
    v.check(all(isinstance(x, str) and 0 < len(x) <= 128 for x in c.locks), "RANGE", "invalid lock id")
    v.check(len(set(c.locks)) == len(c.locks), "DUPLICATE", "duplicate lock ids")


def _check_pitch(v: _V, snap: Snapshot, k: int, bars: int, generated_bank: bool) -> None:
    p, c, s = snap.pitch, snap.constraints, snap.settings
    v.check(p.bank_resolution_ticks == BANK_RESOLUTION_TICKS, "RANGE", "bankResolutionTicks must be 10")
    expected = bars * CELLS_PER_BAR
    v.check(len(p.bank) == expected, "BANK_LENGTH", f"bank length {len(p.bank)} != {expected}")
    scale_pcs = _scale_pcs(snap)
    allowed = _allowed_pcs(snap)
    bad_range = bad_scale = bad_mask = 0
    for i, cell in enumerate(p.bank):
        if not (_is_int(cell) and 0 <= cell <= 127):
            if bad_range < 3:
                v.add("BANK_CELL_RANGE", f"bank[{i}]={cell!r} not MIDI 0..127", tick=i * BANK_RESOLUTION_TICKS)
            bad_range += 1
            continue
        if not c.chromatic_tension and cell % 12 not in scale_pcs:
            if bad_scale < 3:
                v.add("BANK_CELL_SCALE", f"bank[{i}]={cell} not in key/scale", tick=i * BANK_RESOLUTION_TICKS)
            bad_scale += 1
        elif generated_bank and allowed and cell % 12 in scale_pcs and cell % 12 not in allowed:
            if bad_mask < 3:
                v.add("BANK_CELL_MASK", f"bank[{i}]={cell} uses a masked scale degree",
                      tick=i * BANK_RESOLUTION_TICKS)
            bad_mask += 1
    for code, n in (("BANK_CELL_RANGE", bad_range), ("BANK_CELL_SCALE", bad_scale), ("BANK_CELL_MASK", bad_mask)):
        if n > 3:
            v.add(code, f"... {n - 3} more {code} cells")
    dw = p.degree_weights
    v.check(len(dw) == k, "LENGTH", f"degreeWeights length {len(dw)} != scale length {k}")
    v.check(all(_in(w, 0, 1) for w in dw), "RANGE", "degreeWeights must be finite in [0,1]")
    if any(c.pitch_mask) and len(dw) == k and all(_finite(w) for w in dw):
        v.check(any(w > 0 for w, m in zip(dw, c.pitch_mask) if m), "ZERO_PROBABILITY",
                "all degree weights of enabled degrees are zero")
    if p.transition_factors is not None:
        tf = p.transition_factors
        v.check(len(tf) == k and all(len(r) == k for r in tf), "LENGTH", "transitionFactors must be KxK")
        v.check(all(_in(x, 0, 2) for r in tf for x in r), "RANGE", "transitionFactors must be finite in [0,2]")
    v.check(_in(p.octave_up_probability, 0, 1), "RANGE", "octaveUpProbability must be in [0,1]")
    v.check(_is_int(p.anchor) and 0 <= p.anchor <= 127, "RANGE", "anchor must be MIDI 0..127")
    v.check(_is_int(p.pitch_seed) and 0 <= p.pitch_seed <= UINT64_MAX, "RANGE", "pitchSeed must be uint64")
    B = bars * BAR_TICKS
    for key in p.lane_rules:
        v.check(_lane_key(key) is not None, "UNKNOWN_LANE", f"pitch.laneRules unknown lane {key!r}")
    for lane in Lane:
        r = p.lane_rules.get(lane)
        if not v.check(r is not None, "MISSING_LANE", f"pitch.laneRules missing {lane.value}", lane):
            continue
        v.check(_is_int(r.low) and _is_int(r.high) and 0 <= r.low <= r.high <= 127, "RANGE",
                f"lane pitch range {r.low}..{r.high} invalid", lane)
        crange = c.ranges.get(lane)
        if crange and _is_int(r.low) and _is_int(r.high):
            v.check(crange[0] <= r.low and r.high <= crange[1], "REGISTER",
                    f"lane rule range {r.low}..{r.high} outside user range {tuple(crange)}", lane)
        v.check(_is_int(r.offset_ticks) and 0 <= r.offset_ticks < B, "RANGE",
                "offsetTicks must be in [0, phrase)", lane)
        for key, prob in r.transform_probs:
            ok_key = key == "third" or (isinstance(key, str) and key.isdigit() and 0 <= int(key) <= 24)
            v.check(ok_key, "ENUM", f"unknown transform {key!r}", lane)
            v.check(_in(prob, 0, 1), "RANGE", f"transform {key!r} probability must be in [0,1]", lane)
        v.check(_is_int(r.pad_voices) and 1 <= r.pad_voices <= 3, "RANGE", "padVoices must be 1..3", lane)
        if lane is Lane.PAD and _is_int(r.pad_voices):
            v.check(r.pad_voices <= c.pad_voice_limit, "VOICE_LIMIT",
                    f"padVoices {r.pad_voices} exceeds padVoiceLimit {c.pad_voice_limit}", lane)
        v.check(_in(r.prefer_root_fifth, 0, 1), "RANGE", "preferRootFifth must be in [0,1]", lane)
        v.check(all(_is_int(d) and 0 <= d < k for d in r.harmonic_anchor), "RANGE",
                "harmonicAnchor degrees must be 0..K-1", lane)


def _check_rhythm(v: _V, snap: Snapshot, bars: int) -> None:
    r = snap.rhythm
    v.check(_is_int(r.steps) and 4 <= r.steps <= 32, "RANGE", "rhythm.steps must be 4..32")
    v.check(_is_int(r.pulses) and 0 <= r.pulses <= r.steps, "RANGE", "rhythm.pulses must be 0..steps")
    v.check(_is_int(r.rotation) and 0 <= r.rotation < max(r.steps, 1), "RANGE",
            "rhythm.rotation must be 0..steps-1")
    v.check(r.division_ticks in DIVISION_TICKS.values(), "ENUM", f"divisionTicks {r.division_ticks!r} not allowed")
    v.check(_is_int(r.rhythm_seed) and 0 <= r.rhythm_seed <= UINT64_MAX, "RANGE", "rhythmSeed must be uint64")
    v.check(len(r.force_steps) in (0, r.steps), "LENGTH", "forceSteps length must be 0 or steps")
    v.check(all(x in (-1, 0, 1) and _is_int(x) for x in r.force_steps), "ENUM", "forceSteps values must be -1/0/1")
    for key in r.lane_gates:
        v.check(_lane_key(key) is not None, "UNKNOWN_LANE", f"rhythm.laneGates unknown lane {key!r}")
    for lane in Lane:
        g = r.lane_gates.get(lane)
        if not v.check(g is not None, "MISSING_LANE", f"rhythm.laneGates missing {lane.value}", lane):
            continue
        v.check(g.template in ALLOWED_TEMPLATES[lane], "TEMPLATE",
                f"template {getattr(g.template, 'value', g.template)!r} not allowed for {lane.value}", lane)
        v.check(_is_int(g.window_ticks) and 0 <= g.window_ticks <= 960, "RANGE", "windowTicks must be 0..960", lane)
        v.check(_is_int(g.delay_ticks) and 0 <= g.delay_ticks <= 1920, "RANGE", "delayTicks must be 0..1920", lane)
        for name in ("chance", "chance_q16", "activity"):
            v.check(_in(getattr(g, name), 0, 1), "RANGE", f"{name} must be finite in [0,1]", lane)
        v.check(_is_int(g.duration_ticks) and (g.duration_ticks == 0 or
                                               MIN_DURATION <= g.duration_ticks <= MAX_DURATION), "RANGE",
                "durationTicks must be 0 (lane default) or 10..3840", lane)
        v.check(_is_int(g.velocity) and 1 <= g.velocity <= 127, "RANGE", "velocity must be 1..127", lane)
        v.check(_is_int(g.accent_velocity) and 1 <= g.accent_velocity <= 127, "RANGE",
                "accentVelocity must be 1..127", lane)
        v.check(_mask_len_ok(len(g.suggested_bar_mask), bars), "MASK_LENGTH",
                "suggestedBarMask length must be 0 or equal/divide phraseBars", lane)


# --- request-relative checks -----------------------------------------------------
def _norm_rest(masks: Mapping, bars: int) -> Dict[Lane, Tuple[bool, ...]]:
    return {lane: _full_mask(tuple(masks.get(lane, ())), bars) for lane in Lane}


def _norm_force(fs: Sequence[int], steps: int) -> Tuple[int, ...]:
    return tuple(fs) if len(fs) else (0,) * steps


def _lock_value(d: Mapping, lock: str) -> Tuple[bool, Any]:
    parts = lock.split(".")
    if not parts:
        return False, None
    if len(parts) >= 3 and parts[1] == "lane" and parts[0] in ("pitch", "rhythm"):
        sub = "laneRules" if parts[0] == "pitch" else "laneGates"
        parts = [parts[0], sub] + parts[2:]
    cur: Any = d
    for p in parts:
        if isinstance(cur, Mapping) and p in cur:
            cur = cur[p]
        else:
            return False, None
    return True, cur


def _check_against_request(v: _V, snap: Snapshot, request, frozen_pitch_hash, frozen_rhythm_hash) -> None:
    from .hashing import pitch_sha256, rhythm_sha256
    from .serialize import snapshot_to_dict

    kind = RequestKind(request.kind)
    active = request.active_snapshot
    s, rs = snap.settings, request.settings
    v.check(snap.request_id == request.request_id, "REQUEST_MISMATCH", "snapshot.requestId != request.requestId")
    v.check(snap.parent_revision == request.active_revision, "REVISION_MISMATCH",
            "snapshot.parentRevision != request.activeRevision")
    for name in ("genre", "custom_genre", "root", "scale", "phrase_bars"):
        v.check(getattr(s, name) == getattr(rs, name), "SETTINGS_MISMATCH",
                f"settings.{name} differs from the request")
    if active is not None and kind is not RequestKind.COMPOSITION:
        for name in ("root", "scale", "phrase_bars"):
            v.check(getattr(s, name) == getattr(active.settings, name), "STRUCTURAL_CHANGE",
                    f"settings.{name} changed; structural changes require New Composition")
    c = snap.constraints
    bars = s.phrase_bars
    v.check(tuple(c.pitch_mask) == tuple(request.pitch_mask), "CONSTRAINT_MUTATION",
            "pitchMask differs from the request")
    v.check(_norm_rest(c.rest_masks, bars) == _norm_rest(request.rest_masks, bars), "CONSTRAINT_MUTATION",
            "user restMasks differ from the request")
    v.check(set(c.locks) == set(request.locks), "CONSTRAINT_MUTATION", "locks differ from the request")
    ac = active.constraints if active is not None else None
    exp_channels = request.channels if request.channels is not None else (ac.channels if ac else None)
    if exp_channels is not None:
        v.check({Lane(k): x for k, x in c.channels.items()} == {Lane(k): x for k, x in exp_channels.items()},
                "ROUTING_MUTATION", "routing differs from the active routing")
    exp_ranges = request.ranges if request.ranges is not None else (ac.ranges if ac else None)
    if exp_ranges is not None:
        v.check({Lane(k): tuple(x) for k, x in c.ranges.items()} ==
                {Lane(k): tuple(x) for k, x in exp_ranges.items()},
                "CONSTRAINT_MUTATION", "lane ranges differ from the request/active snapshot")
    exp_pvl = request.pad_voice_limit if request.pad_voice_limit is not None else (ac.pad_voice_limit if ac else None)
    if exp_pvl is not None:
        v.check(c.pad_voice_limit == exp_pvl, "CONSTRAINT_MUTATION", "padVoiceLimit differs")
    exp_sm = request.step_mask if request.step_mask is not None else (ac.step_mask if ac else None)
    if exp_sm is not None:
        v.check(tuple(c.step_mask) == tuple(exp_sm), "CONSTRAINT_MUTATION", "stepMask differs")
    if ac is not None:
        v.check(c.chromatic_tension == ac.chromatic_tension, "CONSTRAINT_MUTATION", "chromaticTension differs")
    exp_fs = request.force_steps if request.force_steps is not None else (
        active.rhythm.force_steps if active is not None else None)
    if exp_fs is not None:
        v.check(_norm_force(snap.rhythm.force_steps, snap.rhythm.steps) ==
                _norm_force(exp_fs, snap.rhythm.steps), "FORCE_STEPS_MUTATION",
                "explicitly forced master steps changed")
    if not any(request.pitch_mask):
        v.add("GENERATION_DISABLED", "no pitch degree enabled; generation is disabled")
    # frozen domains
    if frozen_pitch_hash is None and kind is RequestKind.RHYTHM and active is not None:
        frozen_pitch_hash = pitch_sha256(active)
    if frozen_rhythm_hash is None and kind is RequestKind.MELODY and active is not None:
        frozen_rhythm_hash = rhythm_sha256(active)
    _check_frozen(v, snap, frozen_pitch_hash, frozen_rhythm_hash)
    # locks: compare locked field paths with the active snapshot
    if active is not None:
        da, dc = snapshot_to_dict(active), snapshot_to_dict(snap)
        for lock in request.locks:
            if lock in ("pitch", "rhythm"):
                h = pitch_sha256 if lock == "pitch" else rhythm_sha256
                v.check(h(snap) == h(active), "LOCK_VIOLATED", f"locked domain {lock!r} changed")
                continue
            fa, va = _lock_value(da, lock)
            fc, vc = _lock_value(dc, lock)
            if fa and fc:
                v.check(va == vc, "LOCK_VIOLATED", f"locked field {lock!r} changed")


def _check_frozen(v: _V, snap: Snapshot, frozen_pitch_hash, frozen_rhythm_hash) -> None:
    from .hashing import pitch_sha256, rhythm_sha256
    if frozen_pitch_hash is not None:
        v.check(pitch_sha256(snap) == frozen_pitch_hash, "FROZEN_PITCH_CHANGED",
                "pitch domain hash differs from the frozen pitch hash")
    if frozen_rhythm_hash is not None:
        v.check(rhythm_sha256(snap) == frozen_rhythm_hash, "FROZEN_RHYTHM_CHANGED",
                "rhythm domain hash differs from the frozen rhythm hash")


# --- rendered events ---------------------------------------------------------------
def _render(snapshot: Snapshot, controls: Optional[EffectiveControls]):
    try:
        from .render import render  # lazy: owned by the engine package
    except ImportError:
        return None
    return list(render(snapshot, controls))


def _check_events(v: _V, snap: Snapshot, events: Sequence[NoteEvent],
                  controls: Optional[EffectiveControls]) -> None:
    s, c = snap.settings, snap.constraints
    bars = s.phrase_bars
    B = bars * BAR_TICKS
    scale_pcs, allowed_pcs = _scale_pcs(snap), _allowed_pcs(snap)
    v.check(len(events) <= MAX_EVENTS_PER_PHRASE, "EVENT_BUDGET",
            f"{len(events)} events exceed {MAX_EVENTS_PER_PHRASE}")
    keys = []
    for e in events:
        try:
            keys.append(e.sort_key())
        except ValueError:
            keys.append(None)
    if None not in keys:
        v.check(keys == sorted(keys), "EVENT_ORDER", "events are not in canonical sorted order")
    master_lenient = set(master_onsets(snap, controls, honor_force_when_silent=True))
    master_strict = master_onsets(snap, controls)
    if not master_lenient:
        v.check(not events, "PROVENANCE", "events rendered although the master has no onsets")
    per_lane: Dict[Lane, List[NoteEvent]] = {lane: [] for lane in Lane}
    reported = set()

    def once(code, msg, lane=None, tick=None):
        key = (code, lane)
        if key in reported:
            return
        reported.add(key)
        v.add(code, msg, lane, tick)

    for e in events:
        lane = _lane_key(e.lane)
        if lane is None:
            once("UNKNOWN_LANE", f"event with unknown lane {e.lane!r}", None, e.tick)
            continue
        per_lane[lane].append(e)
        if not (_is_int(e.tick) and 0 <= e.tick < B):
            once("EVENT_TICK", f"tick {e.tick} outside [0,{B})", lane, e.tick)
            continue
        if not (_is_int(e.duration) and MIN_DURATION <= e.duration <= min(MAX_DURATION, B - e.tick)):
            once("EVENT_DURATION", f"duration {e.duration} outside [10, min(3840, B-tick)] (crosses phrase end?)",
                 lane, e.tick)
        if not (_is_int(e.velocity) and 1 <= e.velocity <= 127):
            once("EVENT_VELOCITY", f"velocity {e.velocity} outside 1..127", lane, e.tick)
        if not (_is_int(e.pitch) and 0 <= e.pitch <= 127):
            once("EVENT_PITCH", f"pitch {e.pitch} outside 0..127", lane, e.tick)
            continue
        if e.channel != c.channels.get(lane):
            once("EVENT_CHANNEL", f"channel {e.channel} != routed channel {c.channels.get(lane)}", lane, e.tick)
        vmax = c.pad_voice_limit if lane is Lane.PAD else 1
        if not (_is_int(e.voice_index) and 0 <= e.voice_index < vmax):
            once("EVENT_VOICE_INDEX", f"voiceIndex {e.voice_index} outside 0..{vmax - 1}", lane, e.tick)
        rg = c.ranges.get(lane)
        if rg and not rg[0] <= e.pitch <= rg[1]:
            once("EVENT_REGISTER", f"pitch {e.pitch} outside lane range {tuple(rg)}", lane, e.tick)
        pc = e.pitch % 12
        if pc in scale_pcs:
            if pc not in allowed_pcs:
                once("EVENT_PITCH_MASK", f"pitch {e.pitch} uses a masked scale degree", lane, e.tick)
        elif not c.chromatic_tension:
            once("EVENT_SCALE", f"pitch {e.pitch} not in key/scale", lane, e.tick)
        rest = _rest_mask(snap, lane)
        if _is_int(e.duration) and e.duration > 0:
            first, last = e.tick // BAR_TICKS, min((e.tick + e.duration - 1) // BAR_TICKS, bars - 1)
            if not all(rest[b] for b in range(first, last + 1) if b < len(rest)):
                once("EVENT_REST_WINDOW", "note sounds inside or crosses into a user rest window", lane, e.tick)
        if e.tick % LATTICE_TICKS:
            once("PROVENANCE", f"onset {e.tick} is off the {LATTICE_TICKS}-tick derivation lattice", lane, e.tick)
        if lane is Lane.MELODY and e.tick not in master_lenient:
            once("PROVENANCE", f"melody onset {e.tick} is not a master onset", lane, e.tick)
    if not any(c.pitch_mask):
        v.check(not events, "PITCH_MASK_EMPTY", "notes rendered although every pitch degree is disabled")

    for lane, evs in per_lane.items():
        seen = set()
        for e in evs:
            k = (e.tick, e.pitch)
            if k in seen:
                once("DUPLICATE_PITCH", f"pitch {e.pitch} doubled at tick {e.tick}", lane, e.tick)
            seen.add(k)
        # sweep: voice limit and overlapping identical pitches (note lifecycle)
        limit = c.pad_voice_limit if lane is Lane.PAD else 1
        bounds = []
        for e in evs:
            if _is_int(e.tick) and _is_int(e.duration):
                bounds.append((e.tick + e.duration, 0, e))   # offs before ons at equal tick
                bounds.append((e.tick, 1, e))
        bounds.sort(key=lambda b: (b[0], b[1]))
        sounding: Dict[int, int] = {}
        n = 0
        for t, is_on, e in bounds:
            if is_on:
                n += 1
                sounding[e.pitch] = sounding.get(e.pitch, 0) + 1
                if n > limit:
                    once("VOICE_LIMIT", f"{n} simultaneous notes exceed limit {limit}", lane, t)
                if sounding[e.pitch] > 1:
                    once("NOTE_OVERLAP", f"pitch {e.pitch} retriggered while still sounding", lane, t)
            else:
                n -= 1
                sounding[e.pitch] -= 1

    # melody must play when the master has pulses and user constraints allow it
    rest = _rest_mask(snap, Lane.MELODY)
    playable = [t for t in master_strict if rest[t // BAR_TICKS]]
    rg = c.ranges.get(Lane.MELODY)
    range_ok = bool(rg) and any(p % 12 in allowed_pcs for p in range(rg[0], rg[1] + 1))
    if playable and allowed_pcs and range_ok:
        v.check(bool(per_lane[Lane.MELODY]), "MELODY_SILENT",
                "master has playable pulses but melody produced no notes", Lane.MELODY)


# --- public API --------------------------------------------------------------------
def validate_snapshot(snapshot: Snapshot, *, request=None, frozen_pitch_hash: Optional[str] = None,
                      frozen_rhythm_hash: Optional[str] = None,
                      controls: Optional[EffectiveControls] = None,
                      events: Optional[Sequence[NoteEvent]] = None,
                      event_schedule: Optional[Sequence[NoteEvent]] = None,
                      render_events: bool = True, require_render: bool = False) -> List[Violation]:
    """Hard-validate a snapshot (spec §5.2). Empty list = pass.

    request             GenerationRequest (serialize.request_from_dict) or wire dict.
                        Enables settings/constraint immutability, routing, locks and
                        frozen-domain checks for the request kind.
    frozen_*_hash       explicit frozen hashes ("sha256:..."); checked whenever given.
    controls            knob overlay used for rendering / master computation.
    events              events to check instead of calling render().
    event_schedule      derived cache to compare with the reference render (parity).
    require_render      report RENDER_UNAVAILABLE when the engine is missing.
    """
    v = _V()
    if request is not None and isinstance(request, Mapping):
        from .serialize import request_from_dict
        request = request_from_dict(request)
    v.check(snapshot.schema_version == SCHEMA_VERSION, "SCHEMA_VERSION",
            f"schemaVersion {snapshot.schema_version} unsupported")
    v.check(snapshot.algorithm_version == ALGORITHM_VERSION, "ALGORITHM_VERSION",
            f"algorithmVersion {snapshot.algorithm_version!r} != {ALGORITHM_VERSION!r}")
    v.check(_is_uuid(snapshot.generation_id), "FORMAT", "generationId must be a lowercase UUID")
    v.check(snapshot.request_id == "" or _is_uuid(snapshot.request_id), "FORMAT",
            "requestId must be empty or a lowercase UUID")
    v.check(_is_int(snapshot.parent_revision) and 0 <= snapshot.parent_revision <= 2**53 - 1,
            "RANGE", "parentRevision out of range")
    if not _check_settings(v, snapshot.settings):
        return v.items  # downstream checks depend on a sane key/scale/length
    k, bars = len(snapshot.settings.scale), snapshot.settings.phrase_bars
    generated_bank = request is not None and RequestKind(request.kind) is not RequestKind.RHYTHM
    _check_constraints(v, snapshot, k, bars)
    _check_pitch(v, snapshot, k, bars, generated_bank)
    _check_rhythm(v, snapshot, bars)
    structural_ok = not v.items
    if request is not None:
        _check_against_request(v, snapshot, request, frozen_pitch_hash, frozen_rhythm_hash)
    else:
        _check_frozen(v, snapshot, frozen_pitch_hash, frozen_rhythm_hash)
    if not structural_ok:
        return v.items  # never render a structurally invalid snapshot
    if events is None and (render_events or event_schedule is not None):
        try:
            events = _render(snapshot, controls)
        except Exception as exc:  # engine bug: report, never raise into the coordinator
            v.add("RENDER_ERROR", f"render failed: {type(exc).__name__}: {exc}"[:300])
            return v.items
        if events is None and (require_render or event_schedule is not None):
            v.add("RENDER_UNAVAILABLE", "genesis_core.render is not available")
    if events is not None:
        if event_schedule is not None:
            v.check(tuple(event_schedule) == tuple(events), "RENDER_PARITY",
                    "eventSchedule cache differs from the reference render")
        _check_events(v, snapshot, events, controls)
    return v.items


def validate_snapshot_document(doc: Any, *, render_events: bool = True,
                               check_cache: bool = True) -> List[Violation]:
    """Schema + payload size + seeds + checksum/hashes + validate_snapshot.

    With ``check_cache`` (default) an embedded eventSchedule must equal the
    reference render (RENDER_PARITY; RENDER_UNAVAILABLE if the engine is missing)."""
    from .canonical import canonical_json
    from .serialize import (MAX_PAYLOAD_BYTES, SerializationError, parse_snapshot_document)
    out = schema_violations("snapshot", doc)
    if out:
        return out
    try:
        size = len(canonical_json(doc))
    except (TypeError, ValueError) as exc:
        return [Violation("FORMAT", f"not canonicalizable: {exc}")]
    if size > MAX_PAYLOAD_BYTES:
        return [Violation("PAYLOAD_TOO_LARGE", f"{size} bytes > {MAX_PAYLOAD_BYTES}")]
    out.extend(_seed_checks(doc["pitch"]["pitchSeed"], "pitch.pitchSeed"))
    out.extend(_seed_checks(doc["rhythm"]["rhythmSeed"], "rhythm.rhythmSeed"))
    if out:
        return out
    try:
        parsed = parse_snapshot_document(doc, verify=True)
    except SerializationError as exc:
        return [Violation("CHECKSUM" if "checksum" in str(exc) or "hash" in str(exc) else "FORMAT", str(exc))]
    out.extend(validate_snapshot(parsed.snapshot,
                                 event_schedule=parsed.event_schedule if check_cache else None,
                                 render_events=render_events))
    return out


def _seed_checks(seed: Any, what: str) -> List[Violation]:
    if isinstance(seed, str) and seed.isdigit() and int(seed) > UINT64_MAX:
        return [Violation("RANGE", f"{what} exceeds uint64")]
    return []


def validate_request(doc: Any) -> List[Violation]:
    """Schema + semantic validation of a request wire dict (spec §6.1, §5.2).

    Staleness of revisions is the job coordinator's responsibility.
    """
    from .canonical import canonical_json
    from .hashing import full_sha256
    from .serialize import MAX_PAYLOAD_BYTES, SerializationError, request_from_dict

    if not isinstance(doc, Mapping):
        return [Violation("SCHEMA", "request must be a JSON object")]
    try:
        size = len(canonical_json(doc))
    except (TypeError, ValueError) as exc:
        return [Violation("FORMAT", f"not canonicalizable: {exc}")]
    if size > MAX_PAYLOAD_BYTES:
        return [Violation("PAYLOAD_TOO_LARGE", f"{size} bytes > {MAX_PAYLOAD_BYTES}")]
    out = schema_violations("request", doc)
    if out:
        return out
    out.extend(_seed_checks(doc.get("seed"), "seed"))
    if "activeSnapshot" in doc:
        snap_doc = doc["activeSnapshot"]
        out.extend(_seed_checks(snap_doc["pitch"]["pitchSeed"], "activeSnapshot.pitch.pitchSeed"))
        out.extend(_seed_checks(snap_doc["rhythm"]["rhythmSeed"], "activeSnapshot.rhythm.rhythmSeed"))
    if out:
        return out
    try:
        req = request_from_dict(doc)
    except SerializationError as exc:
        return [Violation("FORMAT", str(exc))]
    v = _V()
    _check_settings(v, req.settings)
    s = req.settings
    v.check(len(req.pitch_mask) == len(s.scale), "MASK_LENGTH",
            f"settings.pitchMask length {len(req.pitch_mask)} != scale length {len(s.scale)}")
    for lane, m in req.rest_masks.items():
        v.check(len(m) == s.phrase_bars, "MASK_LENGTH",
                f"restMasks.{lane.value} length {len(m)} != phraseBars {s.phrase_bars}", lane)
    if not any(req.pitch_mask):
        v.add("GENERATION_DISABLED", "no pitch degree enabled; generation is disabled")
    ctl = req.controls
    active = req.active_snapshot
    steps = ctl.steps if ctl.steps is not None else (active.rhythm.steps if active else None)
    if ctl.rotation is not None and steps is not None:
        v.check(ctl.rotation < steps, "RANGE", f"effectiveControls.rotation {ctl.rotation} >= steps {steps}")
    if req.force_steps is not None and steps is not None:
        v.check(len(req.force_steps) in (0, steps), "LENGTH", "forceSteps length must be 0 or steps")
    if req.step_mask is not None and steps is not None:
        v.check(len(req.step_mask) in (0, steps), "MASK_LENGTH", "stepMask length must be 0 or steps")
    if req.channels is not None:
        chans = list(req.channels.values())
        v.check(len(set(chans)) == len(chans), "ROUTING", "routing channels must be unique per lane")
    if req.ranges is not None:
        for lane, (lo, hi) in req.ranges.items():
            v.check(lo <= hi, "RANGE", f"range {lo}..{hi} invalid", lane)
    # timing: arm on a bar boundary, reveal no earlier than one full (active) phrase later
    v.check(req.arm_tick % BAR_TICKS == 0, "ARM_TICK", "armTick must be on a bar boundary")
    active_bars = active.settings.phrase_bars if active is not None else s.phrase_bars
    v.check(req.earliest_reveal_tick % BAR_TICKS == 0, "REVEAL_TICK", "earliestRevealTick must be on a bar boundary")
    v.check(req.earliest_reveal_tick >= req.arm_tick + active_bars * BAR_TICKS, "REVEAL_TICK",
            "earliestRevealTick must be at least one active phrase after armTick")
    if active is not None:
        kind = RequestKind(req.kind)
        if kind is not RequestKind.COMPOSITION:
            for name in ("root", "scale", "phrase_bars"):
                v.check(getattr(s, name) == getattr(active.settings, name), "STRUCTURAL_CHANGE",
                        f"pending {name} differs from active; requires New Composition")
        if req.active_snapshot_ref is not None:
            v.check(req.active_snapshot_ref == full_sha256(active), "SNAPSHOT_REF_MISMATCH",
                    "activeSnapshotRef does not match the included activeSnapshot")
        for viol in validate_snapshot(active, render_events=False):
            v.add(viol.code, "activeSnapshot: " + viol.message, viol.lane, viol.tick)
    return v.items


def validate_recipe(doc: Any) -> List[Violation]:
    """Schema-check a planner recipe (kind-specific field whitelist included)."""
    return schema_violations("recipe", doc)


def validate_review(doc: Any, *, candidate_ids: Optional[Iterable[str]] = None,
                    kind: Optional[str] = None) -> List[Violation]:
    """Schema-check a reviewer response; optionally reject fabricated candidate ids
    and patches outside the mutable whitelist for ``kind``."""
    out = schema_violations("review", doc)
    if out:
        return out
    if candidate_ids is not None:
        known = set(candidate_ids)
        ids = list(doc["rankedCandidateIds"]) + [x["candidateId"] for x in doc["issues"]] + \
            [x["candidateId"] for x in doc["patches"]]
        for cid in ids:
            if cid not in known:
                out.append(Violation("UNKNOWN_CANDIDATE", f"candidate id {cid!r} was not provided"))
    if kind is not None:
        prefix = {"rhythm": ("rhythm.",), "melody": ("pitch.",), "composition": ("rhythm.", "pitch.")}[kind]
        for p in doc["patches"]:
            if not p["fieldId"].startswith(prefix):
                out.append(Violation("FIELD_NOT_MUTABLE", f"{p['fieldId']} not mutable for {kind}"))
    return out



def validate_device_state(doc: Any, *, render_events: bool = False) -> List[Violation]:
    """Validate persisted state before load (spec §8): schema, size, checksum, and
    validate_snapshot on the active and previous snapshots. A non-empty result
    means: load the deterministic starter bank and warn."""
    from .canonical import canonical_json
    from .serialize import (MAX_PAYLOAD_BYTES, MAX_STATE_BYTES, SerializationError,
                            device_state_from_dict)
    out = schema_violations("device_state", doc)
    if out:
        return out
    try:
        size = len(canonical_json(doc))
        snap_sizes = [len(canonical_json(doc[k])) for k in ("activeSnapshot", "previousSnapshot")
                      if doc[k] is not None]
    except (TypeError, ValueError) as exc:
        return [Violation("FORMAT", f"not canonicalizable: {exc}")]
    if size > MAX_STATE_BYTES or any(n > MAX_PAYLOAD_BYTES for n in snap_sizes):
        return [Violation("PAYLOAD_TOO_LARGE", "device state or embedded snapshot exceeds the limit")]
    for key in ("activeSnapshot", "previousSnapshot"):
        sd = doc[key]
        if sd is not None:
            out.extend(_seed_checks(sd["pitch"]["pitchSeed"], f"{key}.pitch.pitchSeed"))
            out.extend(_seed_checks(sd["rhythm"]["rhythmSeed"], f"{key}.rhythm.rhythmSeed"))
    if out:
        return out
    try:
        st = device_state_from_dict(doc, verify=True)
    except SerializationError as exc:
        return [Violation("CHECKSUM" if "checksum" in str(exc) else "FORMAT", str(exc))]
    v = _V()
    if st.pending_settings is not None:
        _check_settings(v, st.pending_settings)
    ov = st.manual_overlay
    if ov.rotation is not None and ov.steps is not None:
        v.check(ov.rotation < ov.steps, "RANGE", "manualOverlay.rotation >= steps")
    for name, snap in (("activeSnapshot", st.active_snapshot), ("previousSnapshot", st.previous_snapshot)):
        if snap is None:
            continue
        for viol in validate_snapshot(snap, render_events=render_events):
            v.add(viol.code, f"{name}: {viol.message}", viol.lane, viol.tick)
    return v.items


__all__.append("validate_device_state")
