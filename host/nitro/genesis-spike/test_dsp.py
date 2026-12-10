"""Offline DSP test of GENESIS Spike (revision 3): run the exact Bitwig 6.1.7 compiler's LLVM IR.

GENESIS-authored. Label: **simulated** (not host). The IR comes from Bitwig's
own Nitro front end (upstream NitroSemanticProbe, 44.1 kHz, block size 1) and
is JIT-executed with llvmlite. The event-port ABI used here
({data, callback, context, count, capacity, stride}; event = {i32 sampleIndex<<8,
payload}; NoteEvent = {type, channel, key, v, ...}; NOTE_ON 0 / NOTE_OFF 1) is
read from that IR, not from documentation; Bitwig's host scheduling, event
capacity and note routing are not exercised.

Run inside the builder working copy (GENESIS_BUILDER_ROOT or ../.. of this file).
"""
from __future__ import annotations

import ctypes as c
import os
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GENESIS_BUILDER_ROOT") or HERE.parents[1]).resolve()
sys.path.insert(0, str(ROOT / "tests"))
from grid_dsp_support import aligned, grid_ir  # noqa: E402  (external builder helpers)

SR = 44100
BPM = 120.0
BEATS_PER_FRAME = BPM / 60.0 / SR
NOTE_ON, NOTE_OFF = 0, 1
LANES = ((0, 60), (1, 64), (2, 48), (3, 72))  # (channel, base key)


class Port(c.Structure):
    _fields_ = [("data", c.c_void_p), ("callback", c.c_void_p), ("context", c.c_void_p),
                ("count", c.c_int32), ("capacity", c.c_int32), ("stride", c.c_int32), ("pad", c.c_int32)]


class NoteEvent(c.Structure):
    _fields_ = [("type", c.c_int32), ("channel", c.c_int32), ("key", c.c_int32), ("v", c.c_float),
                ("f4", c.c_int32), ("f5", c.c_int32), ("f6", c.c_int32), ("extra", c.c_uint8 * 16)]


class NoteSlot(c.Structure):
    _fields_ = [("timestamp", c.c_int32), ("note", NoteEvent)]


class BoolSlot(c.Structure):
    _fields_ = [("timestamp", c.c_int32), ("value", c.c_uint8), ("pad", c.c_uint8 * 3)]


class VoidSlot(c.Structure):
    _fields_ = [("timestamp", c.c_int32)]


class StateSlot(c.Structure):
    """restore/saved payload: [format 1, active, previous, has_previous, serial, 0, 0, 0]."""
    _fields_ = [("timestamp", c.c_int32), ("values", c.c_float * 8)]


class AudioIn(c.Structure):
    _fields_ = [("density", c.c_void_p), ("new_composition", c.c_void_p), ("revert", c.c_void_p),
                ("beat_time", c.c_void_p), ("beats_per_frame", c.c_void_p)]


class AudioOut(c.Structure):
    _fields_ = [("ui_state", c.c_void_p), ("ui_debug", c.c_void_p)]


ENGINE = None


def engine():
    global ENGINE
    if ENGINE is None:
        import llvmlite.binding as llvm
        llvm.initialize_native_target()
        llvm.initialize_native_asmprinter()
        (ir,) = grid_ir(HERE / "genesis_spike.nitro", sample_rate=SR)
        module = llvm.parse_assembly(ir)
        module.verify()
        machine = llvm.Target.from_default_triple().create_target_machine()
        ENGINE = llvm.create_mcjit_compiler(module, machine)
        ENGINE.finalize_object()
    return ENGINE


class Device:
    """One compiled instance driven frame by frame (block size 1)."""

    def __init__(self, density: float = 7 / 16, level: float = 0.0, revert_level: float = 0.0):
        jit = engine()

        def entry(name, result, *args):
            address = jit.get_function_address(f"__NCgenesis_spike_{name}")
            if not address:
                raise AssertionError(f"missing entry {name}")
            return c.CFUNCTYPE(result, *args)(address)

        p = c.c_void_p
        self.state = aligned(c.c_uint8 * entry("sizeof", c.c_uint64)())
        entry("ctor", None, p, p, p)(self.state, None, None)
        self._process = entry("process", c.c_int32, p, p, c.c_uint64, p, p, p, p)
        self.density = aligned(c.c_float * 1)
        self.level = aligned(c.c_float * 1)
        self.revert = aligned(c.c_float * 1)
        self.beat = aligned(c.c_double * 1)
        self.bpf = aligned(c.c_float * 1)
        self.ui = aligned(c.c_float * 4)
        self.ui_debug = aligned(c.c_float * 4)
        self.audio_in = aligned(AudioIn)
        (self.audio_in.density, self.audio_in.new_composition, self.audio_in.revert, self.audio_in.beat_time,
         self.audio_in.beats_per_frame) = (c.addressof(self.density), c.addressof(self.level),
                                           c.addressof(self.revert), c.addressof(self.beat), c.addressof(self.bpf))
        self.audio_out = aligned(AudioOut)
        self.audio_out.ui_state, self.audio_out.ui_debug = c.addressof(self.ui), c.addressof(self.ui_debug)
        self.out_flags = aligned(c.c_uint64)
        # Non-audio inputs in declaration order: transport_playing, restore,
        # new_composition_press, revert_press, note_thru.
        self.playing_slot, self.restore_slot = BoolSlot(), StateSlot()
        self.trigger_slot, self.revert_slot, self.thru_slot = VoidSlot(), VoidSlot(), NoteSlot()
        self.inputs = aligned(Port * 5)
        for port, slot in zip(self.inputs, (self.playing_slot, self.restore_slot, self.trigger_slot,
                                            self.revert_slot, self.thru_slot)):
            port.data, port.stride = c.addressof(slot), c.sizeof(slot)
        # Event outputs: saved (state array), note_out.
        self.saved_buffer = (StateSlot * 4)()
        self.note_buffer = (NoteSlot * 64)()
        self.outputs = aligned(Port * 2)
        for port, buffer, slot in ((self.outputs[0], self.saved_buffer, StateSlot),
                                   (self.outputs[1], self.note_buffer, NoteSlot)):
            port.data, port.capacity, port.stride = c.addressof(buffer), len(buffer), c.sizeof(slot)
        self.saved: list[tuple[float, list[float]]] = []  # (beat, packet) sent to the data array
        self.density[0] = density
        self.level[0] = level
        self.revert[0] = revert_level
        self.bpf[0] = BEATS_PER_FRAME
        self.frame = 0
        self.playing = None
        self.log: list[tuple[float, int, int, int, float]] = []  # (beat, type, channel, key, velocity)

    def run(self, beat: float, playing: bool, *, press: bool = False, revert: bool = False,
            thru: bool = False, restore=None) -> None:
        if playing != self.playing:
            self.playing_slot.value, self.inputs[0].count, self.playing = int(playing), 1, playing
        if restore is not None:  # data array value (recall, undo, or feedback of `saved`)
            self.restore_slot.values[:] = [float(x) for x in restore]
            self.inputs[1].count = 1
        if press:
            self.inputs[2].count = 1
        if revert:
            self.inputs[3].count = 1
        if thru:
            self.thru_slot.note.type, self.thru_slot.note.key, self.thru_slot.note.v = NOTE_ON, 30, 0.5
            self.inputs[4].count = 1
        self.beat[0] = beat
        self.outputs[0].count = 0
        self.outputs[1].count = 0
        self._process(self.state, c.addressof(self.audio_in), 0, c.addressof(self.audio_out),
                      c.addressof(self.out_flags), c.addressof(self.inputs), c.addressof(self.outputs))
        for port in self.inputs:
            port.count = 0
        for slot in self.saved_buffer[:self.outputs[0].count]:
            self.saved.append((beat, list(slot.values)))
        for slot in self.note_buffer[:self.outputs[1].count]:
            n = slot.note
            self.log.append((beat, n.type, n.channel, n.key, n.v))
        self.frame += 1

    def play(self, start_beat: float, beats: float, *, presses=(), reverts=(), thru_at=(), levels=(),
             revert_levels=(), restore=None) -> float:
        """Play from start_beat for `beats` beats.

        presses/reverts/thru_at are beat positions of NEW / REV button trigger
        events and incoming notes; levels / revert_levels are (beat, value)
        changes of action.new_composition / action.revert (held until the next
        change); restore is a state packet delivered on the first frame.
        """
        frames = int(round(beats / BEATS_PER_FRAME))
        queues = [sorted(presses), sorted(reverts), sorted(thru_at)]
        changes = [(b, self.level, x) for b, x in levels] + [(b, self.revert, x) for b, x in revert_levels]
        changes.sort(key=lambda item: item[0])
        beat = start_beat
        for index in range(frames):
            beat = start_beat + index * BEATS_PER_FRAME
            while changes and beat >= changes[0][0]:
                _, target, value = changes.pop(0)
                target[0] = value
            fire = []
            for queue in queues:
                fire.append(bool(queue) and beat >= queue[0])
                if fire[-1]:
                    queue.pop(0)
            self.run(beat, True, press=fire[0], revert=fire[1], thru=fire[2],
                     restore=restore if index == 0 else None)
        return beat + BEATS_PER_FRAME

    def requests(self) -> int:
        """New Composition requests the DSP has counted (panel debug lane 0)."""
        return round(self.ui_debug[0])

    def revert_requests(self) -> int:
        """Revert requests the DSP has counted (panel debug lane 2)."""
        return round(self.ui_debug[2])

    def snapshot_state(self) -> tuple[int, int, bool]:
        """(active, previous, has_previous) from the panel lanes."""
        flags = round(self.ui[3])
        return round(self.ui[2]), flags // 128, bool(flags & 64)

    def stop(self, beat: float, frames: int = 64) -> None:
        for _ in range(frames):
            self.run(beat, False)


def euclid_steps(pulses: int) -> list[int]:
    return [i for i in range(16) if (i * pulses) % 16 < pulses]


def onsets(log, kind=NOTE_ON):
    return [entry for entry in log if entry[1] == kind]


class GenesisSpikeDSP(unittest.TestCase):
    def assert_balanced(self, log):
        held: dict[tuple[int, int], int] = {}
        for _, kind, channel, key, _ in log:
            if kind == NOTE_ON:
                self.assertNotIn((channel, key), held, "note-on while the same key/channel is held")
                held[(channel, key)] = 1
            elif kind == NOTE_OFF:
                self.assertIn((channel, key), held, "note-off without a matching note-on")
                del held[(channel, key)]
        self.assertEqual({}, held, "notes left hanging")

    def test_default_density_bar_pattern_lanes_and_gate(self):
        device = Device()
        device.play(0.0, 4.0)  # exactly one bar
        device.stop(4.0)
        ons = onsets(device.log)
        steps = euclid_steps(7)
        self.assertEqual(steps, sorted({round(b * 4) for b, *_ in ons}))
        self.assertEqual(7 * 4, len(ons))
        for index in range(0, len(ons), 4):
            group = ons[index:index + 4]
            self.assertEqual(LANES, tuple((ch, key) for _, _, ch, key, _ in group))
            self.assertTrue(all(abs(v - 100 / 127) < 1e-6 for *_, v in group))
        offs = onsets(device.log, NOTE_OFF)
        self.assertEqual(len(ons), len(offs))
        for (b_on, *_), (b_off, *_) in zip(ons[::4], offs[::4]):
            self.assertAlmostEqual(0.225, b_off - b_on, delta=2 * BEATS_PER_FRAME)
        self.assert_balanced(device.log)

    def test_density_extremes(self):
        full = Device(1.0)
        full.play(0.0, 4.0)
        full.stop(4.0)
        self.assertEqual(16 * 4, len(onsets(full.log)))
        self.assert_balanced(full.log)
        silent = Device(0.0)
        silent.play(0.0, 4.0)
        self.assertEqual([], silent.log)

    def test_new_steps_0_2_4_at_next_bar(self):
        device = Device()
        # Press mid bar 0 (beat 1.3) and mid bar 1 (beat 5.1). Play three bars.
        device.play(0.0, 12.0, presses=(1.3, 5.1))
        device.stop(12.0)
        for beat, _, channel, key, _ in onsets(device.log):
            bar = int(beat // 4.0 + 1e-9)
            expected = {0: 0, 1: 2, 2: 4}[bar]
            self.assertEqual(dict(LANES)[channel] + expected, key, f"bar {bar} beat {beat:.4f}")
        self.assert_balanced(device.log)

    def test_repeated_presses_in_one_bar_arm_once(self):
        device = Device()
        device.play(0.0, 8.0, presses=(0.5, 1.0, 2.0))
        device.stop(8.0)
        bar_one = [key for beat, _, ch, key, _ in onsets(device.log) if beat >= 4.0 and ch == 0]
        self.assertTrue(bar_one and all(key == 62 for key in bar_one))

    def bar_offsets(self, device):
        """Transpose per bar, from the melody lane's note-ons."""
        result = {}
        for beat, _, channel, key, _ in onsets(device.log):
            if channel == 0:
                result.setdefault(int(beat // 4.0 + 1e-9), set()).add(key - 60)
        return {bar: keys.pop() if len(keys) == 1 else keys for bar, keys in result.items()}

    def test_level_rising_edge_applies_at_next_bar(self):
        device = Device()
        device.play(0.0, 12.0, levels=((1.3, 1.0), (1.6, 0.0), (5.1, 0.7), (5.4, 0.2)))
        device.stop(12.0)
        self.assertEqual({0: 0, 1: 2, 2: 4}, self.bar_offsets(device))
        self.assertEqual(2, device.requests())
        self.assert_balanced(device.log)

    def test_level_held_high_is_one_event(self):
        device = Device()
        # Rises in bar 0 and stays at 1.0 for three more bars (incl. repeated identical values).
        device.play(0.0, 16.0, levels=((1.3, 1.0), (2.0, 1.0), (6.0, 0.9), (9.0, 1.0)))
        device.stop(16.0)
        self.assertEqual({0: 0, 1: 2, 2: 2, 3: 2}, self.bar_offsets(device))
        self.assertEqual(1, device.requests())

    def test_level_rearms_only_below_half(self):
        device = Device()
        # 1.0 -> 0.5 (still high, no re-arm) -> 1.0: one event; then 0.49 re-arms, 0.5 fires again.
        device.play(0.0, 12.0, levels=((0.5, 1.0), (1.0, 0.5), (1.5, 1.0), (4.5, 0.49), (5.0, 0.5)))
        device.stop(12.0)
        self.assertEqual({0: 0, 1: 2, 2: 4}, self.bar_offsets(device))
        self.assertEqual(2, device.requests())

    def test_level_chatter_around_half(self):
        device = Device()
        # Chatter in bar 0: 0.49/0.51 alternating every 8 frames for 0.5 beat.
        frame = BEATS_PER_FRAME * 8
        chatter = [(1.0 + i * frame, 0.51 if i % 2 == 0 else 0.49) for i in range(int(0.5 / frame))]
        chatter.append((1.0 + int(0.5 / frame) * frame, 0.0))
        device.play(0.0, 8.0, levels=chatter)
        device.stop(8.0)
        rises = sum(1 for _, value in chatter if value >= 0.5)
        # Every crossing from below is a genuine edge (spec: no hysteresis band),
        # but all requests inside one bar arm a single toggle.
        self.assertEqual(rises, device.requests())
        self.assertEqual({0: 0, 1: 2}, self.bar_offsets(device))
        # Values that never reach 0.5 never fire.
        quiet = Device()
        quiet.play(0.0, 8.0, levels=[(1.0 + i * frame, 0.499 if i % 2 == 0 else 0.0) for i in range(40)])
        self.assertEqual(0, quiet.requests())
        self.assertEqual({0: 0, 1: 0}, self.bar_offsets(quiet))

    def test_level_high_at_load_does_not_fire(self):
        device = Device(level=1.0)
        device.play(0.0, 8.0, levels=((4.5, 0.0), (5.0, 1.0)))
        device.stop(8.0)
        self.assertEqual({0: 0, 1: 0}, self.bar_offsets(device))
        self.assertEqual(1, device.requests())  # the later genuine edge (bar 1) arms bar 2
        tail = Device(level=1.0)
        tail.play(0.0, 12.0, levels=((4.5, 0.0), (5.0, 1.0)))
        self.assertEqual({0: 0, 1: 0, 2: 2}, self.bar_offsets(tail))

    def test_button_and_level_in_one_bar_arm_once(self):
        device = Device()
        device.play(0.0, 8.0, presses=(0.5,), levels=((1.0, 1.0),))
        device.stop(8.0)
        self.assertEqual({0: 0, 1: 2}, self.bar_offsets(device))
        self.assertEqual(2, device.requests())

    def test_stop_mid_note_releases_everything(self):
        device = Device()
        end = device.play(0.0, 0.1)  # inside the first gate
        self.assertEqual(4, len(onsets(device.log)))
        self.assertEqual([], onsets(device.log, NOTE_OFF))
        device.stop(end, frames=1)
        offs = onsets(device.log, NOTE_OFF)
        self.assertEqual(LANES, tuple((ch, key) for _, _, ch, key, _ in offs))
        self.assert_balanced(device.log)

    def test_transport_jump_releases_and_reanchors(self):
        device = Device()
        device.play(0.0, 0.1)
        device.play(8.75, 1.0)  # loop/seek jump to a different position
        device.stop(9.75)
        self.assert_balanced(device.log)
        on_steps = sorted({round(b * 4) % 16 for b, *_ in onsets(device.log)})
        self.assertTrue(set(on_steps) <= set(euclid_steps(7)))

    # ---- Revert (revision 3) ----

    def test_new_wraps_mod_12(self):
        device = Device()
        device.play(0.0, 32.0, presses=[0.5 + 4.0 * bar for bar in range(7)])
        device.stop(32.0)
        self.assertEqual({0: 0, 1: 2, 2: 4, 3: 6, 4: 8, 5: 10, 6: 0, 7: 2}, self.bar_offsets(device))
        self.assert_balanced(device.log)

    def test_revert_swaps_and_revert_twice_returns(self):
        device = Device()
        # New (bar 0), New (bar 1): 0 -> 2 -> 4. Revert (bar 2) -> 2, Revert (bar 3) -> 4, Revert (bar 4) -> 2.
        device.play(0.0, 24.0, presses=(0.5, 4.5), reverts=(8.5, 12.5, 16.5))
        device.stop(24.0)
        self.assertEqual({0: 0, 1: 2, 2: 4, 3: 2, 4: 4, 5: 2}, self.bar_offsets(device))
        self.assertEqual((2, 4, True), device.snapshot_state())
        self.assertEqual(3, device.revert_requests())
        self.assert_balanced(device.log)

    def test_revert_level_and_button_same_rules(self):
        device = Device()
        # Level rise in bar 1 (held high for two bars = one request), re-arm, rise again in bar 4.
        device.play(0.0, 24.0, presses=(0.5,), revert_levels=((5.0, 1.0), (6.0, 0.6), (13.0, 0.2), (17.0, 0.8)))
        device.stop(24.0)
        self.assertEqual({0: 0, 1: 2, 2: 0, 3: 0, 4: 0, 5: 2}, self.bar_offsets(device))
        self.assertEqual(2, device.revert_requests())

    def test_revert_level_high_at_load_does_not_fire(self):
        device = Device(revert_level=1.0)
        device.play(0.0, 12.0, presses=(0.5,))
        self.assertEqual({0: 0, 1: 2, 2: 2}, self.bar_offsets(device))
        self.assertEqual(0, device.revert_requests())

    def test_revert_cancels_pending_new(self):
        device = Device()
        # Bar 0: New -> bar 1 plays +2 (previous 0). Bar 1: New then Revert: the New is discarded.
        device.play(0.0, 16.0, presses=(0.5, 4.5), reverts=(5.0,))
        device.stop(16.0)
        self.assertEqual({0: 0, 1: 2, 2: 0, 3: 0}, self.bar_offsets(device))
        self.assertEqual((0, 2, True), device.snapshot_state())
        # The cancelled New is never committed later: exactly two commits were saved.
        self.assertEqual([[1, 2, 0, 1, 1, 0, 0, 0], [1, 0, 2, 1, 2, 0, 0, 0]], [p for _, p in device.saved])

    def test_new_after_revert_in_same_bar_replaces_it(self):
        device = Device()
        # Last request wins: Revert then New in bar 1 -> New commits (2 -> 4), the Revert is dropped.
        device.play(0.0, 12.0, presses=(0.5, 5.0), reverts=(4.5,))
        device.stop(12.0)
        self.assertEqual({0: 0, 1: 2, 2: 4}, self.bar_offsets(device))
        self.assertEqual((4, 2, True), device.snapshot_state())

    def test_new_and_revert_in_same_frame_revert_wins(self):
        device = Device()
        device.play(0.0, 12.0, presses=(0.5, 5.0), reverts=(5.0,))
        self.assertEqual({0: 0, 1: 2, 2: 0}, self.bar_offsets(device))

    def test_revert_without_previous_is_ignored(self):
        device = Device()
        # Fresh device: Revert alone does nothing, and it does not cancel a pending New.
        device.play(0.0, 12.0, reverts=(0.5,), presses=(4.5,))
        self.assertEqual({0: 0, 1: 0, 2: 2}, self.bar_offsets(device))
        second = Device()
        second.play(0.0, 8.0, presses=(0.5,), reverts=(1.0,))
        self.assertEqual({0: 0, 1: 2}, self.bar_offsets(second))
        self.assertEqual(1, second.revert_requests())
        self.assertEqual([[1, 2, 0, 1, 1, 0, 0, 0]], [p for _, p in second.saved])

    def test_commit_lands_exactly_on_bar_boundary(self):
        device = Device(1.0)  # a pulse on every step
        last_frame = 4.0 - BEATS_PER_FRAME
        device.play(0.0, 8.0, presses=(0.5,), reverts=(last_frame,))
        device.stop(8.0)
        melody = [(beat, key) for beat, _, ch, key, _ in onsets(device.log) if ch == 0]
        # Request in the bar's last frame still commits on the next bar's first frame.
        # Bar 0 all +0; New in bar 0 then Revert in the last frame of bar 0 -> Revert has no
        # previous yet, so it is ignored and New commits at beat 4.0 exactly.
        self.assertTrue(all(key == 60 for beat, key in melody if beat < 4.0))
        first = min(beat for beat, key in melody if beat >= 4.0)
        self.assertAlmostEqual(4.0, first, delta=BEATS_PER_FRAME / 2)
        self.assertTrue(all(key == 62 for beat, key in melody if beat >= 4.0))
        self.assertAlmostEqual(4.0, device.saved[0][0], delta=BEATS_PER_FRAME / 2)
        # Revert in the last frame of bar 1 swaps exactly at beat 8.0.
        swap = Device(1.0)
        swap.play(0.0, 12.0, presses=(0.5,), reverts=(8.0 - BEATS_PER_FRAME,))
        swap.stop(12.0)
        melody = [(beat, key) for beat, _, ch, key, _ in onsets(swap.log) if ch == 0]
        self.assertTrue(all(key == 62 for beat, key in melody if 4.0 <= beat < 8.0))
        self.assertTrue(all(key == 60 for beat, key in melody if beat >= 8.0))
        self.assertAlmostEqual(8.0, min(b for b, _ in melody if b >= 8.0), delta=BEATS_PER_FRAME / 2)
        self.assert_balanced(swap.log)

    def test_stop_after_revert_releases_transposed_notes(self):
        device = Device()
        device.play(0.0, 8.0, presses=(0.5,), reverts=(4.5,))
        end = device.play(8.0, 0.1)  # inside the first gate of bar 2 (+0 after the swap)
        device.stop(end, frames=1)
        tail = [entry for entry in device.log if entry[0] >= 8.0]
        self.assertEqual([(ch, key) for ch, key in LANES], [(ch, key) for _, k, ch, key, _ in tail if k == NOTE_OFF])
        self.assert_balanced(device.log)
        transposed = Device()
        end = transposed.play(0.0, 4.1, presses=(0.5,))  # inside the first +2 gate
        transposed.stop(end, frames=1)
        offs = [(ch, key) for b, k, ch, key, _ in transposed.log if k == NOTE_OFF and b >= 4.0]
        self.assertEqual([(ch, key + 2) for ch, key in LANES], offs)
        self.assert_balanced(transposed.log)

    # ---- Persistence (data_array_component) ----

    def test_startup_sends_no_state(self):
        device = Device()
        device.play(0.0, 8.0)
        self.assertEqual([], device.saved, "recall must not be overwritten by startup defaults")

    def test_recall_restores_active_and_previous(self):
        recorded = Device()
        recorded.play(0.0, 12.0, presses=(0.5, 4.5))  # 0 -> 2 -> 4
        packet = recorded.saved[-1][1]
        self.assertEqual([1, 4, 2, 1, 2, 0, 0, 0], packet)
        reopened = Device()
        reopened.play(0.0, 8.0, restore=packet, reverts=(0.5,))
        reopened.stop(8.0)
        self.assertEqual({0: 4, 1: 2}, self.bar_offsets(reopened))  # Revert works after reopen
        self.assertEqual([1, 2, 4, 1, 3, 0, 0, 0], reopened.saved[-1][1])
        self.assert_balanced(reopened.log)

    def test_cold_start_timestamp_recall(self):
        # Upstream cold recall delivers the stored array with timestamp INT32_MIN.
        device = Device()
        device.restore_slot.timestamp = -(2**31)
        device.play(0.0, 8.0, restore=[1, 6, 4, 1, 9, 0, 0, 0])
        self.assertEqual({0: 6, 1: 6}, self.bar_offsets(device))
        self.assertEqual((6, 4, True), device.snapshot_state())
        self.assertEqual([], device.saved)

    def test_recall_ignores_invalid_packets(self):
        for packet in ([0, 4, 2, 1, 1, 0, 0, 0], [1, 12, 2, 1, 1, 0, 0, 0], [1, 4, 2.5, 1, 1, 0, 0, 0],
                       [1, 4, 2, 3, 1, 0, 0, 0], [1, float("nan"), 2, 1, 1, 0, 0, 0]):
            device = Device()
            device.play(0.0, 8.0, restore=packet, reverts=(0.5,))
            self.assertEqual({0: 0, 1: 0}, self.bar_offsets(device), packet)

    def test_feedback_of_own_packet_is_harmless(self):
        device = Device()
        device.play(0.0, 8.0, presses=(0.5,))
        packet = device.saved[-1][1]
        device.play(8.0, 4.0, restore=packet)  # the data array echoes what was sent
        self.assertEqual({0: 0, 1: 2, 2: 2}, self.bar_offsets(device))

    def test_incoming_notes_are_not_forwarded(self):
        device = Device(0.0)
        device.play(0.0, 1.0, thru_at=(0.3,))
        self.assertEqual([], device.log)


if __name__ == "__main__":
    unittest.main(verbosity=2)
