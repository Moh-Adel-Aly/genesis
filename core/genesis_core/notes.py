"""Held-note registry (spec §4.5, §3, F09).

* Every sounding note has a stable identity ``NoteKey(generation_id, lane, tick,
  pitch, voice_index)`` (``tick`` is phrase-relative, as rendered).
* Wire state is reference counted per ``(channel, pitch)``: a MIDI note-off is
  only emitted when the last identity holding that channel/pitch ends, so an old
  scheduled off can never kill a newer note ("no orphan offs").
* Retrigger of a sounding ``(channel, pitch)`` emits off-before-on.
* Flushes (stop, seek, loop wrap, reveal, disconnect) emit scoped note-offs only
  for notes this registry holds - never global all-notes-off.
* Note-on velocity is clamped to 1..127; a note-on never carries velocity 0.
* Capacity is bounded; a note-on beyond capacity is dropped (no allocation growth).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .types import LANE_INDEX, Lane

NOTE_ON = "note_on"
NOTE_OFF = "note_off"
DEFAULT_CAPACITY = 256
OFF_VELOCITY = 64


@dataclass(frozen=True)
class NoteKey:
    generation_id: str
    lane: Lane
    tick: int
    pitch: int
    voice_index: int = 0

    def order(self) -> Tuple:
        return (self.generation_id, LANE_INDEX[self.lane], self.tick, self.pitch, self.voice_index)


@dataclass(frozen=True)
class MidiEvent:
    kind: str                 # NOTE_ON | NOTE_OFF
    tick: int                 # absolute song tick
    channel: int              # 1..16
    pitch: int                # 0..127
    velocity: int             # 1..127 for on, release velocity for off
    key: Optional[NoteKey] = None   # identity that caused it (None for retrigger/flush offs)
    sample: int = 0           # absolute sample position (tempo map)
    offset: int = 0           # sample offset within the processing block
    lane: Optional[Lane] = None     # output lane (selects the F14 latency offset)


@dataclass
class _Held:
    key: NoteKey
    channel: int
    pitch: int
    off_tick: int


class HeldNoteRegistry:
    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        self.capacity = capacity
        self._held: Dict[NoteKey, _Held] = {}
        self._ref: Dict[Tuple[int, int], int] = {}
        self.dropped = 0

    # -- queries
    def outstanding(self) -> int:
        return len(self._held)

    def sounding(self) -> Tuple[Tuple[int, int], ...]:
        return tuple(sorted(cp for cp, n in self._ref.items() if n > 0))

    def refcount(self, channel: int, pitch: int) -> int:
        return self._ref.get((channel, pitch), 0)

    def is_held(self, key: NoteKey) -> bool:
        return key in self._held

    def next_off_tick(self) -> Optional[int]:
        return min((h.off_tick for h in self._held.values()), default=None)

    # -- mutation
    def note_on(self, key: NoteKey, channel: int, pitch: int, velocity: int,
                tick: int, off_tick: int) -> List[MidiEvent]:
        if not (1 <= channel <= 16 and 0 <= pitch <= 127):
            self.dropped += 1
            return []
        out: List[MidiEvent] = []
        if key in self._held:  # same identity still sounding (e.g. loop): end it first
            out.extend(self.note_off(key, tick))
        if len(self._held) >= self.capacity:
            self.dropped += 1
            return out
        cp = (channel, pitch)
        if self._ref.get(cp, 0) > 0:
            # Retrigger on the wire: off before on. The older identity stays
            # counted, so its own scheduled off later is silent.
            out.append(MidiEvent(NOTE_OFF, tick, channel, pitch, OFF_VELOCITY, None, lane=key.lane))
        vel = 1 if velocity < 1 else 127 if velocity > 127 else int(velocity)
        self._held[key] = _Held(key, channel, pitch, max(off_tick, tick + 1))
        self._ref[cp] = self._ref.get(cp, 0) + 1
        out.append(MidiEvent(NOTE_ON, tick, channel, pitch, vel, key, lane=key.lane))
        return out

    def note_off(self, key: NoteKey, tick: int) -> List[MidiEvent]:
        """End one identity. Unknown keys are ignored (an orphan off is never sent)."""
        h = self._held.pop(key, None)
        if h is None:
            return []
        cp = (h.channel, h.pitch)
        n = self._ref.get(cp, 0) - 1
        if n > 0:
            self._ref[cp] = n
            return []
        self._ref.pop(cp, None)
        return [MidiEvent(NOTE_OFF, tick, h.channel, h.pitch, OFF_VELOCITY, key, lane=key.lane)]

    def pop_due(self, tick: int, inclusive: bool) -> List[MidiEvent]:
        """Emit scheduled offs with off_tick < tick (or <= tick), in deterministic
        order (off_tick, channel, pitch, identity), each at its own off_tick."""
        due = [h for h in self._held.values()
               if (h.off_tick <= tick if inclusive else h.off_tick < tick)]
        due.sort(key=lambda h: (h.off_tick, h.channel, h.pitch, h.key.order()))
        out: List[MidiEvent] = []
        for h in due:
            out.extend(self.note_off(h.key, h.off_tick))
        return out

    def release_all(self, tick: int) -> List[MidiEvent]:
        """Flush: one scoped off per sounding (channel, pitch); clears all state."""
        lanes: Dict[Tuple[int, int], Lane] = {}
        for h in sorted(self._held.values(), key=lambda h: h.key.order()):
            lanes.setdefault((h.channel, h.pitch), h.key.lane)
        out = [MidiEvent(NOTE_OFF, tick, ch, p, OFF_VELOCITY, None, lane=lanes.get((ch, p)))
               for ch, p in self.sounding()]
        self._held.clear()
        self._ref.clear()
        return out

    def clear_without_output(self) -> None:
        """Hardware disconnect after best-effort release: forget tracked state."""
        self._held.clear()
        self._ref.clear()
