"""Bounded candidate search: the generation loop of spec §5.1.

``generate(request, active, planner, reviewer, ...)`` runs on a worker, never
on the realtime thread, and returns a :class:`GenerationResult`. The active
snapshot is never modified; on any failure the caller keeps playing it.

Steps (spec §5.1):

1. **Freeze** the active snapshot, requested settings, effective controls,
   hard constraints and the reveal phase. Single-domain requests require
   identical key/scale/phrase length (spec §2.3); the frozen domain hash
   (pitch for AI Rhythm, rhythm for New Melody) is recorded.
2. **Plan**: ask the planner for a recipe over the allowed (non-locked)
   mutable fields of the request kind. The recipe is validated strictly:
   wrong kind, unknown field ids, malformed specs, out-of-range values and
   unknown enum values reject the whole recipe (status ``error``; nothing is
   repaired). Omitted fields are filled from the genre profile defaults.
3. **Generate** 16 candidates with independent deterministic seeds
   (``hash(request seed, round, index)``). AI Rhythm reuses the active
   ``PitchDomain`` object (identical bank/pitch hash) and varies only rhythm;
   New Melody reuses the active ``RhythmDomain`` (identical rhythm hash and
   onset candidates) and varies only pitch; New Composition builds both in
   one candidate. At most 64 candidates and 2 critique rounds.
4. **Render** each candidate with the canonical renderer, run hard
   validation first (internal checks + ``validate.validate_snapshot`` when
   available + frozen-hash check), then score (``scoring.score_events``)
   against the old material at the actual reveal phase.
5. **Review**: the top 3 valid candidates' compact summaries go to the
   reviewer. Ranked ids not among those provided are ignored; patches are
   applied only if the candidate id was provided, the field is whitelisted
   for the kind (and not locked) and the value validates. Patched variants are
   re-rendered and re-scored as new candidates.
6. **Select** the best candidate whose weighted score plus the reviewer
   tie-break (capped ±0.05) reaches the threshold; re-render and re-validate
   it, stamp identity, return ``ready``. Otherwise ``no_match`` (snapshot
   ``None``; active continues).
7. Cancellation (``cancel``: callable or object with ``is_set()``) and the
   worker deadline (``clock`` seconds) are checked cooperatively between
   candidates and around provider calls. Provider calls get one bounded
   retry; responses slower than the provider timeout are discarded.

Determinism: given the same request (incl. seed), active snapshot and
deterministic providers, the result is identical; the clock only affects
deadline behaviour.
"""
from __future__ import annotations

import hashlib
import math
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from . import genres as _genres
from .providers import (
    MUTABLE_FIELDS,
    CandidateSummary,
    Patch,
    Recipe,
    Review,
)
from .scoring import ACCEPT_THRESHOLD, METRICS_DOC, REVIEWER_BONUS_CAP, ScoreReport, reviewer_bonus, score_events
from .types import (
    ALLOWED_TEMPLATES,
    BAR_TICKS,
    CELLS_PER_BAR,
    DIVISION_TICKS,
    GENRES,
    MAX_EVENTS_PER_PHRASE,
    PHRASE_BARS_ALLOWED,
    Constraints,
    EffectiveControls,
    GateTemplate,
    Lane,
    LaneGateRule,
    LanePitchRule,
    NoteEvent,
    PitchDomain,
    RequestKind,
    RhythmDomain,
    Settings,
    Snapshot,
)

MASK64 = (1 << 64) - 1
HARD_MAX_CANDIDATES = 64
HARD_MAX_ROUNDS = 2
_NS = uuid.UUID("6f1c7d3e-2b9a-4c1e-9a57-3e0d9b5a1c42")


# --- public result types ---------------------------------------------------------
class GenerationStatus(str, Enum):
    READY = "ready"
    NO_MATCH = "no_match"
    CANCELED = "canceled"
    ERROR = "error"


@dataclass(frozen=True)
class Limits:
    initial_candidates: int = 16
    max_candidates: int = 64
    max_rounds: int = 2
    top_k: int = 3
    deadline_s: float = 30.0
    provider_timeout_s: float = 10.0
    provider_retries: int = 1
    threshold: float = ACCEPT_THRESHOLD
    reviewer_cap: float = REVIEWER_BONUS_CAP

    def bounded(self) -> "Limits":
        mx = max(1, min(HARD_MAX_CANDIDATES, int(self.max_candidates)))
        return replace(self, max_candidates=mx,
                       initial_candidates=max(1, min(mx, int(self.initial_candidates))),
                       max_rounds=max(0, min(HARD_MAX_ROUNDS, int(self.max_rounds))),
                       top_k=max(1, min(3, int(self.top_k))),
                       provider_retries=max(0, min(1, int(self.provider_retries))),
                       reviewer_cap=max(0.0, min(REVIEWER_BONUS_CAP, float(self.reviewer_cap))))

    def as_mapping(self) -> Dict[str, Any]:
        return {"initialCandidates": self.initial_candidates, "maxCandidates": self.max_candidates,
                "maxRounds": self.max_rounds, "topK": self.top_k, "deadlineSeconds": self.deadline_s,
                "providerTimeoutSeconds": self.provider_timeout_s}


@dataclass(frozen=True)
class GenerationResult:
    status: GenerationStatus
    snapshot: Optional[Snapshot]
    request_id: str = ""
    kind: Optional[RequestKind] = None
    score: Optional[float] = None
    diagnostics: Mapping[str, Any] = field(default_factory=dict)   # private: logs only

    @property
    def ok(self) -> bool:
        return self.status is GenerationStatus.READY and self.snapshot is not None


class RequestError(ValueError):
    pass


class RecipeError(ValueError):
    pass


class _Canceled(Exception):
    pass


class _Deadline(Exception):
    pass


class _ProviderFailed(Exception):
    pass


# --- deterministic helpers ---------------------------------------------------------
def _splitmix(x: int) -> int:
    z = (x + 0x9E3779B97F4A7C15) & MASK64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
    return z ^ (z >> 31)


def _mix(seed: int, *vals: int) -> int:
    h = _splitmix(seed & MASK64)
    for v in vals:
        h = _splitmix(h ^ (v & MASK64))
    return h


class _Rng:
    """Search-local splitmix64 stream (recipe sampling only; engine randomness
    stays in the snapshot seeds and prng.PCG32)."""

    def __init__(self, seed: int) -> None:
        self.s = seed & MASK64

    def u64(self) -> int:
        self.s = (self.s + 0x9E3779B97F4A7C15) & MASK64
        return _splitmix(self.s)

    def uniform(self) -> float:
        return (self.u64() >> 11) / float(1 << 53)

    def randint(self, lo: int, hi: int) -> int:
        return lo + self.u64() % (hi - lo + 1)


# --- field whitelist and validation ------------------------------------------------
def expand_fields(templates: Sequence[str]) -> Tuple[str, ...]:
    out: List[str] = []
    for f in templates:
        if "{lane}" in f:
            out.extend(f.replace("{lane}", lane.value) for lane in Lane)
        else:
            out.append(f)
    return tuple(out)


def _locked(fid: str, locks: Sequence[str]) -> bool:
    return any(fid == lk or fid.startswith(lk + ".") for lk in locks)


def allowed_fields(kind: RequestKind, locks: Sequence[str] = ()) -> Tuple[str, ...]:
    return tuple(f for f in expand_fields(MUTABLE_FIELDS[RequestKind(kind)]) if not _locked(f, locks))


_LANE_RE = re.compile(r"^(rhythm|pitch)\.lane\.(melody|pad|bass|counter)\.(\w+)$")
_INT_FIELDS = {"rhythm.steps": (4, 32), "rhythm.pulses": (0, 32), "rhythm.rotation": (0, 31),
               "windowTicks": (0, 960), "durationTicks": (0, 3840), "velocity": (1, 127),
               "padVoices": (1, 3)}
_FLOAT_FIELDS = {"chance", "chanceQ16", "pitch.octaveUpProbability", "pitch.transitionBias",
                 "preferRootFifth"}


@dataclass(frozen=True)
class _Ctx:
    k: int
    phrase_bars: int


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(float(v)))


def _field_kind(fid: str) -> Tuple[str, Optional[Lane]]:
    m = _LANE_RE.match(fid)
    if m:
        return m.group(3), Lane(m.group(2))
    return fid, None


def check_value(fid: str, v: Any, ctx: _Ctx) -> Any:
    """Validate one concrete field value; return it normalized (tuples)."""
    name, lane = _field_kind(fid)
    if name in _INT_FIELDS or fid in _INT_FIELDS:
        lo, hi = _INT_FIELDS.get(fid, _INT_FIELDS.get(name))
        if not _is_int(v) or not lo <= v <= hi:
            raise RecipeError(f"{fid}: expected integer {lo}..{hi}, got {v!r}")
        if name == "durationTicks" and 0 < v < 10:
            raise RecipeError(f"{fid}: duration must be 0 (auto) or 10..3840")
        return int(v)
    if name in _FLOAT_FIELDS or fid in _FLOAT_FIELDS:
        if not _is_num(v) or not 0.0 <= float(v) <= 1.0:
            raise RecipeError(f"{fid}: expected number 0..1, got {v!r}")
        return float(v)
    if fid == "rhythm.divisionTicks":
        if not _is_int(v) or v not in DIVISION_TICKS.values():
            raise RecipeError(f"{fid}: unknown division {v!r}")
        return int(v)
    if name == "template":
        allowed = {t.value for t in ALLOWED_TEMPLATES[lane]}
        if not isinstance(v, str) or v not in allowed:
            raise RecipeError(f"{fid}: template {v!r} not allowed for {lane.value}")
        return v
    if name == "suggestedBarMask":
        if not isinstance(v, (list, tuple)) or not all(isinstance(b, bool) for b in v) \
                or len(v) not in (0, ctx.phrase_bars):
            raise RecipeError(f"{fid}: expected list of {ctx.phrase_bars} booleans")
        return tuple(v)
    if fid == "pitch.degreeWeights":
        if not isinstance(v, (list, tuple)) or len(v) != ctx.k or \
                not all(_is_num(x) and 0.0 <= float(x) <= 1.0 for x in v):
            raise RecipeError(f"{fid}: expected {ctx.k} numbers 0..1")
        if not any(float(x) > 0 for x in v):
            raise RecipeError(f"{fid}: all weights zero")
        return tuple(float(x) for x in v)
    if name == "transformProbs":
        if not isinstance(v, Mapping) or len(v) > 6:
            raise RecipeError(f"{fid}: expected mapping of transforms")
        out = []
        for key, p in v.items():
            ok_key = key == "third" or (isinstance(key, str) and re.fullmatch(r"-?\d{1,2}", key)
                                        and -24 <= int(key) <= 24)
            if not ok_key or not _is_num(p) or not 0.0 <= float(p) <= 1.0:
                raise RecipeError(f"{fid}: bad transform {key!r}: {p!r}")
            out.append((key, float(p)))
        return tuple(sorted(out))
    if fid == "pitch.harmonicAnchor":
        if not isinstance(v, (list, tuple)) or not 1 <= len(v) <= ctx.phrase_bars or \
                not all(_is_int(x) and 0 <= x < ctx.k for x in v):
            raise RecipeError(f"{fid}: expected 1..{ctx.phrase_bars} degrees 0..{ctx.k - 1}")
        return tuple(int(x) for x in v)
    if fid == "pitch.regenerateBars":
        if not isinstance(v, (list, tuple)) or not v or len(set(v)) != len(v) or \
                not all(_is_int(x) and 0 <= x < ctx.phrase_bars for x in v):
            raise RecipeError(f"{fid}: expected unique bar indices 0..{ctx.phrase_bars - 1}")
        return tuple(sorted(int(x) for x in v))
    raise RecipeError(f"unknown field {fid!r}")


def _is_spec_mapping(v: Any) -> bool:
    return isinstance(v, Mapping) and (set(v) == {"choices"} or set(v) == {"min", "max"})


def parse_spec(fid: str, raw: Any, ctx: _Ctx) -> Tuple[str, Any]:
    """Recipe spec -> ("fixed", v) | ("range", (lo, hi)) | ("choices", (v, ...))."""
    if _is_spec_mapping(raw):
        if "choices" in raw:
            ch = raw["choices"]
            if not isinstance(ch, (list, tuple)) or not 1 <= len(ch) <= 32:
                raise RecipeError(f"{fid}: choices must be a list of 1..32 values")
            return "choices", tuple(check_value(fid, c, ctx) for c in ch)
        lo, hi = check_value(fid, raw["min"], ctx), check_value(fid, raw["max"], ctx)
        if not isinstance(lo, (int, float)) or lo > hi:
            raise RecipeError(f"{fid}: invalid range {raw!r}")
        return "range", (lo, hi)
    return "fixed", check_value(fid, raw, ctx)


def _sample(spec: Tuple[str, Any], rng: _Rng) -> Any:
    kind, v = spec
    if kind == "fixed":
        return v
    if kind == "choices":
        return v[rng.randint(0, len(v) - 1)]
    lo, hi = v
    if isinstance(lo, int) and isinstance(hi, int):
        return rng.randint(lo, hi)
    return lo + (hi - lo) * rng.uniform()


# --- request freezing ----------------------------------------------------------------
@dataclass(frozen=True)
class _Frozen:
    request: Mapping[str, Any]
    request_id: str
    kind: RequestKind
    seed: int
    active: Snapshot
    settings: Settings
    constraints: Constraints
    request_controls: Optional[EffectiveControls]
    candidate_controls: Optional[EffectiveControls]
    variation: float
    reveal_phase: int
    parent_revision: int
    locks: Tuple[str, ...]
    profile: _genres.GenreProfile
    keep_pitch: bool
    keep_rhythm: bool
    frozen_hash: Optional[Tuple[str, str]]      # (domain, hash)

    @property
    def ctx(self) -> _Ctx:
        return _Ctx(len(self.settings.scale), self.settings.phrase_bars)


def _bool_list(v: Any, what: str) -> Tuple[bool, ...]:
    if not isinstance(v, (list, tuple)) or not all(isinstance(b, bool) for b in v):
        raise RequestError(f"{what}: expected list of booleans")
    return tuple(v)


def _cycle(mask: Tuple[bool, ...], n: int) -> Tuple[bool, ...]:
    return tuple(mask[i % len(mask)] for i in range(n)) if mask else ()


def _parse_controls(d: Any) -> Optional[EffectiveControls]:
    if d is None:
        return None
    if not isinstance(d, Mapping):
        raise RequestError("effectiveControls must be an object")

    def num01(key):
        v = d.get(key)
        if v is None:
            return None
        if not _is_num(v) or not 0.0 <= float(v) <= 1.0:
            raise RequestError(f"effectiveControls.{key} out of range")
        return float(v)

    steps = d.get("steps")
    if steps is not None and (not _is_int(steps) or not 4 <= steps <= 32):
        raise RequestError("effectiveControls.steps out of range")
    rot = d.get("rotation")
    if rot is not None and (not _is_int(rot) or not 0 <= rot <= 31):
        raise RequestError("effectiveControls.rotation out of range")
    div = d.get("division")
    if div is not None and div not in DIVISION_TICKS:
        raise RequestError("effectiveControls.division unknown")
    var = num01("variation")
    return EffectiveControls(density=num01("density"), steps=steps, rotation=rot, division=div,
                             bass_activity=num01("bassActivity"), pad_activity=num01("padActivity"),
                             counter_activity=num01("counterActivity"),
                             variation=0.5 if var is None else var)


def _seed_of(request: Mapping[str, Any], request_id: str) -> int:
    s = request.get("seed")
    if s is None:
        return int.from_bytes(hashlib.sha256(request_id.encode("utf-8")).digest()[:8], "big")
    if _is_int(s):
        v = s
    elif isinstance(s, str) and s.isdigit():
        v = int(s)
    else:
        raise RequestError("seed must be a decimal uint64 string")
    if not 0 <= v <= MASK64:
        raise RequestError("seed out of uint64 range")
    return v


def _hash_pitch(s: Snapshot) -> str:
    try:
        from .hashing import pitch_sha256
        return pitch_sha256(s)
    except ImportError:  # pragma: no cover - fallback while hashing.py is absent
        return "repr:" + hashlib.sha256(repr((s.settings.root, s.settings.scale, s.pitch)).encode()).hexdigest()


def _hash_rhythm(s: Snapshot, controls: Optional[EffectiveControls] = None) -> str:
    try:
        from .hashing import rhythm_sha256
        return rhythm_sha256(s, controls)
    except ImportError:  # pragma: no cover
        return "repr:" + hashlib.sha256(repr((s.settings.phrase_bars, s.rhythm, controls)).encode()).hexdigest()


def _freeze(request: Mapping[str, Any], active: Snapshot) -> _Frozen:
    if not isinstance(request, Mapping):
        raise RequestError("request must be an object")
    try:
        kind = RequestKind(request.get("kind"))
    except ValueError:
        raise RequestError(f"unknown request kind {request.get('kind')!r}") from None
    request_id = request.get("requestId", "")
    if not isinstance(request_id, str):
        raise RequestError("requestId must be a string")
    seed = _seed_of(request, request_id)
    s = request.get("settings", {}) or {}
    if not isinstance(s, Mapping):
        raise RequestError("settings must be an object")
    a = active.settings
    genre = s.get("genre", a.genre)
    if genre not in GENRES:
        raise RequestError(f"unknown genre {genre!r}")
    custom = s.get("customGenre", a.custom_genre if genre == a.genre else "")
    if not isinstance(custom, str) or len(custom) > _genres.CUSTOM_TEXT_MAX:
        raise RequestError("customGenre must be text of at most 1000 characters")
    root = s.get("root", a.root)
    if not _is_int(root) or not 0 <= root <= 11:
        raise RequestError("root out of range")
    scale = s.get("scale", list(a.scale))
    if (not isinstance(scale, (list, tuple)) or not scale or not all(_is_int(x) for x in scale)
            or list(scale) != sorted(set(scale)) or scale[0] != 0 or scale[-1] > 11):
        raise RequestError("scale must be unique sorted 0..11 including 0")
    scale = tuple(scale)
    bars = s.get("phraseBars", a.phrase_bars)
    if bars not in PHRASE_BARS_ALLOWED or isinstance(bars, bool):
        raise RequestError("phraseBars must be 2, 4, 8 or 16")
    structural = (root, scale, bars) != (a.root, tuple(a.scale), a.phrase_bars)
    if structural and kind is not RequestKind.COMPOSITION:
        raise RequestError("key/scale/phrase length change requires New Composition")
    settings = Settings(genre=genre, custom_genre=custom, root=root, scale=scale, phrase_bars=bars)

    req_controls = _parse_controls(request.get("effectiveControls"))
    var = s.get("variation", req_controls.variation if req_controls else 0.5)
    if not _is_num(var) or not 0.0 <= float(var) <= 1.0:
        raise RequestError("variation out of range")
    variation = float(var)

    c = active.constraints
    pm = s.get("pitchMask")
    pitch_mask = _bool_list(pm, "pitchMask") if pm is not None else tuple(c.pitch_mask)
    if len(pitch_mask) != len(scale):
        if pm is not None:
            raise RequestError("pitchMask length must equal scale length")
        pitch_mask = (True,) * len(scale)
    if not any(pitch_mask):
        raise RequestError("no pitch degree enabled: generation disabled")
    rm = s.get("restMasks")
    rest = dict(c.rest_masks)
    if rm is not None:
        if not isinstance(rm, Mapping):
            raise RequestError("restMasks must be an object")
        for k, v in rm.items():
            try:
                lane = Lane(k)
            except ValueError:
                raise RequestError(f"unknown lane {k!r}") from None
            rest[lane] = _bool_list(v, f"restMasks.{k}")
    rest = {lane: _cycle(tuple(m), bars) for lane, m in rest.items()}
    locks = request.get("locks", None)
    locks = tuple(c.locks) if locks is None else locks
    if not isinstance(locks, (list, tuple)) or not all(isinstance(x, str) for x in locks):
        raise RequestError("locks must be a list of field ids")
    locks = tuple(sorted(set(locks) | set(c.locks)))
    constraints = replace(c, pitch_mask=pitch_mask, rest_masks=rest, locks=locks)

    old_B = a.phrase_bars * BAR_TICKS
    if "revealPhaseTick" in request:
        rp = request["revealPhaseTick"]
    elif "earliestRevealTick" in request:
        rp = request["earliestRevealTick"] - request.get("activeOriginTick", 0)
    else:
        rp = 0
    if not _is_int(rp):
        raise RequestError("reveal tick must be an integer")
    rev = request.get("activeRevision", 0)
    if not _is_int(rev) or rev < 0:
        raise RequestError("activeRevision must be a non-negative integer")

    keep_pitch = kind is RequestKind.RHYTHM or any(lk in ("pitch", "pitch.bank") for lk in locks)
    keep_rhythm = kind is RequestKind.MELODY or "rhythm" in locks
    if keep_pitch and structural:
        raise RequestError("pitch domain locked but key/scale/length changed")
    if keep_rhythm and bars != a.phrase_bars:
        raise RequestError("rhythm domain locked but phrase length changed")
    frozen_hash = None
    if kind is RequestKind.RHYTHM:
        frozen_hash = ("pitch", _hash_pitch(active))
    elif kind is RequestKind.MELODY:
        frozen_hash = ("rhythm", _hash_rhythm(active))
    # AI Rhythm / New Composition release ordinary knob overrides on commit
    # (spec §2.4): candidates render from snapshot values. New Melody keeps them.
    cand_controls = req_controls if kind is RequestKind.MELODY else EffectiveControls(variation=variation)
    return _Frozen(request=request, request_id=request_id, kind=kind, seed=seed, active=active,
                   settings=settings, constraints=constraints, request_controls=req_controls,
                   candidate_controls=cand_controls, variation=variation,
                   reveal_phase=rp % old_B, parent_revision=rev, locks=locks,
                   profile=_genres.get_profile(genre, custom), keep_pitch=keep_pitch,
                   keep_rhythm=keep_rhythm, frozen_hash=frozen_hash)


# --- recipe -------------------------------------------------------------------------
def validate_recipe(recipe: Any, fz: "_Frozen", allowed: Sequence[str]) -> Dict[str, Tuple[str, Any]]:
    if not isinstance(recipe, Recipe):
        raise RecipeError("planner did not return a Recipe")
    try:
        rk = RequestKind(recipe.kind)
    except ValueError:
        raise RecipeError(f"unknown recipe kind {recipe.kind!r}") from None
    if rk is not fz.kind:
        raise RecipeError(f"recipe kind {rk.value} does not match request {fz.kind.value}")
    if not isinstance(recipe.fields, Mapping):
        raise RecipeError("recipe fields must be a mapping")
    allowed_set = set(allowed)
    specs: Dict[str, Tuple[str, Any]] = {}
    errors = []
    for fid, raw in recipe.fields.items():
        if fid not in allowed_set:
            errors.append(f"field not allowed for {fz.kind.value}: {fid!r}")
            continue
        try:
            specs[fid] = parse_spec(fid, raw, fz.ctx)
        except RecipeError as e:
            errors.append(str(e))
    if errors:
        raise RecipeError("; ".join(errors))
    return specs


def fill_defaults(specs: Dict[str, Tuple[str, Any]], fz: "_Frozen", allowed: Sequence[str]
                  ) -> Dict[str, Tuple[str, Any]]:
    out = dict(specs)
    allowed_set = set(allowed)
    for fid, raw in _genres.default_field_specs(fz.profile, fz.kind, fz.ctx.k, fz.ctx.phrase_bars).items():
        if fid in allowed_set and fid not in out:
            out[fid] = parse_spec(fid, raw, fz.ctx)
    return out


# --- candidate construction -------------------------------------------------------
def _transition_factors(k: int, bias: float) -> Optional[Tuple[Tuple[float, ...], ...]]:
    """Small-step preference: factor = 1 + bias*(1 - 2*d/half), d = circular degree distance."""
    if bias <= 0 or k < 2:
        return None
    half = max(1, k // 2)
    rows = []
    for i in range(k):
        row = []
        for j in range(k):
            d = min(abs(i - j), k - abs(i - j))
            row.append(round(min(2.0, max(0.0, 1.0 + bias * (1.0 - 2.0 * d / half))), 6))
        rows.append(tuple(row))
    return tuple(rows)


def _build_rhythm(fz: _Frozen, values: Mapping[str, Any], seed: int) -> RhythmDomain:
    base = fz.active.rhythm
    if fz.keep_rhythm:
        return base
    steps = values.get("rhythm.steps", base.steps)
    force = tuple(base.force_steps)
    if any(force):
        steps = len(force)            # user-forced steps survive every request
    elif len(force) != steps:
        force = ()
    pulses = min(values.get("rhythm.pulses", base.pulses), steps)
    rotation = values.get("rhythm.rotation", base.rotation) % steps
    division = values.get("rhythm.divisionTicks", base.division_ticks)
    gates: Dict[Lane, LaneGateRule] = {}
    for lane in Lane:
        pre = f"rhythm.lane.{lane.value}."
        old = base.lane_gates.get(lane) or LaneGateRule(template=ALLOWED_TEMPLATES[lane][0])
        tpl = GateTemplate(values.get(pre + "template", old.template.value
                                      if isinstance(old.template, GateTemplate) else old.template))
        vel = values.get(pre + "velocity", old.velocity)
        gates[lane] = replace(
            old, template=tpl,
            window_ticks=values.get(pre + "windowTicks", old.window_ticks),
            delay_ticks=division if tpl is GateTemplate.COUNTER_M_DELAYED else 0,
            chance=values.get(pre + "chance", old.chance),
            chance_q16=values.get(pre + "chanceQ16", old.chance_q16),
            duration_ticks=values.get(pre + "durationTicks", old.duration_ticks),
            velocity=vel,
            accent_velocity=min(127, vel + 15) if pre + "velocity" in values else old.accent_velocity,
            suggested_bar_mask=tuple(values.get(pre + "suggestedBarMask", old.suggested_bar_mask)),
        )
    return RhythmDomain(steps=steps, pulses=pulses, rotation=rotation, division_ticks=division,
                        lane_gates=gates, rhythm_seed=seed & MASK64, force_steps=force)


def _bank(fz: _Frozen, scale, weights, seed, anchor, octave, tf) -> Tuple[int, ...]:
    from .bank import generate_bank
    return generate_bank(scale, weights, seed, fz.settings.phrase_bars, anchor, octave,
                         fz.constraints.pitch_mask, tf)


def _build_pitch(fz: _Frozen, values: Mapping[str, Any], seed: int,
                 regen: Optional[Tuple[int, ...]], base_bank: Optional[Tuple[int, ...]]) -> PitchDomain:
    base = fz.active.pitch
    if fz.keep_pitch:
        return base
    st = fz.settings
    same_structure = (st.root, tuple(st.scale), st.phrase_bars) == \
        (fz.active.settings.root, tuple(fz.active.settings.scale), fz.active.settings.phrase_bars)
    k = len(st.scale)
    weights = tuple(values.get("pitch.degreeWeights",
                               base.degree_weights if len(base.degree_weights) == k
                               else _genres.degree_weight_choices(fz.profile, k)[0]))
    octave = values.get("pitch.octaveUpProbability", base.octave_up_probability)
    if "pitch.transitionBias" in values:
        tf = _transition_factors(k, values["pitch.transitionBias"])
    else:
        tf = base.transition_factors if same_structure else None
    anchor = base.anchor - fz.active.settings.root + st.root
    while anchor + max(st.scale) + 12 > 127:
        anchor -= 12
    rules: Dict[Lane, LanePitchRule] = {}
    for lane in Lane:
        pre = f"pitch.lane.{lane.value}."
        lo, hi = fz.constraints.ranges.get(lane, (0, 127))
        old = base.lane_rules.get(lane) or LanePitchRule(low=lo, high=hi)
        anchor_prog = values.get("pitch.harmonicAnchor", old.harmonic_anchor if same_structure else ())
        rules[lane] = replace(
            old,
            transform_probs=tuple(values.get(pre + "transformProbs", old.transform_probs)),
            prefer_root_fifth=values.get(pre + "preferRootFifth", old.prefer_root_fifth),
            pad_voices=max(1, min(values.get(pre + "padVoices", old.pad_voices),
                                  fz.constraints.pad_voice_limit)),
            harmonic_anchor=tuple(anchor_prog) if lane in (Lane.PAD, Lane.BASS) else old.harmonic_anchor,
        )
    bank = _bank(fz, st.scale, weights, seed, anchor, octave, tf)
    if regen and base_bank is not None and len(base_bank) == len(bank):
        cells = list(base_bank)
        for b in regen:
            lo_c, hi_c = b * CELLS_PER_BAR, (b + 1) * CELLS_PER_BAR
            cells[lo_c:hi_c] = bank[lo_c:hi_c]
        bank = tuple(cells)
    return PitchDomain(bank=bank, degree_weights=weights, transition_factors=tf,
                       octave_up_probability=octave, anchor=anchor, lane_rules=rules,
                       pitch_seed=seed & MASK64, bank_resolution_ticks=base.bank_resolution_ticks)


def get_field(snap: Snapshot, fid: str) -> Any:
    """Current value of a whitelisted field (for reviewer summaries)."""
    r, p = snap.rhythm, snap.pitch
    simple = {"rhythm.steps": r.steps, "rhythm.pulses": r.pulses, "rhythm.rotation": r.rotation,
              "rhythm.divisionTicks": r.division_ticks,
              "pitch.degreeWeights": list(p.degree_weights),
              "pitch.octaveUpProbability": p.octave_up_probability}
    if fid in simple:
        return simple[fid]
    name, lane = _field_kind(fid)
    if lane is None:
        return None
    if fid.startswith("rhythm."):
        g = r.lane_gates.get(lane)
        if g is None:
            return None
        return {"template": getattr(g.template, "value", g.template), "windowTicks": g.window_ticks,
                "chance": g.chance, "chanceQ16": g.chance_q16, "durationTicks": g.duration_ticks,
                "velocity": g.velocity, "suggestedBarMask": list(g.suggested_bar_mask)}.get(name)
    rule = p.lane_rules.get(lane)
    if rule is None:
        return None
    return {"transformProbs": dict(rule.transform_probs), "preferRootFifth": rule.prefer_root_fifth,
            "padVoices": rule.pad_voices}.get(name)


# --- hard validation ------------------------------------------------------------------
def _external_violations(snap: Snapshot, events: Sequence[NoteEvent], fz: "_Frozen") -> List[str]:
    """Shared hard validator (validate.py) when available; violation codes as strings."""
    try:
        from .validate import validate_snapshot
    except ImportError:  # pragma: no cover - validate.py owned by another package
        return []
    frozen = dict(fz.frozen_hash and [fz.frozen_hash] or [])
    res = validate_snapshot(snap, frozen_pitch_hash=frozen.get("pitch"),
                            frozen_rhythm_hash=frozen.get("rhythm"),
                            controls=fz.candidate_controls, events=list(events))
    return [f"validate:{getattr(v, 'code', '?')}:{getattr(v, 'message', v)}" for v in res or ()]


def hard_checks(snap: Snapshot, events: Sequence[NoteEvent], fz: _Frozen) -> List[str]:
    """Internal hard validation (spec §5.2) on the rendered phrase."""
    v: List[str] = []
    st, c = snap.settings, snap.constraints
    B = st.phrase_bars * BAR_TICKS
    if len(snap.pitch.bank) != st.phrase_bars * CELLS_PER_BAR:
        v.append("bank_length")
    if any(not _is_int(x) or not 0 <= x <= 127 for x in snap.pitch.bank):
        v.append("bank_value")
    if len(events) > MAX_EVENTS_PER_PHRASE:
        v.append("too_many_events")
    scale = tuple(st.scale)
    seen = set()
    pad_onsets: Dict[int, int] = {}
    for e in events:
        lane = Lane(e.lane)
        tag = f"{lane.value}@{e.tick}"
        if not 0 <= e.tick < B or not 10 <= e.duration <= B - e.tick:
            v.append(f"time:{tag}")
        if not 1 <= e.velocity <= 127 or not 0 <= e.pitch <= 127:
            v.append(f"midi_range:{tag}")
        if e.channel != c.channels.get(lane, e.channel):
            v.append(f"channel:{tag}")
        lo, hi = c.ranges.get(lane, (0, 127))
        if not lo <= e.pitch <= hi:
            v.append(f"register:{tag}")
        pc = (e.pitch - st.root) % 12
        if not c.chromatic_tension:
            if pc not in scale:
                v.append(f"scale:{tag}")
            elif not c.pitch_mask[scale.index(pc)]:
                v.append(f"pitch_mask:{tag}")
        key = (lane, e.tick, e.pitch)
        if key in seen:
            v.append(f"duplicate:{tag}")
        seen.add(key)
        if lane is Lane.PAD:
            pad_onsets[e.tick] = pad_onsets.get(e.tick, 0) + 1
        mask = c.rest_masks.get(lane, ())
        if mask:
            first, last = e.tick // BAR_TICKS, (e.tick + e.duration - 1) // BAR_TICKS
            if any(not mask[b % len(mask)] for b in range(first, last + 1)):
                v.append(f"rest_mask:{tag}")
    if any(n > max(1, c.pad_voice_limit) for n in pad_onsets.values()):
        v.append("pad_voice_limit")
    eff = fz.candidate_controls
    density_zero = eff is not None and eff.density == 0
    mel_mask = c.rest_masks.get(Lane.MELODY, ())
    if (snap.rhythm.pulses > 0 and not density_zero and not any(x < 0 for x in snap.rhythm.force_steps)
            and (not c.step_mask or all(c.step_mask)) and (not mel_mask or any(mel_mask))
            and not any(Lane(e.lane) is Lane.MELODY for e in events)):
        v.append("melody_silent")
    if fz.frozen_hash is not None:
        dom, h = fz.frozen_hash
        now = _hash_pitch(snap) if dom == "pitch" else _hash_rhythm(snap)
        if now != h:
            v.append(f"frozen_{dom}_hash")
    if snap.settings != fz.settings or snap.constraints != fz.constraints:
        v.append("unauthorized_settings_mutation")
    return v


# --- candidates ---------------------------------------------------------------------------
@dataclass
class _Cand:
    cid: str
    seed: int
    values: Dict[str, Any]
    regen: Optional[Tuple[int, ...]]
    base_bank: Optional[Tuple[int, ...]]
    parent: Optional[str] = None
    snapshot: Optional[Snapshot] = None
    events: Tuple[NoteEvent, ...] = ()
    report: Optional[ScoreReport] = None
    violations: Tuple[str, ...] = ()
    bonus: float = 0.0
    bank_override: Optional[Tuple[int, ...]] = None
    theory: bool = False          # an automatic theory variant (not refined again)

    @property
    def valid(self) -> bool:
        return self.report is not None and not self.violations

    @property
    def adjusted(self) -> float:
        return (self.report.total if self.report else 0.0) + self.bonus


def _default_render(snapshot, controls=None, start=0, end=None):
    from .render import render
    return render(snapshot, controls, start, end)


class _Run:
    def __init__(self, fz: _Frozen, limits: Limits, cancel, clock, render_fn, validator):
        self.fz = fz
        self.limits = limits
        self.cancel = cancel
        self.clock = clock
        self.t0 = clock()
        self.render = render_fn
        self.validator = validator
        self.cands: Dict[str, _Cand] = {}
        self.order: List[str] = []
        self.old_events = tuple(render_fn(fz.active, fz.request_controls))
        self.diag: Dict[str, Any] = {"rejectedPatches": [], "ignoredRankIds": [], "reviews": []}

    # -- cooperative checks --
    def check(self) -> None:
        c = self.cancel
        if c is not None and (c.is_set() if hasattr(c, "is_set") else bool(c())):
            raise _Canceled()
        if self.clock() - self.t0 > self.limits.deadline_s:
            raise _Deadline()

    @property
    def budget(self) -> int:
        return self.limits.max_candidates - len(self.cands)

    def call_provider(self, fn: Callable[[], Any], what: str) -> Any:
        err: Any = None
        for attempt in range(1 + self.limits.provider_retries):
            self.check()
            t = self.clock()
            try:
                res = fn()
            except Exception as e:  # provider output is untrusted; any failure counts
                err = e
                continue
            if self.clock() - t > self.limits.provider_timeout_s:
                err = TimeoutError(f"{what} exceeded provider timeout")
                continue
            return res
        raise _ProviderFailed(f"{what} failed: {type(err).__name__}: {err}")

    # -- evaluation --
    def evaluate(self, cand: _Cand) -> _Cand:
        self.check()
        fz = self.fz
        try:
            pitch = _build_pitch(fz, cand.values, cand.seed, cand.regen, cand.base_bank)
            if cand.bank_override is not None:
                pitch = replace(pitch, bank=cand.bank_override)
            rhythm = _build_rhythm(fz, cand.values, cand.seed)
        except Exception as e:  # BankRejected or invalid combination
            cand.violations = (f"build:{type(e).__name__}:{e}",)
            self._add(cand)
            return cand
        snap = Snapshot(settings=fz.settings, pitch=pitch, rhythm=rhythm, constraints=fz.constraints,
                        generation_id=fz.active.generation_id, parent_revision=fz.parent_revision,
                        request_id="")   # identity stamped on the selected candidate only
        cand.snapshot = snap
        try:
            cand.events = tuple(self.render(snap, fz.candidate_controls))
        except Exception as e:
            cand.violations = (f"render:{type(e).__name__}:{e}",)
            self._add(cand)
            return cand
        viol = hard_checks(snap, cand.events, fz) + list(self.validator(snap, cand.events))
        cand.violations = tuple(viol)
        a = fz.active.settings
        cand.report = score_events(
            cand.events, profile=fz.profile, root=fz.settings.root, scale=fz.settings.scale,
            phrase_bars=fz.settings.phrase_bars, old_events=self.old_events,
            old_phrase_bars=a.phrase_bars, reveal_phase=fz.reveal_phase, kind=fz.kind,
            variation=fz.variation, rhythm=rhythm, hard_violations=cand.violations,
            threshold=self.limits.threshold)
        self._add(cand)
        if not cand.theory and cand.valid:
            self.refine(cand)
        return cand

    def refine(self, cand: _Cand) -> None:
        """Automatic theory variants (theory.py): the rotation whose syncopation fits the
        genre, then a melody revised by harmony/voice-leading rules. Each variant is scored
        like any candidate, so it is kept only if it ranks higher."""
        from .theory import best_rotation, revise_melody
        fz = self.fz
        best = cand
        snap = cand.snapshot
        B = fz.settings.phrase_bars * BAR_TICKS
        if (not fz.keep_rhythm and not _locked("rhythm.rotation", fz.locks) and self.budget > 0
                and snap is not None):
            rot = best_rotation(snap.rhythm, fz.profile, B)
            if rot != snap.rhythm.rotation:
                values = dict(cand.values)
                values["rhythm.rotation"] = rot
                v = self.evaluate(_Cand(cid=cand.cid + "t", seed=cand.seed, values=values,
                                        regen=cand.regen, base_bank=cand.base_bank,
                                        bank_override=cand.bank_override, theory=True))
                if v.valid and v.report.total > best.report.total:
                    best = v
        if (not fz.keep_pitch and not _locked("pitch.bank", fz.locks) and self.budget > 0
                and best.snapshot is not None):
            bank = revise_melody(best.snapshot, best.events)
            if bank is not None:
                self.evaluate(_Cand(cid=best.cid + "m", seed=best.seed, values=dict(best.values),
                                    regen=best.regen, base_bank=best.base_bank,
                                    bank_override=bank, theory=True))

    def _add(self, cand: _Cand) -> None:
        self.cands[cand.cid] = cand
        self.order.append(cand.cid)

    def batch(self, specs: Mapping[str, Tuple[str, Any]], round_idx: int, n: int) -> None:
        for i in range(n):
            if self.budget <= 0:          # theory variants share the candidate budget
                break
            seed = _mix(self.fz.seed, round_idx, i)
            rng = _Rng(_mix(seed, 0x5EA4C8))
            values = {fid: _sample(specs[fid], rng) for fid in sorted(specs)}
            regen = values.pop("pitch.regenerateBars", None)
            base_bank = self.fz.active.pitch.bank if regen else None
            self.evaluate(_Cand(cid=f"r{round_idx}-{i:02d}", seed=seed, values=values,
                                regen=regen, base_bank=base_bank))

    def ranked(self) -> List[_Cand]:
        valid = [c for c in self.cands.values() if c.valid]
        return sorted(valid, key=lambda c: (-c.adjusted, c.cid))

    def passing(self) -> List[_Cand]:
        return [c for c in self.ranked() if c.adjusted >= self.limits.threshold]

    def summary(self, cand: _Cand, allowed: Sequence[str]) -> CandidateSummary:
        lanes: Dict[str, Any] = {}
        for lane in Lane:
            evs = [e for e in cand.events if Lane(e.lane) is lane]
            hist = [0] * 12
            for e in evs:
                hist[e.pitch % 12] += 1
            params = {fid: get_field(cand.snapshot, fid) for fid in allowed
                      if f".lane.{lane.value}." in fid}
            lanes[lane.value] = {
                "onsets": len({e.tick for e in evs}),
                "pitchClassHistogram": hist,
                "meanPitch": round(sum(e.pitch for e in evs) / len(evs), 2) if evs else None,
                "events": [[e.tick, e.duration, e.pitch, e.velocity] for e in evs[:12]],
                "params": {k: v for k, v in params.items() if v is not None},
            }
        lanes["global"] = {"params": {fid: get_field(cand.snapshot, fid) for fid in allowed
                                      if ".lane." not in fid and get_field(cand.snapshot, fid) is not None}}
        metrics = dict(cand.report.features)
        metrics.update({f"m.{k}": float(v) for k, v in cand.report.metrics.items()})
        metrics["total"] = cand.report.total
        return CandidateSummary(candidate_id=cand.cid, metrics=metrics, lane_summaries=lanes,
                                score=cand.report.total)

    def apply_review(self, review: Any, provided: Sequence[_Cand], allowed: Sequence[str],
                     round_idx: int) -> int:
        """Apply a validated review; returns the number of patched variants created."""
        if not isinstance(review, Review):
            raise _ProviderFailed("reviewer did not return a Review")
        ids = [c.cid for c in provided]
        ranked: List[str] = []
        raw_rank = review.ranked_candidate_ids if isinstance(review.ranked_candidate_ids, (list, tuple)) else ()
        for rid in raw_rank:
            if rid in ids and rid not in ranked:
                ranked.append(rid)
            else:
                self.diag["ignoredRankIds"].append(rid)
        for cid in ids:
            self.cands[cid].bonus = 0.0
        for pos, rid in enumerate(ranked):
            self.cands[rid].bonus = reviewer_bonus(pos, len(ranked), self.limits.reviewer_cap)
        allowed_set = set(allowed)
        grouped: Dict[str, Dict[str, Any]] = {}
        patches = review.patches if isinstance(review.patches, (list, tuple)) else ()
        for p in patches:
            reason = None
            if not isinstance(p, Patch):
                reason = "not a Patch"
            elif p.candidate_id not in ids:
                reason = "unknown candidate id"
            elif p.field_id not in allowed_set:
                reason = "field not allowed"
            else:
                try:
                    val = check_value(p.field_id, p.value, self.fz.ctx)
                    grouped.setdefault(p.candidate_id, {})[p.field_id] = val
                except RecipeError as e:
                    reason = str(e)
            if reason:
                self.diag["rejectedPatches"].append({"patch": repr(p)[:200], "reason": reason})
        self.diag["reviews"].append({"round": round_idx, "ranked": ranked,
                                     "issues": len(review.issues or ()),
                                     "rationale": str(review.rationale)[:500],
                                     "provider": str(review.provider)})
        made = 0
        for n, cid in enumerate(ids):
            if cid not in grouped or self.budget <= 0:
                continue
            parent = self.cands[cid]
            changes = grouped[cid]
            regen = changes.pop("pitch.regenerateBars", None)
            values = dict(parent.values)
            values.update(changes)
            if regen:
                child = _Cand(cid=f"{cid}.p{round_idx}", seed=_mix(parent.seed, 0xFA7C4, round_idx),
                              values=values, regen=regen, base_bank=parent.snapshot.pitch.bank,
                              parent=cid)
            else:
                # a melody revision survives a patch that leaves the pitch fields alone
                keep = None if any(k.startswith("pitch.") for k in changes) else parent.bank_override
                child = _Cand(cid=f"{cid}.p{round_idx}", seed=parent.seed, values=values,
                              regen=parent.regen, base_bank=parent.base_bank, parent=cid,
                              bank_override=keep)
            child.bonus = parent.bonus      # the reviewer's own repair inherits its rank
            self.evaluate(child)
            made += 1
        return made


_PROVIDER_KEYS = ("schemaVersion", "requestId", "kind", "settings", "effectiveControls", "locks",
                  "armTick", "earliestRevealTick")


def _provider_request(request: Mapping[str, Any], fz: _Frozen) -> Dict[str, Any]:
    """Whitelisted copy of the request with frozen settings filled in. Providers
    see the resolved genre/key/scale/length/variation, controls and locks, never
    the active snapshot/bank, routing or other payload (spec §5, §6.4)."""
    out = {k: request[k] for k in _PROVIDER_KEYS if k in request}
    s = dict(request.get("settings") or {})
    st = fz.settings
    s.update({"genre": st.genre, "customGenre": st.custom_genre, "root": st.root,
              "scale": list(st.scale), "phraseBars": st.phrase_bars, "variation": fz.variation})
    out["settings"] = s
    out["locks"] = list(fz.locks)
    return out


def generate(request: Mapping[str, Any], active: Snapshot, planner, reviewer, *,
             limits: Limits = Limits(), cancel: Any = None,
             clock: Optional[Callable[[], float]] = None,
             render_fn: Optional[Callable[..., Sequence[NoteEvent]]] = None,
             validator: Optional[Callable[[Snapshot, Sequence[NoteEvent]], Sequence[str]]] = None
             ) -> GenerationResult:
    """Run one generation request (spec §5.1). Never mutates ``active``."""
    limits = limits.bounded()
    clock = clock or time.monotonic
    render_fn = render_fn or _default_render
    rid = request.get("requestId", "") if isinstance(request, Mapping) else ""
    rid = rid if isinstance(rid, str) else ""
    diag: Dict[str, Any] = {"requestId": rid}

    def result(status, snap=None, kind=None, score=None):
        return GenerationResult(status=status, snapshot=snap, request_id=rid, kind=kind,
                                score=score, diagnostics=diag)

    try:
        fz = _freeze(request, active)
    except RequestError as e:
        diag["error"] = f"invalid_request: {e}"
        return result(GenerationStatus.ERROR)
    kind = fz.kind
    if validator is None:
        validator = lambda snap, events: _external_violations(snap, events, fz)  # noqa: E731
    diag.update({"kind": kind.value, "seed": str(fz.seed), "genre": fz.settings.genre,
                 "profileHints": list(fz.profile.hints), "revealPhase": fz.reveal_phase})
    allowed = allowed_fields(kind, fz.locks)
    provider_request = _provider_request(request, fz)
    run = None
    try:
        run = _Run(fz, limits, cancel, clock, render_fn, validator)
        diag.update(run.diag)
        run.check()
        # 2. plan
        recipe = run.call_provider(lambda: planner.plan(provider_request, allowed, limits.as_mapping()), "planner")
        try:
            specs = validate_recipe(recipe, fz, allowed)
        except RecipeError as e:
            diag["error"] = f"invalid_recipe: {e}"
            return result(GenerationStatus.ERROR, kind=kind)
        diag["planner"] = {"provider": str(recipe.provider), "isAi": bool(recipe.is_ai),
                           "rationale": str(recipe.rationale)[:500], "fields": sorted(specs)}
        specs = fill_defaults(specs, fz, allowed)
        # 3/4. initial candidates
        run.batch(specs, 0, limits.initial_candidates)
        # 5. critique rounds
        for rnd in range(1, limits.max_rounds + 1):
            top = run.ranked()[:limits.top_k]
            if not top:
                if run.budget <= 0:
                    break
                run.batch(specs, rnd, limits.initial_candidates)
                continue
            summaries = [run.summary(c, allowed) for c in top]
            review = run.call_provider(lambda: reviewer.review(provider_request, summaries, METRICS_DOC), "reviewer")
            made = run.apply_review(review, top, allowed, rnd)
            if not run.passing() and run.budget > 0:
                run.batch(specs, rnd, limits.initial_candidates)
            elif made == 0:
                break
        # 6. select
        run.check()
        diag["candidates"] = [{"id": c.cid, "parent": c.parent,
                               "theory": ("melody" if c.bank_override is not None and c.theory
                                          else "rotation" if c.theory else None),
                               "score": round(c.report.total, 4) if c.report else None,
                               "bonus": round(c.bonus, 4), "violations": list(c.violations[:5])}
                              for c in (run.cands[i] for i in run.order)]
        diag["evaluated"] = len(run.cands)
        passing = run.passing()
        if not passing:
            diag["outcome"] = "NO MATCH"
            return result(GenerationStatus.NO_MATCH, kind=kind)
        best = passing[0]
        final = replace(best.snapshot, request_id=fz.request_id, parent_revision=fz.parent_revision,
                        generation_id=str(uuid.uuid5(_NS, f"{fz.request_id}:{fz.seed}:{best.cid}")))
        events = tuple(render_fn(final, fz.candidate_controls))
        recheck = hard_checks(final, events, fz) + list(validator(final, events))
        if events != best.events or recheck:
            diag["error"] = f"final revalidation failed: {recheck[:5] or 'render parity'}"
            return result(GenerationStatus.ERROR, kind=kind)
        run.check()
        diag["selected"] = {"id": best.cid, "report": best.report.as_dict(), "bonus": best.bonus}
        return result(GenerationStatus.READY, final, kind, best.report.total)
    except _Canceled:
        diag["outcome"] = "canceled"
        return result(GenerationStatus.CANCELED, kind=kind)
    except _Deadline:
        diag["error"] = "deadline exceeded"
        return result(GenerationStatus.ERROR, kind=kind)
    except _ProviderFailed as e:
        diag["error"] = str(e)
        return result(GenerationStatus.ERROR, kind=kind)
    except Exception as e:  # never let a worker failure disturb playback
        diag["error"] = f"internal: {type(e).__name__}: {e}"
        return result(GenerationStatus.ERROR, kind=kind)
