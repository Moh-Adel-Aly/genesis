"""Manual overrides, pending vs active settings, request admission and staleness
(spec §2.1, §2.3, §2.4).

Pure, deterministic bookkeeping. The transport simulator decides *when* things
happen (ticks); this module decides *what* is allowed and what a change means.

Rules implemented
-----------------
* Turning a knob latches a manual override immediately (AI never fights
  hardware); it becomes audible at its designated boundary (``apply_tick``).
* AI Rhythm and New Composition release ordinary rhythm/activity overrides when
  committed; New Melody preserves them. Variation is never AI-controlled and is
  never released.
* Pending settings are separate from active settings. If pending key, scale or
  phrase length differs from active, only New Composition is allowed.
  AI Rhythm / New Melody may adopt a pending *genre* only when the structural
  settings match.
* Revert (F13) swaps active <-> previous snapshot; it keeps every knob
  override, mask, lock and forced step latched (see ``revert_target``).
* A knob or configuration change after a request was dispatched invalidates it
  if it affects the reviewed output; restarts are debounced to one per bar and
  at most ``MAX_RESTARTS`` per request, after which a fresh press is required.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Dict, FrozenSet, List, Mapping, Optional, Tuple

from .triggers import (
    KNOB_IDS,
    PARAM_BY_ID,
    RHYTHM_ACTIVITY_IDS,
    clamp01,
    division_ticks_to_knob,
    knob_to_activity,
    knob_to_division,
    knob_to_rotation,
    knob_to_steps,
    knob_to_variation,
    pulses_to_knob,
    rotation_to_knob,
    steps_to_knob,
)
from .types import Constraints, EffectiveControls, Lane, RequestKind, Settings, Snapshot

MAX_RESTARTS = 2

# Short reason strings (status shows these verbatim; keep them short).
REASON_STRUCTURAL = "key/scale/length change needs New Composition"
REASON_NO_PITCH = "no pitch degrees enabled"
REASON_UNSUPPORTED_METER = "unsupported meter"
REASON_OFFLINE = "offline bounce"
REASON_STALE_EXHAUSTED = "controls changed; press again"
REASON_NO_PREVIOUS = "no previous snapshot"   # Revert unavailable (F13)

# Which manual knobs affect the *reviewed output* of each request kind.
# Every request reviews the full four-lane render (spec §2.2), so all rhythm and
# activity knobs matter for all kinds. Variation only applies to the next request
# (spec §2.1) and does not change what a finished candidate renders.
REVIEW_AFFECTING_KNOBS: Mapping[RequestKind, FrozenSet[str]] = {
    RequestKind.RHYTHM: frozenset(RHYTHM_ACTIVITY_IDS),
    RequestKind.MELODY: frozenset(RHYTHM_ACTIVITY_IDS),
    RequestKind.COMPOSITION: frozenset(RHYTHM_ACTIVITY_IDS),
}

_ACTIVITY_LANES = {
    "lane.bass.activity": Lane.BASS,
    "lane.pad.activity": Lane.PAD,
    "lane.counter.activity": Lane.COUNTER,
}


def knob_affects(kind: RequestKind, param_id: str) -> bool:
    return param_id in REVIEW_AFFECTING_KNOBS[kind]


# --- Manual overrides ------------------------------------------------------

@dataclass(frozen=True)
class PendingKnob:
    apply_tick: int
    seq: int
    param_id: str
    value: float


class ControlState:
    """Latched manual overrides and their boundary-scheduled application.

    ``latched``: every override the performer has set (including not yet applied).
    ``applied``: overrides currently audible (what the renderer sees).
    """

    def __init__(self) -> None:
        self._applied: Dict[str, float] = {}
        self._latched: Dict[str, float] = {}
        self._pending: List[PendingKnob] = []
        self._seq = 0
        self.variation: float = PARAM_BY_ID["generation.variation"].default
        self.revision = 0

    # -- input
    def set_knob(self, param_id: str, value: float, apply_tick: Optional[int]) -> None:
        """Latch a knob turn. ``apply_tick=None`` applies immediately (transport stopped)."""
        if param_id not in PARAM_BY_ID:
            raise KeyError(param_id)
        v = clamp01(value)
        self.revision += 1
        if param_id == "generation.variation":
            self.variation = knob_to_variation(v)  # next request; never boundary-gated
            return
        self._latched[param_id] = v
        # A newer turn of the same knob replaces an older not-yet-applied one.
        self._pending = [p for p in self._pending if p.param_id != param_id]
        if apply_tick is None:
            self._applied[param_id] = v
        else:
            self._seq += 1
            self._pending.append(PendingKnob(apply_tick, self._seq, param_id, v))

    def apply_due(self, tick: int) -> bool:
        """Apply pending changes whose boundary is <= tick. Returns True if any applied."""
        due = [p for p in self._pending if p.apply_tick <= tick]
        if not due:
            return False
        for p in sorted(due, key=lambda p: (p.apply_tick, p.seq)):
            self._applied[p.param_id] = p.value
        self._pending = [p for p in self._pending if p.apply_tick > tick]
        return True

    def apply_all(self) -> bool:
        if not self._pending:
            return False
        for p in sorted(self._pending, key=lambda p: (p.apply_tick, p.seq)):
            self._applied[p.param_id] = p.value
        self._pending = []
        return True

    def next_apply_tick(self, after: int) -> Optional[int]:
        ticks = [p.apply_tick for p in self._pending if p.apply_tick > after]
        return min(ticks) if ticks else None

    def has_pending(self) -> bool:
        return bool(self._pending)

    # -- commit
    def release_for_commit(self, kind: RequestKind) -> Tuple[str, ...]:
        """Spec §2.4: AI Rhythm / New Composition release ordinary rhythm/activity
        overrides on commit; New Melody preserves them. Pending (not yet applied)
        turns are performer intent issued after the request and are kept."""
        if kind is RequestKind.MELODY:
            return ()
        pending_ids = {p.param_id for p in self._pending}
        released = tuple(pid for pid in RHYTHM_ACTIVITY_IDS
                         if pid in self._applied and pid not in pending_ids)
        for pid in released:
            del self._applied[pid]
            self._latched.pop(pid, None)
        if released:
            self.revision += 1
        return released

    # -- views
    def overrides(self) -> Mapping[str, float]:
        return dict(self._applied)

    def latched(self) -> Mapping[str, float]:
        return dict(self._latched)

    def effective(self, snapshot: Snapshot) -> EffectiveControls:
        """Audible overlay for the renderer (applied overrides only)."""
        return build_effective(self._applied, snapshot, self.variation)

    def hints(self, snapshot: Snapshot) -> EffectiveControls:
        """Latest performer intent (latched, incl. not-yet-applied) for a job."""
        return build_effective(self._latched, snapshot, self.variation)

    def display(self, snapshot: Snapshot) -> Dict[str, float]:
        """Normalized values of the *active* state for Remote Controls feedback.
        Never reflects staged candidates (spec §2.4, T17)."""
        r = snapshot.rhythm
        out: Dict[str, float] = {
            "rhythm.density": pulses_to_knob(r.pulses, r.steps),
            "rhythm.steps": steps_to_knob(r.steps),
            "rhythm.rotation": rotation_to_knob(r.rotation, r.steps),
            "rhythm.division": division_ticks_to_knob(r.division_ticks),
        }
        for pid, lane in _ACTIVITY_LANES.items():
            rule = r.lane_gates.get(lane) if r.lane_gates else None
            out[pid] = clamp01(rule.activity) if rule is not None else PARAM_BY_ID[pid].default
        out.update(self._applied)
        out["generation.variation"] = self.variation
        return {pid: out[pid] for pid in KNOB_IDS}


def build_effective(overrides: Mapping[str, float], snapshot: Snapshot,
                    variation: float) -> EffectiveControls:
    r = snapshot.rhythm
    steps: Optional[int] = None
    if "rhythm.steps" in overrides:
        steps = knob_to_steps(overrides["rhythm.steps"])
    eff_steps = steps if steps is not None else r.steps
    rotation: Optional[int] = None
    if "rhythm.rotation" in overrides:
        rotation = knob_to_rotation(overrides["rhythm.rotation"], eff_steps)
    elif steps is not None:
        # §2.1: the rotation *normalized* value is retained when steps change.
        rotation = knob_to_rotation(rotation_to_knob(r.rotation, r.steps), eff_steps)
    return EffectiveControls(
        density=clamp01(overrides["rhythm.density"]) if "rhythm.density" in overrides else None,
        steps=steps,
        rotation=rotation,
        division=knob_to_division(overrides["rhythm.division"]) if "rhythm.division" in overrides else None,
        bass_activity=knob_to_activity(overrides["lane.bass.activity"]) if "lane.bass.activity" in overrides else None,
        pad_activity=knob_to_activity(overrides["lane.pad.activity"]) if "lane.pad.activity" in overrides else None,
        counter_activity=knob_to_activity(overrides["lane.counter.activity"]) if "lane.counter.activity" in overrides else None,
        variation=variation,
    )


def revert_target(previous: Snapshot, current: Snapshot) -> Snapshot:
    """Snapshot that a Revert makes active (spec §2.2 Revert semantics).

    Bank, pitch/rhythm domains, settings and generation ID come from ``previous``
    exactly (a known reviewed state, even if pending settings differ). User hard
    constraints (masks, locks, routing, latency offsets) and explicitly forced
    master steps stay as currently latched."""
    return replace(previous,
                   constraints=current.constraints,
                   rhythm=replace(previous.rhythm, force_steps=current.rhythm.force_steps))


# --- Pending vs active settings ---------------------------------------------

def structural_key(s: Settings) -> Tuple:
    return (s.root, tuple(s.scale), s.phrase_bars)


class SettingsState:
    """Active settings (from the committed snapshot) and pending edits (§2.3)."""

    def __init__(self, active: Settings) -> None:
        self.active = active
        self.pending = active
        self.revision = 0

    def edit(self, **changes) -> Settings:
        """Edit pending settings (genre, custom_genre, root, scale, phrase_bars)."""
        self.pending = replace(self.pending, **changes)
        self.revision += 1
        return self.pending

    def structural_mismatch(self) -> bool:
        return structural_key(self.pending) != structural_key(self.active)

    def differs(self) -> bool:
        return self.pending != self.active

    def allowed(self, kind: RequestKind, constraints: Constraints) -> Tuple[bool, str]:
        if not any(constraints.pitch_mask):
            return False, REASON_NO_PITCH
        if kind is not RequestKind.COMPOSITION and self.structural_mismatch():
            return False, REASON_STRUCTURAL
        return True, ""

    def job_settings(self, kind: RequestKind) -> Settings:
        """Settings the worker must generate against."""
        if kind is RequestKind.COMPOSITION:
            return self.pending
        # Single-domain requests keep active structure; adopt pending genre only.
        return replace(self.active, genre=self.pending.genre, custom_genre=self.pending.custom_genre)

    def on_commit(self, committed: Settings) -> None:
        self.active = committed


# --- Restart debounce -------------------------------------------------------

class RestartBudget:
    """At most one restart per bar and ``max_restarts`` per request (§2.4)."""

    SCHEDULED = "scheduled"
    COALESCED = "coalesced"
    EXHAUSTED = "exhausted"

    def __init__(self, max_restarts: int = MAX_RESTARTS) -> None:
        self.max_restarts = max_restarts
        self.used = 0
        self.scheduled_bar: Optional[int] = None

    def request(self, restart_bar: int) -> str:
        """``restart_bar``: 0-indexed bar at whose start the restart would run."""
        if self.scheduled_bar is not None and self.scheduled_bar >= restart_bar:
            return self.COALESCED
        if self.used >= self.max_restarts:
            return self.EXHAUSTED
        self.used += 1
        self.scheduled_bar = restart_bar
        return self.SCHEDULED

    def dispatched(self) -> None:
        self.scheduled_bar = None
