"""Offline DSP test of GENESIS Bank Spike: run the exact Bitwig 6.1.7 compiler's LLVM IR.

GENESIS-authored. Label: **simulated** (not host). Same harness as
../genesis-spike/test_dsp.py: Bitwig's own Nitro front end produces the IR
(upstream NitroSemanticProbe, 44.1 kHz, block size 1), and llvmlite JIT-executes it.
The event-port ABI ({data, callback, context, count, capacity, stride};
NoteEvent = {type, channel, key, v, ...}) comes from that IR. Here the note-thru
port carries a burst of several protocol symbols per frame. Bitwig's real input
event capacity per block, MIDI input path, velocity quantisation and scheduling
are NOT exercised.

Run inside the builder working copy (GENESIS_BUILDER_ROOT or ../.. of this file).
"""
from __future__ import annotations

import ctypes as c
import os
from pathlib import Path
import random
import sys
import unittest

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GENESIS_BUILDER_ROOT") or HERE.parents[1]).resolve()
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(HERE))
from grid_dsp_support import aligned, grid_ir  # noqa: E402  (external builder helpers)
import bank_protocol as bp  # noqa: E402

SR = 44100
BPM = 120.0
BEATS_PER_FRAME = BPM / 60.0 / SR
NOTE_ON, NOTE_OFF = 0, 1
THRU_CAPACITY = 256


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
    _fields_ = [("density", c.c_void_p), ("beat_time", c.c_void_p), ("beats_per_frame", c.c_void_p)]


class AudioOut(c.Structure):
    _fields_ = [("ui_state", c.c_void_p), ("ui_debug", c.c_void_p)]


ENGINE = None


def engine():
    global ENGINE
    if ENGINE is None:
        import llvmlite.binding as llvm
        llvm.initialize_native_target()
        llvm.initialize_native_asmprinter()
        (ir,) = grid_ir(HERE / "genesis_bank_spike.nitro", sample_rate=SR)
        module = llvm.parse_assembly(ir)
        module.verify()
        machine = llvm.Target.from_default_triple().create_target_machine()
        ENGINE = llvm.create_mcjit_compiler(module, machine)
        ENGINE.finalize_object()
    return ENGINE


class Device:
    """One compiled instance driven frame by frame (block size 1)."""

    def __init__(self, density: float = 1.0):
        jit = engine()

        def entry(name, result, *args):
            address = jit.get_function_address(f"__NCgenesis_bank_spike_{name}")
            if not address:
                raise AssertionError(f"missing entry {name}")
            return c.CFUNCTYPE(result, *args)(address)

        p = c.c_void_p
        self.state = aligned(c.c_uint8 * entry("sizeof", c.c_uint64)())
        entry("ctor", None, p, p, p)(self.state, None, None)
        self._process = entry("process", c.c_int32, p, p, c.c_uint64, p, p, p, p)
        self.density = aligned(c.c_float * 1)
        self.beat = aligned(c.c_double * 1)
        self.bpf = aligned(c.c_float * 1)
        self.ui = aligned(c.c_float * 4)
        self.ui_debug = aligned(c.c_float * 4)
        self.audio_in = aligned(AudioIn)
        self.audio_in.density, self.audio_in.beat_time, self.audio_in.beats_per_frame = (
            c.addressof(self.density), c.addressof(self.beat), c.addressof(self.bpf))
        self.audio_out = aligned(AudioOut)
        self.audio_out.ui_state, self.audio_out.ui_debug = c.addressof(self.ui), c.addressof(self.ui_debug)
        self.out_flags = aligned(c.c_uint64)
        self.playing_slot, self.trigger_slot = BoolSlot(), VoidSlot()
        self.thru = (NoteSlot * THRU_CAPACITY)()
        self.inputs = aligned(Port * 3)
        for port, slot in zip(self.inputs, (self.playing_slot, self.trigger_slot, self.thru[0])):
            port.data, port.stride = c.addressof(slot), c.sizeof(slot)
        self.inputs[2].capacity = THRU_CAPACITY
        self.note_buffer = (NoteSlot * 64)()
        self.outputs = aligned(Port * 1)
        self.outputs[0].data, self.outputs[0].capacity = c.addressof(self.note_buffer), 64
        self.outputs[0].stride = c.sizeof(NoteSlot)
        self.density[0] = density
        self.bpf[0] = BEATS_PER_FRAME
        self.playing = None
        self.beat_now = 0.0
        self.log: list[tuple[float, int, int, int, int]] = []  # (beat, type, channel, key, velocity 0..127)
        self.pending: list[tuple[int, int, int]] = []  # (type, key, velocity) note input queue

    def send(self, symbols, *, note_off: bool = True) -> None:
        """Queue protocol symbols on the note input (as MIDI note-on/off pairs)."""
        for key, vel in symbols:
            self.pending.append((NOTE_ON, key, vel))
            if note_off:
                self.pending.append((NOTE_OFF, key, 0))

    def run(self, beat: float, playing: bool, *, press: bool = False, per_frame: int = 32) -> None:
        if playing != self.playing:
            self.playing_slot.value, self.inputs[0].count, self.playing = int(playing), 1, playing
        if press:
            self.inputs[1].count = 1
        batch, self.pending = self.pending[:per_frame], self.pending[per_frame:]
        for slot, (kind, key, vel) in zip(self.thru, batch):
            slot.note.type, slot.note.channel, slot.note.key = kind, 0, key
            slot.note.v = vel / 127.0
        self.inputs[2].count = len(batch)
        self.beat[0] = beat
        self.beat_now = beat
        self.outputs[0].count = 0
        self._process(self.state, c.addressof(self.audio_in), 0, c.addressof(self.audio_out),
                      c.addressof(self.out_flags), c.addressof(self.inputs), c.addressof(self.outputs))
        for port in self.inputs:
            port.count = 0
        for slot in self.note_buffer[:self.outputs[0].count]:
            n = slot.note
            self.log.append((beat, n.type, n.channel, n.key, round(n.v * 127)))

    def play(self, start_beat: float, beats: float, *, presses=(), writes=(), per_frame: int = 32) -> float:
        """Play `beats` beats. `writes` = [(beat, symbols)], queued when that beat is reached."""
        frames = int(round(beats / BEATS_PER_FRAME))
        presses = sorted(presses)
        writes = sorted(writes, key=lambda w: w[0])
        beat = start_beat
        for index in range(frames):
            beat = start_beat + index * BEATS_PER_FRAME
            while writes and beat >= writes[0][0]:
                self.send(writes.pop(0)[1])
            press = bool(presses) and beat >= presses[0]
            if press:
                presses.pop(0)
            self.run(beat, True, press=press, per_frame=per_frame)
        return beat + BEATS_PER_FRAME

    def idle(self, beat: float, frames: int = 64, per_frame: int = 32) -> None:
        for _ in range(frames):
            self.run(beat, False, per_frame=per_frame)

    # Views on the log.
    def music(self, kind=NOTE_ON):
        return [e for e in self.log if e[2] == 0 and e[1] == kind]

    def status(self):
        return [(beat, key, vel) for beat, kind, ch, key, vel in self.log if ch == 15 and kind == NOTE_ON]


def bar_of(beat: float) -> int:
    return int(beat // 4.0 + 1e-9)


def test_bank(seed: int = 7, n: int = bp.MAX_CELLS) -> list[int]:
    rng = random.Random(seed)
    return [rng.choice((60, 62, 63, 65, 67, 68, 70, 72, 74, 75)) for _ in range(n)]


class GenesisBankSpikeDSP(unittest.TestCase):
    def assert_balanced(self, log):
        held: dict[tuple[int, int], int] = {}
        for _, kind, channel, key, _ in log:
            if kind == NOTE_ON:
                self.assertNotIn((channel, key), held, f"note-on while ch{channel}/{key} is held")
                held[(channel, key)] = 1
            elif kind == NOTE_OFF:
                self.assertIn((channel, key), held, "note-off without a matching note-on")
                del held[(channel, key)]
        self.assertEqual({}, held, "notes left hanging")

    def finish(self, device, beat):
        device.idle(beat, frames=4096)
        self.assert_balanced(device.log)

    def test_slot_a_plays_60_every_sixteenth(self):
        device = Device()
        end = device.play(0.0, 4.0)
        self.finish(device, end)
        ons = device.music()
        self.assertEqual(16, len(ons))
        self.assertEqual({60}, {key for *_, key, _ in ons})
        self.assertEqual(list(range(16)), [round(b * 4) for b, *_ in ons])
        self.assertTrue(all(vel == 100 for *_, vel in ons))
        self.assertEqual([], device.status())

    def test_write_mid_bar_swaps_exactly_at_next_bar(self):
        device = Device()
        frame = bp.encode([67] * bp.MAX_CELLS, gen=5)
        end = device.play(0.0, 12.0, writes=[(1.3, frame)])
        self.finish(device, end)
        ons = device.music()
        before = [b for b, *_, key, _ in ons if key == 60]
        after = [b for b, *_, key, _ in ons if key == 67]
        self.assertEqual(16, len(before))
        self.assertAlmostEqual(3.75, max(before), delta=2 * BEATS_PER_FRAME)
        self.assertAlmostEqual(4.0, min(after), delta=2 * BEATS_PER_FRAME)
        self.assertEqual(len(ons), len(before) + len(after), "only 60 or 67 may sound")
        status = device.status()
        self.assertEqual([bp.ST_ACCEPT, bp.ST_SWAP], [key for _, key, _ in status])
        self.assertTrue(all(vel == bp.status_velocity(5) for *_, vel in status))
        accept_beat, swap_beat = status[0][0], status[1][0]
        self.assertLess(accept_beat, 4.0)  # 3,086 events at 32 per frame complete well before the bar
        self.assertAlmostEqual(4.0, swap_beat, delta=2 * BEATS_PER_FRAME)

    def test_full_bank_is_sampled_at_cell_index(self):
        bank = test_bank()
        device = Device()
        end = device.play(0.0, 4.0 * 6, writes=[(0.5, bp.encode(bank, gen=9))], per_frame=4)
        self.finish(device, end)
        for beat, _, _, key, _ in device.music():
            sixteenth = round(beat * 4)
            if bar_of(beat) == 0:
                self.assertEqual(60, key, f"slot A must play until the bar, beat {beat}")
            else:
                self.assertEqual(bank[(sixteenth * 24) % len(bank)], key, f"beat {beat}")

    def test_partial_write_never_leaks(self):
        # The write spans more than one bar (1 symbol per frame, ~3,086 frames per... slowed
        # to 1 event every frame = ~0.07 s); the bar passes mid-write and must not swap.
        bank = [67] * bp.MAX_CELLS
        device = Device()
        end = device.play(3.95, 8.05, writes=[(3.95, bp.encode(bank, gen=1))], per_frame=1)
        self.finish(device, end)
        status = device.status()
        self.assertEqual(bp.ST_ACCEPT, status[0][1])
        accept_beat = status[0][0]
        self.assertGreater(accept_beat, 4.0, "write must still be in progress at the first bar")
        for beat, *_, key, _ in device.music():
            expected = 67 if beat >= 8.0 - 1e-9 else 60
            self.assertEqual(expected, key, f"beat {beat}")

    def test_corrupted_cell_is_refused_and_a_continues(self):
        device = Device()
        frame = bp.encode([67] * bp.MAX_CELLS, gen=3, corrupt_cell=700)
        end = device.play(0.0, 8.0, writes=[(0.5, frame)])
        self.finish(device, end)
        self.assertEqual([bp.ST_BAD_CHECKSUM], [key for _, key, _ in device.status()])
        self.assertEqual({60}, {key for *_, key, _ in device.music()})

    def test_dropped_symbol_and_wrong_length_are_refused(self):
        frame = bp.encode([67] * 100, gen=4)
        for broken, expected in ((frame[:50] + frame[51:], bp.ST_BAD_SEQUENCE),
                                 (frame[:-5] + frame[-4:], bp.ST_BAD_LENGTH),
                                 (frame[:-2] + frame[-1:], bp.ST_BAD_CHECKSUM),
                                 (frame[1:], bp.ST_BAD_FRAME),
                                 (frame[:-1] + [(9, bp.OP_COMMIT)], bp.ST_BAD_FRAME)):
            device = Device()
            end = device.play(0.0, 8.0, writes=[(0.5, broken)])
            self.finish(device, end)
            self.assertEqual([expected], [key for _, key, _ in device.status()])
            self.assertEqual({60}, {key for *_, key, _ in device.music()})

    def test_new_begin_cancels_ready_and_latest_complete_frame_wins(self):
        device = Device()
        first = bp.encode([67] * 384, gen=10)
        second_head = bp.encode([69] * 384, gen=11)[:100]  # aborted before commit
        third = bp.encode([71] * 384, gen=12)
        end = device.play(0.0, 16.0, writes=[(0.5, first), (3.0, second_head), (5.0, third)])
        self.finish(device, end)
        keys_by_bar = {}
        for beat, *_, key, _ in device.music():
            keys_by_bar.setdefault(bar_of(beat), set()).add(key)
        self.assertEqual({0: {60}, 1: {60}, 2: {71}, 3: {71}}, keys_by_bar)
        self.assertEqual([(bp.ST_ACCEPT, 10), (bp.ST_ACCEPT, 12), (bp.ST_SWAP, 12)],
                         [(key, (vel - 1)) for _, key, vel in device.status()])

    def test_revert_swaps_back_at_bar_and_is_refused_without_other_slot(self):
        fresh = Device()
        end = fresh.play(0.0, 8.0, presses=(1.0,))
        self.finish(fresh, end)
        self.assertEqual([bp.ST_REVERT_REFUSED], [key for _, key, _ in fresh.status()])
        self.assertEqual({60}, {key for *_, key, _ in fresh.music()})

        device = Device()
        end = device.play(0.0, 16.0, writes=[(0.5, bp.encode([67] * 384, gen=2))], presses=(5.0, 9.0))
        self.finish(device, end)
        keys_by_bar = {}
        for beat, *_, key, _ in device.music():
            keys_by_bar.setdefault(bar_of(beat), set()).add(key)
        self.assertEqual({0: {60}, 1: {67}, 2: {60}, 3: {67}}, keys_by_bar)
        self.assertEqual([bp.ST_ACCEPT, bp.ST_SWAP, bp.ST_REVERT, bp.ST_REVERT],
                         [key for _, key, _ in device.status()])

    def test_commit_while_stopped_waits_for_a_bar_boundary(self):
        device = Device()
        device.send(bp.encode([67] * 384, gen=6))
        device.idle(0.0, frames=200)
        self.assertEqual([bp.ST_ACCEPT], [key for _, key, _ in device.status()])
        end = device.play(2.5, 4.0)  # starts mid bar 0, crosses bar 1 at beat 4
        self.finish(device, end)
        for beat, *_, key, _ in device.music():
            self.assertEqual(67 if beat >= 4.0 - 1e-9 else 60, key, f"beat {beat}")

    def test_jump_and_stop_release_everything(self):
        device = Device()
        device.play(0.0, 0.1)
        device.play(8.75, 1.0)
        device.idle(9.75, frames=10)
        self.assert_balanced(device.log)

    def test_protocol_notes_are_never_forwarded(self):
        device = Device(density=0.0)
        end = device.play(0.0, 4.0, writes=[(0.2, bp.encode(test_bank(n=200), gen=1))])
        device.idle(end, frames=4096)
        self.assertEqual([], device.music())
        self.assertEqual({15}, {ch for _, _, ch, _, _ in device.log})

    def test_reference_decoder_matches_device_on_random_damage(self):
        rng = random.Random(1234)
        for trial in range(12):
            bank = test_bank(seed=trial, n=rng.randint(1, 300))
            frame = bp.encode(bank, gen=rng.randint(0, 127))
            damaged = list(frame)
            for _ in range(rng.randint(0, 2)):
                i = rng.randrange(len(damaged))
                op = rng.choice(("drop", "dup", "flip"))
                if op == "drop":
                    del damaged[i]
                elif op == "dup":
                    damaged.insert(i, damaged[i])
                else:
                    damaged[i] = ((damaged[i][0] + 1) % 128, damaged[i][1])
            model = bp.Decoder()
            for key, vel in damaged:
                model.feed(key, vel)
            device = Device(density=0.0)
            device.send(damaged)
            device.idle(0.0, frames=len(damaged) // 16 + 8)
            self.assertEqual([(code, bp.status_velocity(gen)) for code, gen in model.result],
                             [(key, vel) for _, key, vel in device.status()], f"trial {trial}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
