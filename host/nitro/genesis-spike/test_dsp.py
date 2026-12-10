"""Offline DSP test of GENESIS Spike: run the exact Bitwig 6.1.7 compiler's LLVM IR.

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


class AudioIn(c.Structure):
    _fields_ = [("density", c.c_void_p), ("new_composition", c.c_void_p), ("beat_time", c.c_void_p),
                ("beats_per_frame", c.c_void_p)]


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

    def __init__(self, density: float = 7 / 16, level: float = 0.0):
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
        self.beat = aligned(c.c_double * 1)
        self.bpf = aligned(c.c_float * 1)
        self.ui = aligned(c.c_float * 4)
        self.ui_debug = aligned(c.c_float * 4)
        self.audio_in = aligned(AudioIn)
        (self.audio_in.density, self.audio_in.new_composition, self.audio_in.beat_time,
         self.audio_in.beats_per_frame) = (c.addressof(self.density), c.addressof(self.level),
                                           c.addressof(self.beat), c.addressof(self.bpf))
        self.audio_out = aligned(AudioOut)
        self.audio_out.ui_state, self.audio_out.ui_debug = c.addressof(self.ui), c.addressof(self.ui_debug)
        self.out_flags = aligned(c.c_uint64)
        self.playing_slot, self.trigger_slot, self.thru_slot = BoolSlot(), VoidSlot(), NoteSlot()
        self.inputs = aligned(Port * 3)
        for port, slot in zip(self.inputs, (self.playing_slot, self.trigger_slot, self.thru_slot)):
            port.data, port.stride = c.addressof(slot), c.sizeof(slot)
        self.note_buffer = (NoteSlot * 64)()
        self.outputs = aligned(Port * 1)
        self.outputs[0].data, self.outputs[0].capacity = c.addressof(self.note_buffer), 64
        self.outputs[0].stride = c.sizeof(NoteSlot)
        self.density[0] = density
        self.level[0] = level
        self.bpf[0] = BEATS_PER_FRAME
        self.frame = 0
        self.playing = None
        self.log: list[tuple[float, int, int, int, float]] = []  # (beat, type, channel, key, velocity)

    def run(self, beat: float, playing: bool, *, press: bool = False, thru: bool = False) -> None:
        if playing != self.playing:
            self.playing_slot.value, self.inputs[0].count, self.playing = int(playing), 1, playing
        if press:
            self.inputs[1].count = 1
        if thru:
            self.thru_slot.note.type, self.thru_slot.note.key, self.thru_slot.note.v = NOTE_ON, 30, 0.5
            self.inputs[2].count = 1
        self.beat[0] = beat
        self.outputs[0].count = 0
        self._process(self.state, c.addressof(self.audio_in), 0, c.addressof(self.audio_out),
                      c.addressof(self.out_flags), c.addressof(self.inputs), c.addressof(self.outputs))
        for port in self.inputs:
            port.count = 0
        for slot in self.note_buffer[:self.outputs[0].count]:
            n = slot.note
            self.log.append((beat, n.type, n.channel, n.key, n.v))
        self.frame += 1

    def play(self, start_beat: float, beats: float, *, presses=(), thru_at=(), levels=()) -> float:
        """Play from start_beat for `beats` beats.

        presses/thru_at are beat positions of NEW button trigger events and
        incoming notes; levels is a list of (beat, value) changes of the
        action.new_composition parameter (held until the next change).
        """
        frames = int(round(beats / BEATS_PER_FRAME))
        pending = sorted(presses)
        thru = sorted(thru_at)
        changes = sorted(levels)
        beat = start_beat
        for index in range(frames):
            beat = start_beat + index * BEATS_PER_FRAME
            while changes and beat >= changes[0][0]:
                self.level[0] = changes.pop(0)[1]
            press = bool(pending) and beat >= pending[0]
            if press:
                pending.pop(0)
            feed = bool(thru) and beat >= thru[0]
            if feed:
                thru.pop(0)
            self.run(beat, True, press=press, thru=feed)
        return beat + BEATS_PER_FRAME

    def requests(self) -> int:
        """New Composition requests the DSP has counted (panel debug lane 0)."""
        return round(self.ui_debug[0])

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

    def test_trigger_applies_at_next_bar_and_toggles_back(self):
        device = Device()
        # Press mid bar 0 (beat 1.3) and mid bar 1 (beat 5.1). Play three bars.
        device.play(0.0, 12.0, presses=(1.3, 5.1))
        device.stop(12.0)
        for beat, _, channel, key, _ in onsets(device.log):
            bar = int(beat // 4.0 + 1e-9)
            expected = {0: 0, 1: 2, 2: 0}[bar]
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
        self.assertEqual({0: 0, 1: 2, 2: 0}, self.bar_offsets(device))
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
        self.assertEqual({0: 0, 1: 2, 2: 0}, self.bar_offsets(device))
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

    def test_incoming_notes_are_not_forwarded(self):
        device = Device(0.0)
        device.play(0.0, 1.0, thru_at=(0.3,))
        self.assertEqual([], device.log)


if __name__ == "__main__":
    unittest.main(verbosity=2)
