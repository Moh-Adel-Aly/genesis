"""Block-based realtime transport simulator (spec §3, §3.1, §4.5, §8, v1.1 F13/F14).

Host-independent model of what the device's transport/audio thread must do.
Later Java/Nitro code is tested against it. Deterministic, no wall clock.

Threads modelled
----------------
* Transport thread = ``Engine.process``. Owns the active and previous snapshot
  pointers, phase origin, held-note registry, output queue and the request state
  machine. It never builds snapshots; it only swaps a fully built immutable one
  at a boundary.
* Worker = anything that drains ``Engine.job_outbox`` (``Job`` / ``Cancel``) and
  pushes ``CandidateResult`` into ``Engine.result_queue``: a bounded
  single-producer/single-consumer ring. ``ScriptedWorker`` drives it
  deterministically in tests.

Block contract
--------------
``process(block_start_tick, block_end_tick, transport_events)`` covers the
half-open song-tick range ``[start, end)``. Events carry absolute ticks within
the block. ``seek`` / ``loop_wrap`` must be at ``tick == start`` (the new
position). A block whose start differs from the previous block's end while
playing is treated as an implicit seek. Output is ``MidiEvent`` with its musical
``tick`` (never altered), its absolute output ``sample`` and the sample
``offset`` inside the block.

Two-stage pipeline (F14 per-lane latency offsets)
-------------------------------------------------
1. Musical stage: renders ticks ``[cursor, music_end)``; owns phase, commits,
   held-note registry. Offs precede ons at any tick.
2. Output stage: each event's output sample is ``S(tick) + laneOffsetSamples``
   (``round_half_up(ms*sr/1000)``, ms clamped to -100..100, tempo independent).
   The musical stage runs ahead of the output by the largest negative offset
   (bounded lookahead <= 100 ms, converted with the tempo map) so early lanes can
   be sent on time. Pending output is held in a bounded queue; emission order
   is (sample, musical order), so per-lane off-before-on order is preserved.
   A wire-state guard per (channel, pitch) inserts an off before any on that
   would stack and drops offs for notes not sounding, so the MIDI stream is
   always well-formed. Stop/seek/loop-wrap/disconnect drop all queued
   (not yet sent) events and send scoped offs for everything sounding on the
   wire, so no early-sent old event can sound afterwards.
   With non-zero lookahead, control events (knobs, presses, settings) take
   musical effect at ``max(tick, musical cursor)``: up to one lookahead late,
   deterministically. With all offsets 0 the pipeline degenerates exactly to
   in-place rendering.

The renderer is injected: ``renderer(snapshot, controls) -> Iterable[NoteEvent]``
returning phrase-relative events in ``[0, B)`` (compatible with
``render.render(snapshot, controls=None, start=0, end=None)``). Its output is
cached per (snapshot, effective controls) - the "precomputed schedule".
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .controls import (
    REASON_OFFLINE,
    REASON_UNSUPPORTED_METER,
    ControlState,
    SettingsState,
    knob_affects,
    revert_target,
)
from .notes import NOTE_OFF, NOTE_ON, OFF_VELOCITY, HeldNoteRegistry, MidiEvent, NoteKey
from .statemachine import (
    Cancel,
    CandidateResult,
    Commit,
    Dispatch,
    RequestStateMachine,
    RevertCommit,
    Status,
    bar_at_or_after,
)
from .triggers import APPLY_BAR, APPLY_STEP, PARAM_BY_ID, REVERT, TriggerBank
from .types import (
    CELLS_PER_BAR,
    DIVISION_TICKS,
    PHRASE_BARS_ALLOWED,
    PPQ,
    Constraints,
    EffectiveControls,
    Lane,
    NoteEvent,
    RequestKind,
    Settings,
    Snapshot,
    phrase_ticks,
)

Renderer = Callable[..., Iterable[NoteEvent]]
LATENCY_MIN_MS = -100
LATENCY_MAX_MS = 100
OUTPUT_QUEUE_CAPACITY = 4096


# --- Tempo map ----------------------------------------------------------------

class TempoMap:
    """Piecewise-constant tempo; exact rational tick<->sample conversion.

    Tempo changes alter sample positions only, never ticks (musical positions
    and bank phase are tick based, spec §3)."""

    def __init__(self, sample_rate: int = 48000, bpm: float = 120.0) -> None:
        if sample_rate <= 0 or bpm <= 0:
            raise ValueError("sample_rate and bpm must be positive")
        self.sample_rate = sample_rate
        self._segs: List[Tuple[int, Fraction]] = [(0, Fraction(bpm))]

    def set_tempo(self, tick: int, bpm: float) -> None:
        if bpm <= 0:
            raise ValueError("bpm must be positive")
        tick = max(0, tick)
        self._segs = [s for s in self._segs if s[0] < tick]
        self._segs.append((tick, Fraction(bpm)))

    def _spt(self, bpm: Fraction) -> Fraction:
        return Fraction(self.sample_rate * 60) / (bpm * PPQ)

    def _walk(self):
        """Yield (t0, t1 or None, samples_at_t0, samples_per_tick)."""
        acc = Fraction(0)
        for i, (t0, bpm) in enumerate(self._segs):
            t1 = self._segs[i + 1][0] if i + 1 < len(self._segs) else None
            spt = self._spt(bpm)
            yield t0, t1, acc, spt
            if t1 is not None:
                acc += (t1 - t0) * spt

    def tick_to_sample_exact(self, tick: int) -> Fraction:
        if tick < 0:
            raise ValueError("negative tick")
        for t0, t1, acc, spt in self._walk():
            if t1 is None or tick < t1:
                return acc + (tick - t0) * spt
        raise AssertionError("unreachable")  # pragma: no cover

    def tick_to_sample(self, tick: int) -> int:
        e = self.tick_to_sample_exact(tick)
        return e.numerator // e.denominator

    def tick_at_or_after_sample(self, sample: int) -> int:
        """Smallest tick whose exact sample position is >= ``sample``."""
        if sample <= 0:
            return 0
        for t0, t1, acc, spt in self._walk():
            if t1 is not None and acc + (t1 - t0) * spt < sample:
                continue
            q = (Fraction(sample) - acc) / spt
            return max(t0, t0 + -(-q.numerator // q.denominator))
        raise AssertionError("unreachable")  # pragma: no cover

    def bpm_at(self, tick: int) -> float:
        bpm = self._segs[0][1]
        for t0, b in self._segs:
            if t0 <= tick:
                bpm = b
        return float(bpm)


def latency_samples(ms: int, sample_rate: int) -> int:
    """F14 offset in samples: round_half_up(ms * sr / 1000), ms clamped to ±100."""
    ms = max(LATENCY_MIN_MS, min(LATENCY_MAX_MS, int(ms)))
    return (2 * ms * sample_rate + 1000) // 2000


# --- Bounded SPSC ring ---------------------------------------------------------

class SpscQueue:
    """Bounded single-producer/single-consumer ring buffer.

    Python model of a lock-free ring: the producer publishes the slot, then the
    write index (release); the consumer reads the write index (acquire), then the
    slot. ``push`` on a full ring returns False and leaves contents untouched
    (the producer decides whether to retry or drop); ``pop`` on empty returns None.
    """

    def __init__(self, capacity: int) -> None:
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self.capacity = capacity
        self._buf: List[Any] = [None] * capacity
        self._read = 0
        self._write = 0
        self.rejected = 0

    def push(self, item: Any) -> bool:
        if self._write - self._read >= self.capacity:
            self.rejected += 1
            return False
        self._buf[self._write % self.capacity] = item
        self._write += 1
        return True

    def pop(self) -> Any:
        if self._read == self._write:
            return None
        i = self._read % self.capacity
        item, self._buf[i] = self._buf[i], None
        self._read += 1
        return item

    def __len__(self) -> int:
        return self._write - self._read


def payload_checksum(snapshot: Optional[Snapshot]) -> str:
    """Transport integrity checksum for the simulated worker->transport hand-off.

    Not the canonical content hash (see hashing.py); only detects corruption in
    transit. Deterministic for equal, identically constructed snapshots."""
    return hashlib.sha256(repr(snapshot).encode("utf-8")).hexdigest()[:16]


# --- Commands ---------------------------------------------------------------

@dataclass(frozen=True)
class TransportEvent:
    """kinds: play, stop, seek, loop_wrap, tempo, meter, param, settings,
    constraints, disconnect."""
    kind: str
    tick: int
    param_id: str = ""
    value: float = 0.0
    bpm: float = 0.0
    meter: Tuple[int, int] = (4, 4)
    payload: Any = None


@dataclass(frozen=True)
class Job:
    """Immutable job description handed to the worker."""
    instance_id: str
    request_id: str
    token: int
    kind: RequestKind
    base: Snapshot                 # active snapshot at dispatch (frozen inputs)
    settings: Settings             # settings the candidate must carry
    constraints: Constraints       # user hard constraints (must survive)
    hints: EffectiveControls       # latest knob values, search hints only
    variation: float
    active_revision: int
    phrase_ticks: int
    arm_tick: Optional[int]
    dispatch_tick: Optional[int]
    restart: bool = False


# --- Engine -------------------------------------------------------------------

_Mus = Tuple[MidiEvent, int]          # (musical event, lane offset in samples)


class Engine:
    def __init__(self, snapshot: Snapshot, renderer: Renderer, *,
                 instance_id: str = "genesis-1", sample_rate: int = 48000,
                 bpm: float = 120.0, offline: bool = False,
                 result_capacity: int = 2, job_capacity: int = 8,
                 note_capacity: int = 256, timeout_phrases: int = 4,
                 origin: int = 0, previous: Optional[Snapshot] = None) -> None:
        self.instance_id = instance_id
        self.renderer = renderer
        self.active = snapshot
        self.previous = previous                 # F13: one-level Revert slot (persisted)
        self.origin = origin                     # phase origin (song tick of phrase tick 0)
        self.active_revision = 0
        self.config_revision = 0
        self.offline = offline
        self.controls = ControlState()
        self.settings = SettingsState(snapshot.settings)
        self.sm = RequestStateMachine(instance_id, timeout_phrases=timeout_phrases)
        self.notes = HeldNoteRegistry(note_capacity)
        self.triggers = TriggerBank()
        self.tempo = TempoMap(sample_rate, bpm)
        self.result_queue = SpscQueue(result_capacity)   # worker -> transport
        self.job_outbox = SpscQueue(job_capacity)        # transport -> worker
        self.retired = SpscQueue(2)                      # old snapshots for off-thread reclaim
        self.playing = False
        self.meter_ok = True
        self.position: Optional[int] = None              # output tick
        self._mcursor: Optional[int] = None              # musical tick rendered up to
        self._last_end: Optional[int] = None
        self._block_floor = 0                            # no output before this sample
        self._outq: List[Tuple[int, int, int, MidiEvent]] = []   # (tick, offset, seq, event)
        self._seq = 0
        self._wire: Dict[Tuple[int, int], Optional[Lane]] = {}   # sounding on the wire
        self._cp_last: Dict[Tuple[int, int], int] = {}            # last emitted sample per (ch, pitch)
        self.output_dropped = 0
        self._jobs: Dict[int, Job] = {}
        self._pending_constraints: Optional[Tuple[int, Constraints]] = None
        self._cache_key: Optional[Tuple[int, EffectiveControls]] = None
        self._cache: List[NoteEvent] = []
        # Simulation diagnostics (not part of the realtime contract).
        self.commits: List[Tuple[int, str, str]] = []
        self.outcomes: List[Tuple[str, str]] = []

    # ---------------------------------------------------------------- public API
    def status(self) -> Status:
        return self.sm.status(self.position)

    def display_parameters(self) -> Dict[str, float]:
        return self.controls.display(self.active)

    def revert_available(self) -> bool:
        return self.previous is not None

    def effective_controls(self) -> EffectiveControls:
        return self.controls.effective(self.active)

    def phrase_ticks(self) -> int:
        return phrase_ticks(self.active.settings.phrase_bars)

    def phrase_position(self, tick: int) -> int:
        return (tick - self.origin) % self.phrase_ticks()

    def wire_sounding(self) -> Tuple[Tuple[int, int], ...]:
        return tuple(sorted(self._wire))

    def lane_offset_samples(self, lane: Optional[Lane]) -> int:
        if lane is None:
            return 0
        offs = getattr(self.active.constraints, "latency_offsets_ms", None) or {}
        return latency_samples(offs.get(lane, 0), self.tempo.sample_rate)

    def lookahead_samples(self) -> int:
        return max([0] + [-self.lane_offset_samples(l) for l in Lane])

    def set_offline(self, offline: bool) -> None:
        self.offline = offline
        if offline:
            self.sm.cancel("offline")
            self._jobs.clear()
            self._flush_cancels()

    def process(self, start: int, end: int,
                events: Sequence[TransportEvent] = ()) -> List[MidiEvent]:
        if end < start:
            raise ValueError("block end before start")
        evs = sorted(events, key=lambda e: e.tick)
        for e in evs:
            if not (start <= e.tick < end or e.tick == start):
                raise ValueError(f"event {e.kind} at {e.tick} outside block [{start},{end})")
            if e.kind in ("seek", "loop_wrap") and e.tick != start:
                raise ValueError("seek/loop_wrap must be at the block start (new position)")
        out: List[MidiEvent] = []
        base = self.tempo.tick_to_sample(start)
        self._block_floor = base
        explicit = any(e.kind in ("seek", "loop_wrap") for e in evs)
        if self.playing and self._last_end is not None and start != self._last_end and not explicit:
            self._discontinuity(start, out, "seek")
        self.position = start
        self._drain_results()
        for e in evs:
            self._advance(e.tick, out)
            self._handle(e, out)
        self._advance(end, out)
        self.position = end
        self._last_end = end if self.playing else None
        return [replace(m, offset=m.sample - base) for m in out]

    # ------------------------------------------------------------- output stage
    def _music_end(self, b: int) -> int:
        la = self.lookahead_samples()
        if la == 0:
            return b
        return max(b, self.tempo.tick_at_or_after_sample(self.tempo.tick_to_sample(b) + la))

    def _advance(self, b: int, out: List[MidiEvent]) -> None:
        if self.playing and self._mcursor is not None:
            me = self._music_end(b)
            if me > self._mcursor:
                mus: List[_Mus] = []
                self._run(self._mcursor, me, mus)
                self._mcursor = me
                self._enqueue(mus)
        self._emit_until(self.tempo.tick_to_sample(b), out)

    def _mo(self, evs: Iterable[MidiEvent]) -> List[_Mus]:
        return [(m, self.lane_offset_samples(m.lane)) for m in evs]

    def _enqueue(self, mus: List[_Mus]) -> None:
        for m, off in mus:
            if len(self._outq) >= OUTPUT_QUEUE_CAPACITY and m.kind == NOTE_ON:
                self.output_dropped += 1          # bounded; wire guard drops its off later
                continue
            self._seq += 1
            self._outq.append((m.tick, off, self._seq, m))

    def _emit_until(self, limit: int, out: List[MidiEvent]) -> None:
        if not self._outq:
            return
        ready, keep = [], []
        # Queue is in musical (seq) order. Per (channel, pitch) the output sample is
        # made non-decreasing in that order, so the wire sees exactly the musical
        # off/on sequence even if a lane's offset changed while a note was held.
        last = dict(self._cp_last)
        for item in self._outq:
            m = item[3]
            cp = (m.channel, m.pitch)
            s = max(self.tempo.tick_to_sample(item[0]) + item[1], self._block_floor,
                    last.get(cp, self._block_floor))
            last[cp] = s
            (ready if s < limit else keep).append((s, item))
        if not ready:
            return
        self._outq = [it for _, it in keep]
        ready.sort(key=lambda x: (x[0], x[1][2]))
        for s, (_, _, _, m) in ready:
            cp = (m.channel, m.pitch)
            self._cp_last[cp] = s
            if m.kind == NOTE_ON:
                if cp in self._wire:              # never stack: off before on on the wire
                    out.append(MidiEvent(NOTE_OFF, m.tick, m.channel, m.pitch, OFF_VELOCITY,
                                         None, s, 0, self._wire[cp]))
                self._wire[cp] = m.lane
                out.append(replace(m, sample=s))
            else:
                if cp not in self._wire:          # orphan: never sent
                    continue
                del self._wire[cp]
                out.append(replace(m, sample=s))

    def _wire_flush(self, tick: int, out: List[MidiEvent]) -> None:
        """Drop unsent output and send scoped offs for all notes sounding on the wire."""
        self.notes.release_all(tick)              # musical state cleared (offs superseded below)
        self._outq = []
        s = max(self.tempo.tick_to_sample(tick), self._block_floor)
        for (ch, p) in sorted(self._wire):
            out.append(MidiEvent(NOTE_OFF, tick, ch, p, OFF_VELOCITY, None, s, 0, self._wire[(ch, p)]))
        self._wire = {}

    # ------------------------------------------------------------- event handling
    def _mtick(self, tick: int) -> int:
        """Musical tick at which an output-time control event takes effect."""
        if self.playing and self._mcursor is not None:
            return max(tick, self._mcursor)
        return tick

    def _handle(self, e: TransportEvent, out: List[MidiEvent]) -> None:
        k = e.kind
        if k == "play":
            if not self.playing:
                self.playing = True
                self.position = e.tick
                self._mcursor = e.tick
                self.sm.on_transport_start(e.tick)
        elif k == "stop":
            if self.playing:
                self._wire_flush(e.tick, out)
                self.playing = False
                self._mcursor = None
                self.sm.cancel("stop")     # stop cancels queued commit/revert; bank retained
                self._jobs.clear()
                self._apply_all_pending()
        elif k in ("seek", "loop_wrap"):
            self._discontinuity(e.tick, out, k)
        elif k == "tempo":
            self.tempo.set_tempo(e.tick, e.bpm)
        elif k == "meter":
            ok = tuple(e.meter) == (4, 4)
            if not ok and self.meter_ok:
                self._wire_flush(e.tick, out)
                self.sm.cancel("meter", REASON_UNSUPPORTED_METER)
                self._jobs.clear()
            self.meter_ok = ok
        elif k == "param":
            self._param(e.param_id, e.value, self._mtick(e.tick))
        elif k == "settings":
            self._edit_settings(dict(e.payload or {}), self._mtick(e.tick))
        elif k == "constraints":
            self._edit_constraints(e.payload, self._mtick(e.tick))
        elif k == "disconnect":
            self._wire_flush(e.tick, out)          # best effort, then forget
        else:
            raise ValueError(f"unknown transport event {k!r}")
        self._flush_cancels()

    def _discontinuity(self, tick: int, out: List[MidiEvent], reason: str) -> None:
        self._wire_flush(tick, out)
        self.sm.cancel(reason)
        self._jobs.clear()
        self._apply_all_pending()
        self.position = tick
        if self.playing:
            self._mcursor = tick
        self._flush_cancels()

    def _apply_all_pending(self) -> None:
        self.controls.apply_all()
        if self._pending_constraints is not None:
            self._set_constraints(self._pending_constraints[1])
            self._pending_constraints = None

    def _param(self, pid: str, value: float, tick: int) -> None:
        if self.triggers.is_action(pid):
            kind = self.triggers.feed(pid, value)
            if kind == REVERT:
                self._revert_press(tick)
            elif kind is not None:
                self._press(kind, tick)
            return
        spec = PARAM_BY_ID.get(pid)
        if spec is None:
            return  # unknown IDs are ignored, never crash the audio thread
        apply_tick: Optional[int] = None
        if self.playing:
            if spec.apply == APPLY_STEP:
                apply_tick = self._next_step_boundary(tick)
            elif spec.apply == APPLY_BAR:
                apply_tick = bar_at_or_after(tick)
        self.controls.set_knob(pid, value, apply_tick)
        r = self.sm.request
        if r is not None and knob_affects(r.kind, pid):
            self._stale(tick)

    def _stale(self, tick: int) -> None:
        verdict = self.sm.mark_stale(tick if self.playing else None, self.playing)
        self.outcomes.append(("stale", verdict))
        if verdict != "none":
            self._jobs.clear()
        if not self.playing:
            self._exec_actions(self.sm.poll(None, False), tick, [])

    def _press(self, kind: RequestKind, tick: int) -> str:
        if self.offline:
            allowed, reason = False, REASON_OFFLINE
        elif not self.meter_ok:
            allowed, reason = False, REASON_UNSUPPORTED_METER
        else:
            allowed, reason = self.settings.allowed(kind, self.active.constraints)
        outcome = self.sm.press(kind, tick if self.playing else None, self.playing,
                                self.phrase_ticks(), self.active_revision,
                                self.config_revision, allowed, reason)
        self.outcomes.append(("press", outcome))
        if outcome == "superseded":
            self._jobs.clear()
        if not self.playing and outcome in ("accepted", "superseded"):
            self._exec_actions(self.sm.poll(None, False), tick, [])
        return outcome

    def _revert_press(self, tick: int) -> str:
        if self.offline or not self.meter_ok:
            # Offline bounce: saved active bank only, no commits of any kind.
            if self.sm.request is None:
                self.sm.error = REASON_OFFLINE if self.offline else REASON_UNSUPPORTED_METER
            outcome = "rejected"
        else:
            outcome = self.sm.request_revert(tick if self.playing else None, self.playing,
                                             self.previous is not None)
        self.outcomes.append(("revert", outcome))
        if outcome == "scheduled":
            self._jobs.clear()
        return outcome

    def _edit_settings(self, changes: Dict[str, Any], tick: int) -> None:
        self.settings.edit(**changes)
        self.config_revision += 1
        r = self.sm.request
        if r is None:
            return
        ok, reason = self.settings.allowed(r.kind, self.active.constraints)
        if not ok:
            self.sm.cancel("settings", reason)
            self._jobs.clear()
        else:
            self._stale(tick)

    def _edit_constraints(self, constraints: Constraints, tick: int) -> None:
        if not isinstance(constraints, Constraints):
            return
        self.config_revision += 1
        if self.playing:
            self._pending_constraints = (bar_at_or_after(tick), constraints)
        else:
            self._set_constraints(constraints)
        if self.sm.request is not None:
            self._stale(tick)

    def _set_constraints(self, constraints: Constraints) -> None:
        # Manual edit of the active state: new immutable snapshot, same generation.
        self.active = replace(self.active, constraints=constraints)
        self.active_revision += 1

    # -------------------------------------------------------------- scheduling
    def _next_step_boundary(self, tick: int) -> int:
        eff = self.controls.effective(self.active)
        div = DIVISION_TICKS[eff.division] if eff.division else self.active.rhythm.division_ticks
        B = self.phrase_ticks()
        pos = (tick - self.origin) % B
        nxt = min(-(-pos // div) * div, B)
        return tick + (nxt - pos)

    def _run(self, a: int, b: int, out: List[_Mus]) -> None:
        t = a
        while self.playing and t < b:
            self._boundary(t, out)
            B = self.phrase_ticks()
            cands = [b, t + (B - (t - self.origin) % B)]
            for c in (self.sm.next_event_tick(t), self.controls.next_apply_tick(t),
                      self._pending_constraints[0] if self._pending_constraints else None):
                if c is not None and c > t:
                    cands.append(c)
            nxt = min(cands)
            self._play_segment(t, nxt, out)
            t = nxt

    def _boundary(self, t: int, out: List[_Mus]) -> None:
        # Manual constraint edits first, so a restart dispatched here captures them.
        if self._pending_constraints is not None and self._pending_constraints[0] <= t:
            self._set_constraints(self._pending_constraints[1])
            self._pending_constraints = None
        self._exec_actions(self.sm.poll(t, True), t, out)
        self.controls.apply_due(t)          # after commit: performer changes win
        self._flush_cancels()

    def _exec_actions(self, actions: List[object], t: int, out: List[_Mus]) -> None:
        for act in actions:
            if isinstance(act, Dispatch):
                self._dispatch(act, t)
            elif isinstance(act, Commit):
                self._commit(act, t, out)
            elif isinstance(act, RevertCommit):
                self._revert(t, out)
        self._flush_cancels()

    def _dispatch(self, act: Dispatch, t: int) -> None:
        r = act.request
        base = self.active
        job = Job(self.instance_id, r.request_id, act.token, r.kind, base,
                  self.settings.job_settings(r.kind), base.constraints,
                  self.controls.hints(base), self.controls.variation,
                  self.active_revision, r.phrase_ticks, r.arm_tick,
                  t if self.playing else None, act.restart)
        self._jobs = {act.token: job}
        if not self.job_outbox.push(job):
            self.sm.cancel("busy", "worker busy")
            self._jobs.clear()

    def _install(self, new: Snapshot, t: int, out: List[_Mus]) -> Snapshot:
        """Normal COMMIT path: scoped offs, swap pointer, new phase origin, new revision."""
        out.extend(self._mo(self.notes.release_all(t)))   # old offs can't hit new notes
        old = self.active
        self.active = new
        self.origin = t                          # all lanes share the new phase origin
        self.active_revision += 1
        self.settings.on_commit(new.settings)    # pending settings stay pending
        self._jobs.clear()
        return old

    def _commit(self, act: Commit, t: int, out: List[_Mus]) -> None:
        old = self._install(act.candidate, t, out)
        dropped, self.previous = self.previous, old
        if dropped is not None:
            self.retired.push(dropped)           # full ring: it simply stays referenced
        self.controls.release_for_commit(act.request.kind)
        self.sm.complete_commit()
        self.commits.append((t, act.candidate.generation_id, act.request.kind.value))

    def _revert(self, t: int, out: List[_Mus]) -> None:
        if self.previous is None:  # pragma: no cover - guarded at press time
            return
        target = revert_target(self.previous, self.active)
        self.previous = self._install(target, t, out)   # one-level swap: press again returns
        self.commits.append((t, target.generation_id, "revert"))

    def _flush_cancels(self) -> None:
        while self.sm.cancellations:
            c = self.sm.cancellations.pop(0)
            self.job_outbox.push(c)              # best effort: tokens make late results harmless

    # ----------------------------------------------------------------- results
    def _drain_results(self) -> None:
        now = self._mcursor if self.playing else None
        for _ in range(self.result_queue.capacity):     # bounded loop
            res = self.result_queue.pop()
            if res is None:
                break
            if self.offline or not isinstance(res, CandidateResult):
                self.outcomes.append(("result", "discarded"))
                continue
            outcome = self.sm.on_result(res, now, self._validate)
            self.outcomes.append(("result", outcome))
        self._flush_cancels()

    def _validate(self, res: CandidateResult) -> Optional[str]:
        job = self._jobs.get(res.token)
        if job is None or job.request_id != res.request_id:
            return "unknown job"
        s = res.snapshot
        if not isinstance(s, Snapshot):
            return "not a snapshot"
        if res.checksum != payload_checksum(s):
            return "checksum"
        if job.active_revision != self.active_revision:
            return "stale base"
        if s.request_id != job.request_id:
            return "request id"
        if not s.generation_id or s.generation_id == self.active.generation_id:
            return "generation id"
        if s.settings.phrase_bars not in PHRASE_BARS_ALLOWED:
            return "phrase length"
        bank = s.pitch.bank
        if len(bank) != s.settings.phrase_bars * CELLS_PER_BAR or any(not 0 <= p <= 127 for p in bank):
            return "bank"
        if s.settings != job.settings:
            return "settings"
        # User hard constraints survive every request (§2.4, T28).
        if s.constraints != self.active.constraints:
            return "constraints"
        if tuple(s.rhythm.force_steps) != tuple(self.active.rhythm.force_steps):
            return "forced steps"
        if job.kind is RequestKind.RHYTHM and s.pitch != job.base.pitch:
            return "rhythm request changed pitch domain"
        if job.kind is RequestKind.MELODY and s.rhythm != job.base.rhythm:
            return "melody request changed rhythm domain"
        return None

    # ----------------------------------------------------------------- musical
    def _phrase_events(self) -> List[NoteEvent]:
        eff = self.controls.effective(self.active)
        key = (id(self.active), eff)
        if key != self._cache_key:
            B = self.phrase_ticks()
            evs = [e for e in self.renderer(self.active, eff) if 0 <= e.tick < B]
            evs.sort(key=lambda e: e.sort_key())
            self._cache, self._cache_key = evs, key
        return self._cache

    def _play_segment(self, a: int, c: int, out: List[_Mus]) -> None:
        if self.meter_ok:
            B = self.phrase_ticks()
            pa = (a - self.origin) % B
            pc = pa + (c - a)
            gen = self.active.generation_id
            for ev in self._phrase_events():
                if ev.tick < pa:
                    continue
                if ev.tick >= pc:
                    break
                t_abs = a + (ev.tick - pa)
                out.extend(self._mo(self.notes.pop_due(t_abs, inclusive=True)))   # offs first
                key = NoteKey(gen, ev.lane, ev.tick, ev.pitch, ev.voice_index)
                out.extend(self._mo(self.notes.note_on(key, ev.channel, ev.pitch, ev.velocity,
                                                       t_abs, t_abs + max(1, ev.duration))))
        out.extend(self._mo(self.notes.pop_due(c, inclusive=False)))


# --- Deterministic worker + driver for tests ----------------------------------

class ScriptedWorker:
    """Deterministic stand-in for the off-thread worker.

    ``make(job)`` returns a candidate Snapshot (or raises / returns None for an
    error). ``delay_ticks`` (int or ``callable(job) -> int``) is measured in song
    ticks from dispatch. If the result ring is full the result stays pending and
    is retried on the next poll."""

    def __init__(self, make: Callable[[Job], Optional[Snapshot]], delay_ticks: Any = 0,
                 corrupt: Optional[Callable[[CandidateResult], CandidateResult]] = None) -> None:
        self.make = make
        self.delay_ticks = delay_ticks
        self.corrupt = corrupt
        self.jobs: List[Job] = []
        self.cancels: List[Cancel] = []
        self._pending: List[Tuple[int, Job]] = []
        self.reclaimed = 0

    def poll(self, engine: Engine, now: int) -> None:
        while engine.retired.pop() is not None:   # off-thread reclamation of retired snapshots
            self.reclaimed += 1
        while True:
            item = engine.job_outbox.pop()
            if item is None:
                break
            if isinstance(item, Cancel):
                self.cancels.append(item)
                self._pending = [(d, j) for d, j in self._pending
                                 if not (j.request_id == item.request_id and j.token == item.token)]
            else:
                self.jobs.append(item)
                delay = self.delay_ticks(item) if callable(self.delay_ticks) else self.delay_ticks
                start = item.dispatch_tick if item.dispatch_tick is not None else now
                self._pending.append((start + delay, item))
        keep = []
        for due, job in self._pending:
            if due > now:
                keep.append((due, job))
                continue
            try:
                snap = self.make(job)
                res = CandidateResult(job.request_id, job.token, snap,
                                      None if snap is not None else "no candidate",
                                      payload_checksum(snap) if snap is not None else None)
            except Exception as exc:  # worker failure -> error result
                res = CandidateResult(job.request_id, job.token, None, str(exc)[:40])
            if self.corrupt is not None:
                res = self.corrupt(res)
            if not engine.result_queue.push(res):
                keep.append((due, job))
        self._pending = keep


def simulate(engine: Engine, start: int, end: int, block: int,
             events: Sequence[TransportEvent] = (),
             worker: Optional[ScriptedWorker] = None) -> List[MidiEvent]:
    """Drive ``engine`` over [start, end) in fixed blocks; the worker is polled
    after each block (its results are seen at the next block start)."""
    out: List[MidiEvent] = []
    evs = sorted(events, key=lambda e: e.tick)
    i = 0
    t = start
    while t < end:
        e_end = min(t + block, end)
        blk = []
        while i < len(evs) and evs[i].tick < e_end:
            blk.append(evs[i])
            i += 1
        out.extend(engine.process(t, e_end, blk))
        if worker is not None:
            worker.poll(engine, e_end)
        t = e_end
    return out
