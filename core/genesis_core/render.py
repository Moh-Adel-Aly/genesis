"""Canonical reference renderer (spec §4.5, §4.2-§4.4, §6.2).

``render(snapshot, controls, start, end)`` renders one phrase (``B =
phrase_bars * 3840`` ticks) and returns the events whose onset lies in the
half-open phrase-relative range ``[start, end)``. The whole phrase is always
evaluated first so voice-leading state does not depend on the requested
range, and every loop of the phrase is identical.

Effective rhythm = snapshot rhythm overlaid by :class:`EffectiveControls`
(``None`` = keep snapshot value):

* ``steps`` clamps to 4..32; ``rotation`` (an index) clamps to ``steps-1``;
  the snapshot rotation is also clamped when only ``steps`` changes.
* ``density`` -> ``pulses = floor(density * steps + 0.5)``; without a density
  overlay the snapshot pulses are clamped to ``steps``.
* ``division`` label -> ticks; lane activity knobs override
  bass/pad/counter rule activity (melody keeps its rule activity).
* Effective pulses == 0 is the global density-0 master stop: it wins over
  force-on steps and suppresses all lanes (clock and pitch data continue).

Durations (spec §4.3): ``rule.duration_ticks <= 0`` selects the lane default
(melody ``round(0.7 * division)``, bass 312, pad 864, counter 144). Clamped
to 10..3840, then clipped to the next onset of the same lane, the phrase end
and the start of the next forbidden bar (user rest mask AND suggested bar
mask). All onsets are on the 40-tick lattice, so clipped durations stay >= 10.

Pad turnaround (automatic): beat 4 of every second bar always has a pad onset
(``gates.pad_turnaround_ticks``) that plays a neighbouring diatonic chord
(``VoiceLeader.turnaround``) before the next 2-bar block.

Velocity: ``accent_velocity`` on quarter-note ticks, and on master-coincident
ticks for secondary lanes; ``velocity`` otherwise; clamped 1..127.
A lane without a gate rule in the snapshot produces no events.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Dict, List, Optional, Tuple

from .bank import sample_bank
from .euclid import master_onset_ticks, master_steps, pulses_from_density
from .gates import GateContext, Q4, bar_allowed, lane_triggers, pad_turnaround_ticks
from .pitch import VoiceLeader
from .types import (BANK_RESOLUTION_TICKS, BAR_TICKS, CELLS_PER_BAR, DEFAULT_CHANNELS,
                    DIVISION_TICKS, LANE_PROCESS_ORDER, MAX_DURATION, MAX_EVENTS_PER_PHRASE,
                    MIN_DURATION, PHRASE_BARS_ALLOWED, EffectiveControls, Lane, NoteEvent,
                    RhythmDomain, Snapshot, phrase_ticks)

DEFAULT_DURATIONS = {Lane.BASS: 312, Lane.PAD: 864, Lane.COUNTER: 144}  # 0.65*480, 0.9*960, 0.6*240

_KNOB_ACTIVITY = {Lane.BASS: "bass_activity", Lane.PAD: "pad_activity", Lane.COUNTER: "counter_activity"}


def _clamp01(x: float) -> float:
    if x != x or x <= 0.0:
        return 0.0
    return 1.0 if x >= 1.0 else float(x)


def effective_rhythm(snapshot: Snapshot, controls: Optional[EffectiveControls] = None) -> RhythmDomain:
    """Snapshot rhythm with the knob overlay applied (spec §2.1, §6.2)."""
    r = snapshot.rhythm
    if controls is None:
        return r
    steps = r.steps if controls.steps is None else max(4, min(32, int(controls.steps)))
    rotation = r.rotation if controls.rotation is None else int(controls.rotation)
    rotation = max(0, min(steps - 1, rotation))
    if controls.density is not None:
        pulses = pulses_from_density(controls.density, steps)
    else:
        pulses = max(0, min(steps, r.pulses))
    division = r.division_ticks if controls.division is None else DIVISION_TICKS[controls.division]
    gates = dict(r.lane_gates)
    for lane, attr in _KNOB_ACTIVITY.items():
        v = getattr(controls, attr)
        if v is not None and lane in gates:
            gates[lane] = replace(gates[lane], activity=_clamp01(v))
    return replace(r, steps=steps, pulses=pulses, rotation=rotation, division_ticks=division,
                   lane_gates=gates)


def _validate(snapshot: Snapshot, rhythm: RhythmDomain) -> None:
    bars = snapshot.settings.phrase_bars
    if bars not in PHRASE_BARS_ALLOWED:
        raise ValueError(f"phrase_bars {bars} not allowed")
    if len(snapshot.pitch.bank) != bars * CELLS_PER_BAR:
        raise ValueError("bank length must equal phrase_bars * 384")
    if snapshot.pitch.bank_resolution_ticks != BANK_RESOLUTION_TICKS:
        raise ValueError("bank resolution must be 10 ticks")
    if not 4 <= rhythm.steps <= 32 or not 0 <= rhythm.pulses <= rhythm.steps:
        raise ValueError("steps/pulses out of range")
    if rhythm.division_ticks not in DIVISION_TICKS.values():
        raise ValueError("unsupported division")
    if any(not 1 <= ch <= 16 for ch in snapshot.constraints.channels.values()):
        raise ValueError("MIDI channel out of 1..16")


def master_pattern(snapshot: Snapshot, controls: Optional[EffectiveControls] = None) -> Tuple[bool, ...]:
    """Effective master step pattern (Euclid + force steps; density 0 stops all)."""
    r = effective_rhythm(snapshot, controls)
    rot = max(0, min(r.steps - 1, r.rotation))
    return master_steps(r.steps, r.pulses, rot, r.force_steps, stopped=(r.pulses == 0))


def master_ticks(snapshot: Snapshot, controls: Optional[EffectiveControls] = None) -> Tuple[int, ...]:
    r = effective_rhythm(snapshot, controls)
    return master_onset_ticks(master_pattern(snapshot, controls), r.division_ticks,
                              phrase_ticks(snapshot.settings.phrase_bars))


def turnaround_ticks(snapshot: Snapshot, controls: Optional[EffectiveControls] = None) -> Tuple[int, ...]:
    """Pad turnaround onsets of one phrase (gates.pad_turnaround_ticks)."""
    r = effective_rhythm(snapshot, controls)
    B = phrase_ticks(snapshot.settings.phrase_bars)
    rule = r.lane_gates.get(Lane.PAD)
    if rule is None:
        return ()
    ctx = GateContext(master_ticks(snapshot, controls), r.division_ticks, r.steps, B)
    return pad_turnaround_ticks(rule, ctx, rule.activity, snapshot.constraints.rest_masks.get(Lane.PAD, ()),
                                snapshot.constraints.step_mask)


def lane_onsets(snapshot: Snapshot, controls: Optional[EffectiveControls] = None) -> Dict[Lane, Tuple[int, ...]]:
    """Final onset ticks per lane for one phrase (spec §4.3), pad turnarounds included."""
    r = effective_rhythm(snapshot, controls)
    _validate(snapshot, r)
    B = phrase_ticks(snapshot.settings.phrase_bars)
    ctx = GateContext(master_ticks(snapshot, controls), r.division_ticks, r.steps, B)
    out: Dict[Lane, Tuple[int, ...]] = {}
    for lane in LANE_PROCESS_ORDER:
        rule = r.lane_gates.get(lane)
        if rule is None:
            out[lane] = ()
            continue
        out[lane] = lane_triggers(lane, rule, ctx, rule.activity, r.rhythm_seed,
                                  snapshot.constraints.rest_masks.get(lane, ()),
                                  snapshot.constraints.step_mask)
    turn = turnaround_ticks(snapshot, controls)
    if turn:
        out[Lane.PAD] = tuple(sorted(set(out[Lane.PAD]) | set(turn)))
    return out


def default_duration(lane: Lane, division_ticks: int) -> int:
    if lane is Lane.MELODY:
        return (7 * division_ticks + 5) // 10  # round-half-up of 0.7 * division
    return DEFAULT_DURATIONS[lane]


def _rest_boundary(t: int, B: int, *masks) -> int:
    """Start of the first forbidden bar after ``t``'s bar, else phrase end."""
    for b in range(t // BAR_TICKS + 1, B // BAR_TICKS):
        if not bar_allowed(b * BAR_TICKS, *masks):
            return b * BAR_TICKS
    return B


def render(snapshot: Snapshot, controls: Optional[EffectiveControls] = None, start: int = 0,
           end: Optional[int] = None) -> List[NoteEvent]:
    """Canonical event list sorted by ``NoteEvent.sort_key`` (spec §4.5)."""
    r = effective_rhythm(snapshot, controls)
    onsets = lane_onsets(snapshot, controls)
    B = phrase_ticks(snapshot.settings.phrase_bars)
    end = B if end is None else end
    start, end = max(0, start), min(B, end)
    cons = snapshot.constraints
    master = frozenset(master_ticks(snapshot, controls))
    turn = frozenset(turnaround_ticks(snapshot, controls))

    pending = []  # (tick, lane order, lane, duration, velocity)
    for lane in LANE_PROCESS_ORDER:
        ticks = onsets[lane]
        if not ticks:
            continue
        rule = r.lane_gates[lane]
        base = rule.duration_ticks if rule.duration_ticks > 0 else default_duration(lane, r.division_ticks)
        base = max(MIN_DURATION, min(MAX_DURATION, base))
        masks = (cons.rest_masks.get(lane, ()), rule.suggested_bar_mask)
        for j, t in enumerate(ticks):
            nxt = ticks[j + 1] if j + 1 < len(ticks) else B
            dur = min(base, nxt - t, B - t, _rest_boundary(t, B, *masks) - t)
            dur = max(MIN_DURATION, dur)
            accent = Q4(t) or (lane is not Lane.MELODY and t in master)
            vel = rule.accent_velocity if accent else rule.velocity
            pending.append((t, LANE_PROCESS_ORDER.index(lane), lane, dur, max(1, min(127, int(vel)))))
    pending.sort(key=lambda x: (x[0], x[1]))

    leader = VoiceLeader(snapshot.settings, cons.pitch_mask, dict(snapshot.pitch.lane_rules),
                         dict(cons.ranges), cons.pad_voice_limit, snapshot.pitch.pitch_seed,
                         cons.chromatic_tension)
    bank = snapshot.pitch.bank
    events: List[NoteEvent] = []
    for t, _, lane, dur, vel in pending:
        sampled = sample_bank(bank, t + leader.offset(lane))
        pitches = leader.assign(t, lane, sampled, dur, turnaround=lane is Lane.PAD and t in turn)
        channel = cons.channels.get(lane, DEFAULT_CHANNELS[lane])
        for v, p in enumerate(pitches):
            events.append(NoteEvent(tick=t, duration=dur, pitch=p, velocity=vel, lane=lane,
                                    channel=channel, voice_index=v))
    events.sort(key=NoteEvent.sort_key)
    events = events[:MAX_EVENTS_PER_PHRASE]
    return [e for e in events if start <= e.tick < end]
