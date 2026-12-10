"""Generation request state machine (spec §2.2, §2.4, §3, §3.1).

States: IDLE -> ARMED -> WORKING -> READY -> COMMIT -> IDLE.

Bar indexing convention
-----------------------
Ticks are absolute song ticks; **bar 1 starts at tick 0**, so bar ``n``
(1-indexed, as in the spec example) spans ``[(n-1)*3840, n*3840)``.
``bar_of_tick(t) = t // 3840 + 1``. Spec example: a press mid-bar 7
(tick 6*3840+1920) arms at bar 8 (tick 7*3840); earliest reveal = arm + one
phrase = bar 12 (tick 11*3840); a late result moves to bar 16, 20, ...

Timing rules
------------
* Playing: press anywhere in bar n arms at the start of bar n+1 (a press exactly
  on a bar's first tick is "in" that bar, so it also arms at the next bar).
  The job is dispatched to the worker at the arm tick (ARMED -> WORKING).
* Stopped: the job is dispatched immediately (private preparation); the arm
  point is resolved when transport starts, at the first full bar boundary at or
  after the start position.
* Reveal boundaries are ``arm + k*P`` (k >= 1, P = active phrase ticks captured
  at press). A result ready at tick r commits at the smallest such boundary >= r.
  Early results are held (faithful delayed reveal).
* Dedupe: a press of the same kind while a request is unresolved is ignored.
  Supersede: a press of a different kind cancels the in-flight request
  (cancellation token) and starts a new one (New Composition included).
* Staleness: a review-affecting change after dispatch discards any staged
  candidate, revokes the worker token and restarts at the next bar against the
  latest controls (one restart per bar, max 2, then a fresh press is required).
  A restart keeps the original arm point, so the reveal grid is unchanged.
* Timeout: no valid result by ``arm + timeout_phrases*P`` -> IDLE with error.
* Discontinuities (stop/seek/loop wrap) cancel the request (MVP).
* Revert (F13): swap active <-> previous at the next bar boundary (stopped: the
  first full bar at/after transport start) through the normal commit path. It
  cancels any ARMED/WORKING/READY request (its candidate is never committed);
  a later generation press cancels a pending Revert (newest press wins);
  a repeated Revert press while one is pending is ignored; with no previous
  snapshot it is ignored and the status shows the reason.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable, List, Optional

from .controls import MAX_RESTARTS, REASON_NO_PREVIOUS, REASON_STALE_EXHAUSTED, RestartBudget
from .types import BAR_TICKS, RequestKind, Snapshot


def bar_of_tick(tick: int) -> int:
    """1-indexed bar containing ``tick`` (bar 1 starts at tick 0)."""
    return tick // BAR_TICKS + 1


def bar_start_tick(bar: int) -> int:
    """First tick of 1-indexed ``bar``."""
    return (bar - 1) * BAR_TICKS


def next_bar_after(tick: int) -> int:
    """Start of the bar following the bar that contains ``tick`` (strictly > tick)."""
    return (tick // BAR_TICKS + 1) * BAR_TICKS


def bar_at_or_after(tick: int) -> int:
    """First full bar boundary at or after ``tick``."""
    return -(-tick // BAR_TICKS) * BAR_TICKS


class State(str, Enum):
    IDLE = "IDLE"
    ARMED = "ARMED"
    WORKING = "WORKING"
    READY = "READY"
    COMMIT = "COMMIT"


# Compact panel labels (spec §2: READY / WORKING / QUEUED / ERROR).
UI_LABELS = {
    State.IDLE: "READY",       # device ready to accept a request
    State.ARMED: "QUEUED",
    State.WORKING: "WORKING",
    State.READY: "QUEUED",     # approved, waiting for its reveal boundary
    State.COMMIT: "WORKING",
}


@dataclass(frozen=True)
class Status:
    """Everything the UI may know. Deliberately nothing about staged content (T17)."""
    state: str
    label: str
    target_bar: Optional[int]
    error: Optional[str]


@dataclass
class Request:
    request_id: str
    kind: RequestKind
    press_tick: Optional[int]
    phrase_ticks: int
    active_revision: int
    config_revision: int
    arm_tick: Optional[int] = None
    token: Optional[int] = None        # current worker job token; None = revoked
    restart_tick: Optional[int] = None
    commit_tick: Optional[int] = None
    deadline_tick: Optional[int] = None
    budget: Optional[RestartBudget] = None


@dataclass(frozen=True)
class CandidateResult:
    """Worker -> transport message carried by the SPSC queue."""
    request_id: str
    token: int
    snapshot: Optional[Snapshot] = None
    error: Optional[str] = None
    checksum: Optional[str] = None


@dataclass(frozen=True)
class Dispatch:
    request: Request
    token: int
    restart: bool


@dataclass(frozen=True)
class Commit:
    request: Request
    candidate: Snapshot


@dataclass(frozen=True)
class RevertCommit:
    """Swap active <-> previous now (normal commit path, no worker involved)."""
    tick: int


@dataclass(frozen=True)
class Cancel:
    request_id: str
    token: int
    reason: str


class RequestStateMachine:
    """Single-request scheduler; driven by the transport thread with explicit ticks."""

    def __init__(self, instance_id: str, timeout_phrases: int = 4,
                 max_restarts: int = MAX_RESTARTS) -> None:
        self.instance_id = instance_id
        self.timeout_phrases = timeout_phrases
        self.max_restarts = max_restarts
        self.state = State.IDLE
        self.request: Optional[Request] = None
        self._candidate: Optional[Snapshot] = None   # staging slot (inactive)
        self.error: Optional[str] = None
        self._req_counter = 0
        self._token_counter = 0
        self.cancellations: List[Cancel] = []        # drained by the engine -> worker
        self.revert_pending = False
        self.revert_tick: Optional[int] = None

    # -- helpers
    def _revoke(self, reason: str) -> None:
        r = self.request
        if r is not None and r.token is not None:
            self.cancellations.append(Cancel(r.request_id, r.token, reason))
            r.token = None

    def _to_idle(self, error: Optional[str] = None) -> None:
        self.state = State.IDLE
        self.request = None
        self._candidate = None
        self.error = error

    def _boundary_at_or_after(self, r: Request, tick: int) -> int:
        k = max(1, -(-(tick - r.arm_tick) // r.phrase_ticks))
        return r.arm_tick + k * r.phrase_ticks

    def _set_arm(self, r: Request, arm: int) -> None:
        r.arm_tick = arm
        r.deadline_tick = arm + self.timeout_phrases * r.phrase_ticks

    @property
    def has_candidate(self) -> bool:
        return self._candidate is not None

    # -- inputs
    def press(self, kind: RequestKind, tick: Optional[int], playing: bool,
              phrase_ticks: int, active_revision: int, config_revision: int,
              allowed: bool = True, reason: str = "") -> str:
        """Returns 'accepted' | 'superseded' | 'ignored' | 'rejected'."""
        if not allowed:
            if self.request is None:
                self.error = reason
            return "rejected"
        if self.request is not None and self.request.kind is kind:
            return "ignored"
        outcome = "accepted"
        if self.revert_pending:          # newest deliberate press wins
            self.revert_pending, self.revert_tick = False, None
            outcome = "superseded"
        if self.request is not None:
            self._revoke("superseded")
            outcome = "superseded"
        self._req_counter += 1
        r = Request(
            request_id=f"{self.instance_id}:req{self._req_counter}",
            kind=kind, press_tick=tick, phrase_ticks=phrase_ticks,
            active_revision=active_revision, config_revision=config_revision,
            budget=RestartBudget(self.max_restarts),
        )
        if playing and tick is not None:
            self._set_arm(r, next_bar_after(tick))
        self.request = r
        self._candidate = None
        self.error = None
        self.state = State.ARMED
        return outcome

    def request_revert(self, tick: Optional[int], playing: bool, has_previous: bool) -> str:
        """Returns 'scheduled' | 'ignored' | 'rejected'."""
        if not has_previous:
            if self.request is None:
                self.error = REASON_NO_PREVIOUS
            return "rejected"
        if self.revert_pending:
            return "ignored"
        if self.request is not None:
            self._revoke("revert")
            self._to_idle(None)
        self.error = None
        self.revert_pending = True
        self.revert_tick = next_bar_after(tick) if (playing and tick is not None) else None
        return "scheduled"

    def on_transport_start(self, tick: int) -> None:
        if self.revert_pending and self.revert_tick is None:
            self.revert_tick = bar_at_or_after(tick)
        r = self.request
        if r is not None and r.arm_tick is None:
            self._set_arm(r, bar_at_or_after(tick))
            if self.state is State.READY:
                r.commit_tick = self._boundary_at_or_after(r, tick)

    def poll(self, tick: Optional[int], playing: bool) -> List[object]:
        """Run boundary actions due at ``tick`` (None/not playing = stopped)."""
        actions: List[object] = []
        if (self.revert_pending and playing and self.revert_tick is not None
                and tick >= self.revert_tick):
            self.revert_pending, self.revert_tick = False, None
            actions.append(RevertCommit(tick))
            return actions
        r = self.request
        if r is None:
            return actions
        # Dispatch (ARMED -> WORKING): at arm tick, or immediately when stopped.
        if self.state is State.ARMED and (not playing or (r.arm_tick is not None and tick >= r.arm_tick)):
            actions.append(self._dispatch(r, restart=False))
        # Stale restart.
        if r.restart_tick is not None and (not playing or tick >= r.restart_tick):
            r.restart_tick = None
            r.budget.dispatched()
            actions.append(self._dispatch(r, restart=True))
        if not playing or r.arm_tick is None:
            return actions
        if self.state is State.READY and r.commit_tick is not None:
            if tick == r.commit_tick:
                self.state = State.COMMIT
                actions.append(Commit(r, self._candidate))
                return actions
            if tick > r.commit_tick:  # missed (should not happen): next boundary
                r.commit_tick = self._boundary_at_or_after(r, tick)
        if self.state is State.WORKING and r.deadline_tick is not None and tick >= r.deadline_tick:
            self._revoke("timeout")
            self._to_idle("timeout")
        return actions

    def _dispatch(self, r: Request, restart: bool) -> Dispatch:
        self._token_counter += 1
        r.token = self._token_counter
        self.state = State.WORKING
        return Dispatch(r, r.token, restart)

    def next_event_tick(self, after: int) -> Optional[int]:
        if self.revert_pending and self.revert_tick is not None and self.revert_tick > after:
            return self.revert_tick
        r = self.request
        if r is None:
            return None
        ticks = []
        if self.state is State.ARMED and r.arm_tick is not None:
            ticks.append(r.arm_tick)
        if r.restart_tick is not None:
            ticks.append(r.restart_tick)
        if self.state is State.READY and r.commit_tick is not None:
            ticks.append(r.commit_tick)
        if self.state is State.WORKING and r.deadline_tick is not None:
            ticks.append(r.deadline_tick)
        ticks = [t for t in ticks if t > after]
        return min(ticks) if ticks else None

    def on_result(self, result: CandidateResult, now_tick: Optional[int],
                  validate: Callable[[CandidateResult], Optional[str]]) -> str:
        """Returns 'accepted' | 'discarded' | 'error' | 'invalid'."""
        r = self.request
        if (r is None or self.state is not State.WORKING or r.token is None
                or result.request_id != r.request_id or result.token != r.token):
            return "discarded"     # superseded, stale, cancelled or foreign instance
        if result.error is not None or result.snapshot is None:
            self._revoke("error")
            self._to_idle((result.error or "no result")[:40])
            return "error"
        problem = validate(result)
        if problem is not None:
            self._revoke("invalid")
            self._to_idle("invalid candidate")
            return "invalid"
        self._candidate = result.snapshot
        self.state = State.READY
        if r.arm_tick is not None and now_tick is not None:
            r.commit_tick = self._boundary_at_or_after(r, max(now_tick, r.arm_tick))
        return "accepted"

    def mark_stale(self, tick: Optional[int], playing: bool) -> str:
        """A review-affecting change happened. Returns 'none' | 'restart' |
        'coalesced' | 'exhausted'."""
        r = self.request
        if r is None or self.state not in (State.WORKING, State.READY):
            return "none"        # ARMED captures latest controls at dispatch anyway
        self._candidate = None
        r.commit_tick = None
        self._revoke("stale")
        self.state = State.WORKING
        if playing and tick is not None:
            restart_tick = next_bar_after(tick)
        else:
            restart_tick = tick if tick is not None else 0
        # Stopped: restarts run at the next poll; an undispatched one coalesces.
        verdict = r.budget.request(restart_tick // BAR_TICKS if playing else 0)
        if verdict == RestartBudget.EXHAUSTED:
            self._to_idle(REASON_STALE_EXHAUSTED)
            return "exhausted"
        if verdict == RestartBudget.SCHEDULED:
            r.restart_tick = restart_tick
            return "restart"
        return "coalesced"

    def cancel(self, reason: str, error: Optional[str] = None) -> bool:
        """Cancel the request and any pending Revert (stop/seek/loop wrap/meter)."""
        had_revert = self.revert_pending
        self.revert_pending, self.revert_tick = False, None
        if self.request is None:
            if error:
                self.error = error
            return had_revert
        self._revoke(reason)
        self._to_idle(error)
        return True

    def complete_commit(self) -> None:
        self._to_idle(None)

    def clear_error(self) -> None:
        self.error = None

    def status(self, now_tick: Optional[int] = None) -> Status:
        if self.state is State.IDLE and self.error:
            return Status(State.IDLE.value, "ERROR", None, self.error)
        if self.revert_pending:
            tb = bar_of_tick(self.revert_tick) if self.revert_tick is not None else None
            return Status(State.READY.value, UI_LABELS[State.READY], tb, None)
        target = None
        r = self.request
        if r is not None and r.arm_tick is not None:
            t = r.commit_tick
            if t is None:
                t = self._boundary_at_or_after(r, max(now_tick or 0, r.arm_tick))
            target = bar_of_tick(t)
        return Status(self.state.value, UI_LABELS[self.state], target, None)
