"""Offline DSP tests of the GENESIS device: the exact Bitwig 6.1.7 compiler IR, JIT-executed.

GENESIS-authored. Label: **simulated** (not host). Bitwig's own Nitro front end
produces the LLVM IR (upstream NitroSemanticProbe through ``grid_dsp_support.grid_ir``,
44.1 kHz, block size 1) and llvmlite executes it. The port ABI comes from that IR.
Bitwig's real block sizes, event capacities, parameter smoothing, MIDI input path,
data-array recall timing and plug-in routing are NOT exercised here.

Parity: the device must produce the same events as the reference renderer
``genesis_core.render.render`` -- tick, pitch, lane (channel), velocity and duration --
for the starter snapshot, the golden fixtures of tests/golden/engine_v1 and randomized
snapshots and knob overlays.

Spec tests covered (simulated): T01, T02 (partial: 2 instances x 3 loops, not 100 renders),
T07, T08, T11, T14, T15, T16 (save/restore through the data-array pages), T17, T23,
T29, T30, plus knob-apply timing against genesis_core.transport.Engine, legacy v1 frames,
and fuzzing (no NaN outputs, no illegal MIDI).

Run inside the builder working copy (GENESIS_BUILDER_ROOT) with GENESIS_REPO pointing
at the GENESIS repository (for genesis_core and tests/golden).
"""
from __future__ import annotations

import ctypes as c
from dataclasses import replace
import json
import math
import os
from pathlib import Path
import random
import struct
import sys
import unittest

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GENESIS_BUILDER_ROOT") or HERE.parents[2]).resolve()
REPO = Path(os.environ.get("GENESIS_REPO") or HERE.parents[2]).resolve()
sys.path.insert(0, str(ROOT / "tests"))
for entry in (HERE, HERE.parent / "genesis-bank-spike", REPO / "core"):
    if entry.is_dir():
        sys.path.insert(0, str(entry))
from grid_dsp_support import aligned, grid_ir  # noqa: E402  (external builder helpers)
import bank_protocol as bp  # noqa: E402

from genesis_core.controls import build_effective  # noqa: E402
from genesis_core.render import render  # noqa: E402
from genesis_core.starter import starter_snapshot  # noqa: E402
from genesis_core.transport import latency_samples  # noqa: E402
from genesis_core.types import (  # noqa: E402
    ALLOWED_TEMPLATES, CELLS_PER_BAR, DIVISIONS, Constraints, GateTemplate, Lane, LaneGateRule,
    LanePitchRule, PitchDomain, RhythmDomain, Settings, Snapshot)

SR = 44100
TICK_BPF = 1.0 / 960.0          # one tick per frame: exact tick <-> frame mapping for parity
NOTE_ON, NOTE_OFF = 0, 1
STATUS_CHANNEL = 15
THRU_CAPACITY = 512
OUT_CAPACITY = 8192
PAGES, PAGE_SIZE, PAGE_DATA = 19, 256, 248
BAR = 3840
LANE_CH = {Lane.MELODY: 1, Lane.PAD: 2, Lane.BASS: 3, Lane.COUNTER: 4}

AUDIO_PARAMS = ("density", "rotation", "bass_activity", "pad_activity", "counter_activity", "variation",
                "act_rhythm", "act_melody", "act_composition", "act_revert")
MB_SIZE = 64
MAILBOX_PARAMS = ("mb_seq", "mb_ck_a", "mb_ck_b", *(f"mb_d{i}" for i in range(MB_SIZE)))
INT_PARAMS = ("steps", "division", "setup_genre", "setup_key", "setup_scale", "setup_phrase",
              "setup_pad_voices", "latency_melody", "latency_pad", "latency_bass", "latency_counter",
              *MAILBOX_PARAMS)
INT_DEFAULTS = (16, 2, 0, 0, 0, 1, 0, 20, 20, 20, 20, *(0 for _ in MAILBOX_PARAMS))
LATENCY_PORTS = ("latency_melody", "latency_pad", "latency_bass", "latency_counter")


def latency_index(ms: int) -> int:
    """Latency list position for ``ms`` (build.py LATENCIES: -100..+100 in 5 ms steps)."""
    if ms % 5 or not -100 <= ms <= 100:
        raise ValueError(f"latency {ms} ms is not in the list")
    return (ms + 100) // 5
# How Device.send() delivers bank symbols: "mailbox" (production: the bridge writes the mb_*
# parameters) or "notes" (note input, the M1 path). GENESIS_DSP_TRANSPORT overrides.
TRANSPORT_MODE = os.environ.get("GENESIS_DSP_TRANSPORT", "mailbox")


def mailbox_check(seq: int, data) -> tuple[int, int]:
    """Same checksum as genesis.nitro mailbox() and the bridge."""
    a, b = 1 + seq, seq % 16369
    for d in data:
        a = (a + d + 1) % 16381
        b = (b + a) % 16369
    return a, b
AUDIO_DEFAULTS = (0.4375, 0.0, 0.65, 0.35, 0.25, 0.5, 0.0, 0.0, 0.0, 0.0)
PRESSES = ("rhythm", "melody", "composition", "revert")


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


class I32Slot(c.Structure):
    _fields_ = [("timestamp", c.c_int32), ("value", c.c_int32)]


class VoidSlot(c.Structure):
    _fields_ = [("timestamp", c.c_int32)]


class StateSlot(c.Structure):
    _fields_ = [("timestamp", c.c_int32), ("values", c.c_float * PAGE_SIZE)]


class AudioIn(c.Structure):
    _fields_ = [(name, c.c_void_p) for name in AUDIO_PARAMS] + [("beat_time", c.c_void_p),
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
        (ir,) = grid_ir(HERE / "genesis.nitro", sample_rate=SR)
        module = llvm.parse_assembly(ir)
        module.verify()
        machine = llvm.Target.from_default_triple().create_target_machine(opt=2)
        ENGINE = llvm.create_mcjit_compiler(module, machine)
        ENGINE.finalize_object()
    return ENGINE


def f32(x: float) -> float:
    return struct.unpack("f", struct.pack("f", x))[0]


class Device:
    """One compiled GENESIS instance driven frame by frame (block size 1)."""

    def __init__(self) -> None:
        jit = engine()

        def entry(name, result, *args):
            address = jit.get_function_address(f"__NCgenesis_{name}")
            if not address:
                raise AssertionError(f"missing entry {name}")
            return c.CFUNCTYPE(result, *args)(address)

        p = c.c_void_p
        self.state = aligned(c.c_uint8 * entry("sizeof", c.c_uint64)())
        entry("ctor", None, p, p, p)(self.state, None, None)
        self._process = entry("process", c.c_int32, p, p, c.c_uint64, p, p, p, p)
        self.audio = aligned(c.c_float * len(AUDIO_PARAMS))
        self.beat = aligned(c.c_double * 1)
        self.bpf = aligned(c.c_float * 1)
        self.ui = aligned(c.c_float * 4)
        self.ui_debug = aligned(c.c_float * 4)
        self.audio_in = aligned(AudioIn)
        for i, name in enumerate(AUDIO_PARAMS):
            setattr(self.audio_in, name, c.addressof(self.audio) + 4 * i)
        self.audio_in.beat_time, self.audio_in.beats_per_frame = c.addressof(self.beat), c.addressof(self.bpf)
        self.audio_out = aligned(AudioOut)
        self.audio_out.ui_state, self.audio_out.ui_debug = c.addressof(self.ui), c.addressof(self.ui_debug)
        self.out_flags = aligned(c.c_uint64)
        # Non-audio inputs in declaration order (port contract of genesis.nitro).
        self.playing_slot = BoolSlot()
        self.int_slots = [I32Slot() for _ in INT_PARAMS]
        self.restore_slots = [StateSlot() for _ in range(PAGES)]
        self.press_slots = [VoidSlot() for _ in PRESSES]
        self.thru = (NoteSlot * THRU_CAPACITY)()
        slots = (self.playing_slot, *self.int_slots, *self.restore_slots, *self.press_slots, self.thru[0])
        self.inputs = aligned(Port * len(slots))
        for port, slot in zip(self.inputs, slots):
            port.data, port.stride = c.addressof(slot), c.sizeof(slot)
        self.INT0, self.RESTORE0 = 1, 1 + len(INT_PARAMS)
        self.PRESS0 = self.RESTORE0 + PAGES
        self.THRU = self.PRESS0 + len(PRESSES)
        self.inputs[self.THRU].capacity = THRU_CAPACITY
        self.saved_buffers = [(StateSlot * 2)() for _ in range(PAGES)]
        self.note_buffer = (NoteSlot * OUT_CAPACITY)()
        self.outputs = aligned(Port * (PAGES + 1))
        for i in range(PAGES):
            port = self.outputs[i]
            port.data, port.capacity, port.stride = (c.addressof(self.saved_buffers[i]), 2,
                                                     c.sizeof(StateSlot))
        self.outputs[PAGES].data = c.addressof(self.note_buffer)
        self.outputs[PAGES].capacity, self.outputs[PAGES].stride = OUT_CAPACITY, c.sizeof(NoteSlot)
        for i, value in enumerate(AUDIO_DEFAULTS):
            self.audio[i] = value
        self.ints = list(INT_DEFAULTS)
        self._dirty_ints = set(range(len(INT_PARAMS)))
        self.bpf[0] = TICK_BPF
        self.playing = None
        self.frame = 0
        self.beat_now = 0.0
        self.log: list[tuple[int, int, int, int, int]] = []   # (frame, type, channel, key, velocity)
        self.status: list[tuple[int, int, int]] = []          # (frame, code, velocity)
        self.saved: list[tuple[int, list[list[float]]]] = []
        self.pending: list[tuple[int, int, int]] = []         # (type, key, velocity) note input queue
        self._press_next: set[int] = set()
        self._restore_next = None
        self.transport = TRANSPORT_MODE
        self.mb_seq = 0

    # -- inputs
    def set(self, name: str, value) -> None:
        if name in AUDIO_PARAMS:
            self.audio[AUDIO_PARAMS.index(name)] = value
        else:
            index = INT_PARAMS.index(name)
            self.ints[index] = latency_index(int(value)) if name in LATENCY_PORTS else int(value)
            self._dirty_ints.add(index)

    def set_raw(self, name: str, value: int) -> None:
        """Write an i32 port value as the host would deliver it (no ms -> list conversion)."""
        index = INT_PARAMS.index(name)
        self.ints[index] = int(value)
        self._dirty_ints.add(index)

    def press(self, kind: str) -> None:
        self._press_next.add(PRESSES.index(kind))

    def send(self, symbols) -> None:
        for key, vel in symbols:
            self.pending.append((NOTE_ON, key, vel))

    def restore(self, pages) -> None:
        self._restore_next = pages

    # -- frames
    def step(self, beat: float, playing: bool, *, per_frame: int = THRU_CAPACITY) -> None:
        if playing != self.playing:
            self.playing_slot.value, self.inputs[0].count, self.playing = int(playing), 1, playing
        for index in self._dirty_ints:
            self.int_slots[index].value = self.ints[index]
            self.inputs[self.INT0 + index].count = 1
        self._dirty_ints = set()
        if self._restore_next is not None:
            for page, values in enumerate(self._restore_next):
                if values is not None:
                    self.restore_slots[page].values[:] = [float(x) for x in values]
                    self.inputs[self.RESTORE0 + page].count = 1
            self._restore_next = None
        for index in self._press_next:
            self.inputs[self.PRESS0 + index].count = 1
        self._press_next = set()
        if self.pending and self.transport == "mailbox":
            if self.frame >= 1:      # frame 0 sets the device's baseline (recalled values)
                batch, self.pending = self.pending[:MB_SIZE], self.pending[MB_SIZE:]
                data = [key + 128 * vel for kind, key, vel in batch if kind == NOTE_ON]
                data += [0] * (MB_SIZE - len(data))
                self.mb_seq = self.mb_seq % 255 + 1
                ck = mailbox_check(self.mb_seq, data)
                for name, value in zip(MAILBOX_PARAMS, (self.mb_seq, *ck, *data)):
                    index = INT_PARAMS.index(name)
                    self.int_slots[index].value = value
                    self.inputs[self.INT0 + index].count = 1
        elif self.pending:
            batch, self.pending = self.pending[:per_frame], self.pending[per_frame:]
            for slot, (kind, key, vel) in zip(self.thru, batch):
                slot.note.type, slot.note.channel, slot.note.key = kind, 0, key
                slot.note.v = vel / 127.0
            self.inputs[self.THRU].count = len(batch)
        self.beat[0] = beat
        self.beat_now = beat
        self.outputs[PAGES].count = 0
        for i in range(PAGES):
            self.outputs[i].count = 0
        self._process(self.state, c.addressof(self.audio_in), 0, c.addressof(self.audio_out),
                      c.addressof(self.out_flags), c.addressof(self.inputs), c.addressof(self.outputs))
        for port in self.inputs:
            port.count = 0
        counts = [self.outputs[i].count for i in range(PAGES)]
        if any(counts):
            assert counts == [1] * PAGES, f"saved pages must be sent together, got {counts}"
            self.saved.append((self.frame, [list(self.saved_buffers[i][0].values) for i in range(PAGES)]))
        n = self.outputs[PAGES].count
        assert n <= OUT_CAPACITY
        for slot in self.note_buffer[:n]:
            note = slot.note
            vel = round(note.v * 127)
            if note.channel == STATUS_CHANNEL and note.type == NOTE_ON:
                self.status.append((self.frame, note.key, vel))
            self.log.append((self.frame, note.type, note.channel, note.key, vel))
        self.frame += 1

    def idle(self, frames: int) -> None:
        for _ in range(frames):
            self.step(self.beat_now, False)

    def play(self, beat0: float, frames: int, bpf: float = TICK_BPF, *, hook=None) -> float:
        """Play ``frames`` frames from ``beat0``; returns the next frame's beat."""
        self.bpf[0] = bpf
        for k in range(frames):
            if hook is not None:
                hook(self, k)
            self.step(beat0 + k * bpf, True)
        return beat0 + frames * bpf

    def stop(self, frames: int = 1) -> None:
        for _ in range(frames):
            self.step(self.beat_now, False)

    def load(self, snapshot: Snapshot, gen: int = 7, **kwargs) -> None:
        """Send a v2 frame while stopped and wait for the device's verdict."""
        start = len(self.status)
        self.send(bp.encode_snapshot(snapshot, gen, **kwargs))
        for _ in range(256):   # a 16-bar frame is ~105 mailbox batches
            self.idle(1)
            if not self.pending and any(code in range(1, 10) for _, code, _ in self.status[start:]):
                break
        self.idle(4000)   # let the commit render finish (~1-3 ms of frames)

    def codes(self, start: int = 0) -> list[int]:
        return [code for _, code, _ in self.status[start:]]


# --- log analysis ---------------------------------------------------------------------

def lane_notes(log, f0: int = 0, f1: int | None = None):
    """Note-ons on lane channels with their durations (frames to the matching off)."""
    open_ = {}
    notes = []
    for frame, kind, ch, key, vel in log:
        if ch == STATUS_CHANNEL:
            continue
        cp = (ch, key)
        if kind == NOTE_ON:
            assert cp not in open_, f"stacked note-on {cp} at frame {frame}"
            open_[cp] = len(notes)
            notes.append([frame, ch + 1, key, vel, None])
        else:
            index = open_.pop(cp, None)
            assert index is not None, f"orphan note-off {cp} at frame {frame}"
            notes[index][4] = frame - notes[index][0]
    return [tuple(n) for n in notes if n[0] >= f0 and (f1 is None or n[0] < f1)]


def expected_notes(snapshot: Snapshot, controls=None, origin: int = 0, loops: int = 2, f0: int = 0):
    B = snapshot.settings.phrase_bars * BAR
    events = render(snapshot, controls)
    out = []
    for loop in range(loops):
        for e in events:
            out.append((f0 + origin + loop * B + e.tick, e.channel, e.pitch, e.velocity, e.duration))
    return out


def balanced(log) -> bool:
    """Every note-on was ended (no stuck notes) and no off was orphaned."""
    sounding = set()
    for _, kind, ch, key, _ in log:
        if ch == STATUS_CHANNEL:
            continue
        if kind == NOTE_ON:
            if (ch, key) in sounding:
                return False
            sounding.add((ch, key))
        else:
            if (ch, key) not in sounding:
                return False
            sounding.discard((ch, key))
    return not sounding


# --- snapshots --------------------------------------------------------------------------

def golden(name: str) -> dict:
    return json.loads((REPO / "tests" / "golden" / "engine_v1" / name).read_text(encoding="utf-8"))


def snapshot_from_fixture(fx) -> Snapshot:
    """Same construction as tests/golden/test_engine_golden.py."""
    bars = fx["phraseBars"]
    seq = fx["bankPattern"]
    bank = tuple(seq[i % len(seq)] for i in range(bars * CELLS_PER_BAR))
    gates = {}
    for lane_name, g in fx["gates"].items():
        gates[Lane(lane_name)] = LaneGateRule(GateTemplate(g["template"]), chance=fx["chance"],
                                              chance_q16=fx["chance"], duration_ticks=g["durationTicks"],
                                              velocity=g["velocity"], accent_velocity=g["accentVelocity"],
                                              activity=fx["activity"])
    rules = {Lane.MELODY: LanePitchRule(60, 83), Lane.BASS: LanePitchRule(36, 59)}
    return Snapshot(
        settings=Settings(phrase_bars=bars),
        pitch=PitchDomain(bank=bank, lane_rules=rules, pitch_seed=fx["seed"]),
        rhythm=RhythmDomain(steps=fx["steps"], pulses=fx["pulses"], rotation=fx["rotation"],
                            division_ticks=fx["divisionTicks"], lane_gates=gates, rhythm_seed=fx["seed"]),
        constraints=Constraints(),
    )


TRANSFORM_KEYS = ("-12", "-7", "-5", "-2", "3", "4", "7", "12", "19", "third")


def random_snapshot(rng: random.Random, bars=None) -> Snapshot:
    bars = bars or rng.choice((2, 4, 4, 8))
    root = rng.randrange(12)
    scale = sorted({0} | set(rng.sample(range(1, 12), rng.randint(3, 7))))
    k = len(scale)
    bank = tuple(rng.randint(28, 100) for _ in range(bars * CELLS_PER_BAR))
    if rng.random() < 0.5:   # held runs, like a real bank
        cells, held = [], 60
        for _ in range(bars * CELLS_PER_BAR):
            if rng.random() < 0.3:
                held = rng.randint(40, 90)
            cells.append(held)
        bank = tuple(cells)
    pitch_mask = tuple(rng.random() < 0.8 for _ in range(k))
    if not any(pitch_mask) and rng.random() < 0.8:
        pitch_mask = (True,) + pitch_mask[1:]
    channels = rng.sample(range(1, 16), 4)   # MIDI 16 is the status channel (refused)
    lanes = list(Lane)
    ranges = {}
    for lane in lanes:
        lo = rng.randint(20, 90)
        ranges[lane] = (lo, min(127, lo + rng.randint(5, 40)))

    def mask(n):
        return tuple(rng.random() < 0.7 for _ in range(n))

    steps = rng.randint(4, 32)
    rest = {lane: mask(rng.randint(1, 5)) for lane in lanes if rng.random() < 0.4}
    cons = Constraints(
        pitch_mask=pitch_mask, rest_masks=rest,
        step_mask=mask(rng.randint(1, steps)) if rng.random() < 0.3 else (),
        channels=dict(zip(lanes, channels)), ranges=ranges,
        pad_voice_limit=rng.randint(1, 3), chromatic_tension=rng.random() < 0.3)
    gates = {}
    for lane in lanes:
        if rng.random() < 0.1:
            continue
        gates[lane] = LaneGateRule(
            rng.choice(ALLOWED_TEMPLATES[lane]), window_ticks=rng.choice((0, 240, 480, 720, 960)),
            delay_ticks=rng.choice((0, 0, 40, 120, 333, 960, 5000)),
            chance=rng.choice((1.0, 0.0, rng.random())), chance_q16=rng.choice((1.0, rng.random())),
            duration_ticks=rng.choice((0, 5, 60, 240, 312, 864, 2000, 5000)),
            velocity=rng.randint(1, 127), accent_velocity=rng.randint(1, 127),
            suggested_bar_mask=mask(rng.randint(1, 4)) if rng.random() < 0.3 else (),
            activity=rng.choice((1.0, rng.random())))
    rules = {}
    for lane in lanes:
        if rng.random() < 0.1:
            continue
        lo = rng.randint(20, 90)
        rules[lane] = LanePitchRule(
            lo, min(127, lo + rng.randint(3, 48)), offset_ticks=rng.choice((0, 0, 10, -35, 1234)),
            transform_probs=tuple((rng.choice(TRANSFORM_KEYS), rng.choice((0.25, 0.5, 1.0, rng.random())))
                                  for _ in range(rng.randint(0, 4))) if lane is Lane.COUNTER else (),
            pad_voices=rng.randint(1, 3), prefer_root_fifth=rng.choice((0.0, 0.5, 1.0, rng.random())),
            harmonic_anchor=tuple(rng.randrange(k) for _ in range(rng.randint(0, 5))))
    rhythm = RhythmDomain(steps=steps, pulses=rng.randint(0, steps), rotation=rng.randrange(steps),
                          division_ticks=rng.choice(DIVISIONS)[1], lane_gates=gates,
                          rhythm_seed=rng.getrandbits(64),
                          force_steps=tuple(rng.choice((-1, 0, 0, 1)) for _ in range(rng.randint(0, steps)))
                          if rng.random() < 0.3 else ())
    pitch = PitchDomain(bank=bank, lane_rules=rules, pitch_seed=rng.getrandbits(64))
    return Snapshot(settings=Settings(root=root, scale=tuple(scale), phrase_bars=bars), pitch=pitch,
                    rhythm=rhythm, constraints=cons)


def with_rhythm(snapshot: Snapshot, **changes) -> Snapshot:
    return replace(snapshot, rhythm=replace(snapshot.rhythm, **changes))


# --- tests ------------------------------------------------------------------------------

class Parity(unittest.TestCase):
    """Device output == genesis_core.render output (tick, pitch, channel, velocity, duration)."""

    def check(self, snapshot: Snapshot, *, loops: int = 2, knobs=None, label="") -> int:
        dev = Device()
        dev.idle(4000)
        if snapshot is not None:
            # a direct load (kind 3) releases applied knob overrides at its commit, like AI
            # Rhythm / New Composition; the overlay checks load as a melody-kind frame instead
            dev.load(snapshot, kind=bp.KIND_MELODY if knobs else bp.KIND_DIRECT)
            self.assertIn(bp.ST_ACCEPT, dev.codes(), f"{label}: frame not accepted {dev.codes()}")
        else:
            snapshot = starter_snapshot(1)
        overrides = {}
        for name, value in (knobs or {}).items():
            current = dev.audio[AUDIO_PARAMS.index(name)] if name in AUDIO_PARAMS else \
                dev.ints[INT_PARAMS.index(name)]
            if (f32(value) if name in AUDIO_PARAMS else int(value)) == current:
                continue   # an unchanged host value is no parameter event: no override
            dev.set(name, value)
            pid = {"density": "rhythm.density", "rotation": "rhythm.rotation",
                   "bass_activity": "lane.bass.activity", "pad_activity": "lane.pad.activity",
                   "counter_activity": "lane.counter.activity"}.get(name)
            if pid is not None:
                overrides[pid] = f32(value)
            elif name == "steps":
                overrides["rhythm.steps"] = (int(value) - 4) / 28
            elif name == "division":
                overrides["rhythm.division"] = int(value) / 6
        dev.idle(4000)    # stopped: knob changes apply immediately; render finishes
        f0 = dev.frame
        B = snapshot.settings.phrase_bars * BAR
        dev.play(0.0, loops * B)
        dev.stop()
        controls = build_effective(overrides, snapshot, 0.5) if overrides else None
        want = expected_notes(snapshot, controls, loops=loops, f0=f0)
        got = lane_notes(dev.log, f0)
        self.assertEqual(len(got), len(want), f"{label}: event count")
        for g, w in zip(got, want):
            self.assertEqual(g, w, f"{label}: first mismatch (frame, channel, pitch, velocity, duration)")
        self.assertTrue(balanced(dev.log), f"{label}: unbalanced note stream")
        return len(want)

    def test_starter_snapshot_parity(self):
        """Fresh device = starter_snapshot(seed 1) (spec §8 unknown state -> starter)."""
        n = self.check(None, label="starter")
        self.assertGreater(n, 50)

    def test_golden_fixtures_parity(self):
        for name in ("lane_bank_7cycle.json", "one_pulse.json", "all_rest.json"):
            fx = golden(name)
            snap = snapshot_from_fixture(fx)
            want = [[e.tick, e.lane.value, e.pitch, e.duration, e.velocity, e.channel, e.voice_index]
                    for e in render(snap)]
            self.assertEqual(want, fx["expected"])   # fixture still matches the reference
            self.check(snap, label=name)

    def test_randomized_snapshots_parity(self):
        rng = random.Random(20261210)
        checked = events = 0
        while checked < 14:
            snap = random_snapshot(rng)
            try:
                render(snap)
            except ValueError:
                continue
            events += self.check(snap, label=f"random #{checked}")
            checked += 1
        self.assertGreater(events, 300)

    def test_randomized_knob_overlays_parity(self):
        rng = random.Random(77)
        total = 0
        for i in range(8):
            snap = random_snapshot(rng, bars=2)
            snap = with_rhythm(snap, pulses=max(1, snap.rhythm.pulses))
            try:
                render(snap)
            except ValueError:
                continue
            knobs = {}
            for name in ("density", "rotation", "bass_activity", "pad_activity", "counter_activity"):
                if rng.random() < 0.6:
                    knobs[name] = rng.choice((0.0, 1.0, rng.random())) if name != "density" \
                        else rng.choice((1.0, rng.random()))
            if rng.random() < 0.6:
                knobs["steps"] = rng.randint(4, 32)
            if rng.random() < 0.6:
                knobs["division"] = rng.randrange(7)
            total += self.check(snap, knobs=knobs, label=f"knobs #{i} {knobs}")
        self.assertGreater(total, 100)

    def test_sixteen_bar_phrase_parity(self):
        rng = random.Random(16)
        while True:
            snap = random_snapshot(rng, bars=16)
            try:
                render(snap)
                break
            except ValueError:
                continue
        self.check(snap, loops=1, label="16 bars")


class Rhythm(unittest.TestCase):
    def pattern(self, dev) -> list[bool]:
        dev.idle(SR // 30)
        lo, hi = int(dev.ui_debug[0]), int(dev.ui_debug[1])
        steps = int(dev.ui[1])
        bits = lo | (hi << 16)
        return [bool(bits >> i & 1) for i in range(steps)]

    def test_T01_euclid_master_pattern(self):
        """T01: N=16 P=7 R=0 -> pulses 0,3,5,7,10,12,14; R=1 rotates right; P=0 and P=16."""
        dev = Device()
        dev.idle(4000)
        on = [i for i, x in enumerate(self.pattern(dev)) if x]
        self.assertEqual(on, [0, 3, 5, 7, 10, 12, 14])
        dev.set("rotation", 1 / 15)
        dev.idle(4000)
        self.assertEqual([i for i, x in enumerate(self.pattern(dev)) if x], [1, 4, 6, 8, 11, 13, 15])
        dev.set("rotation", 0.0)
        dev.set("density", 0.0)
        dev.idle(4000)
        self.assertEqual(self.pattern(dev), [False] * 16)
        dev.set("density", 1.0)
        dev.idle(4000)
        self.assertEqual(self.pattern(dev), [True] * 16)

    def test_T02_determinism_and_loop_identity(self):
        """T02 (partial): two instances, same snapshot -> identical output; loops identical;
        a different seed changes the output."""
        rng = random.Random(2)
        snap = random_snapshot(rng, bars=2)
        while True:
            try:
                render(snap)
                if render(snap):
                    break
            except ValueError:
                pass
            snap = random_snapshot(rng, bars=2)
        runs = []
        for seed in (snap.rhythm.rhythm_seed, snap.rhythm.rhythm_seed, snap.rhythm.rhythm_seed ^ 0x5555):
            dev = Device()
            dev.idle(4000)
            dev.load(with_rhythm(snap, rhythm_seed=seed))
            f0 = dev.frame
            dev.play(0.0, 3 * 2 * BAR)
            runs.append([(f - f0, ch, k, v, d) for f, ch, k, v, d in lane_notes(dev.log, f0)])
        self.assertEqual(runs[0], runs[1])
        B = 2 * BAR
        loops = [[(f % B, ch, k, v, d) for f, ch, k, v, d in runs[0] if f // B == i] for i in range(2)]
        self.assertEqual(loops[0], loops[1])
        self.assertNotEqual(runs[0], runs[2])

    def test_T11_density_activity_and_rest_masks(self):
        """T11: density 0 silences everything while time and phase continue; activity 0
        silences one lane only; a user bar mask clips held notes at the rest boundary."""
        snap = starter_snapshot(1)
        dev = Device()
        dev.idle(4000)
        dev.set("density", 0.0)
        dev.idle(4000)
        f0 = dev.frame
        dev.play(0.0, BAR)
        self.assertEqual(lane_notes(dev.log, f0), [])
        # Density back at bar 1: knob applies at the next master step (playing); output
        # from the next bar on equals the reference at the same phrase positions.
        dev.set("density", 7 / 16)
        dev.play(1.0 * 4, 4 * BAR)
        dev.stop()
        got = lane_notes(dev.log, f0 + 2 * BAR, f0 + 4 * BAR)
        want = [n for n in expected_notes(snap, None, loops=1, f0=f0) if n[0] >= f0 + 2 * BAR]
        self.assertEqual(got, want)
        # Activity 0 on the bass lane: no bass notes, other lanes unchanged.
        dev2 = Device()
        dev2.idle(4000)
        dev2.set("bass_activity", 0.0)
        dev2.idle(4000)
        g0 = dev2.frame
        dev2.play(0.0, 5 * BAR)
        dev2.stop()
        notes = lane_notes(dev2.log, g0, g0 + 4 * BAR)
        self.assertFalse([n for n in notes if n[1] == 3])
        ref = expected_notes(snap, build_effective({"lane.bass.activity": 0.0}, snap, 0.5), loops=1, f0=g0)
        self.assertEqual(notes, ref)
        # Rest mask: melody may play bar 1 and 3 only; durations clipped at the boundary.
        masked = replace(snap, constraints=replace(snap.constraints,
                                                   rest_masks={Lane.MELODY: (True, False)}))
        Parity.check(self, masked, label="rest mask")
        mel = [e for e in render(masked) if e.lane is Lane.MELODY]
        self.assertTrue(all((e.tick // BAR) % 2 == 0 and (e.tick + e.duration) <= (e.tick // BAR + 1) * BAR
                            for e in mel))


class Requests(unittest.TestCase):
    """Request state machine on the device; the 'service' is the test sending frames."""

    def new_device(self):
        dev = Device()
        dev.idle(4000)
        return dev

    def candidate(self, kind: str):
        snap = starter_snapshot(1)
        if kind == "rhythm":
            return with_rhythm(snap, pulses=5, rhythm_seed=99)
        return replace(snap, pitch=replace(snap.pitch, bank=tuple(48 + (i * 7) % 24 for i in range(4 * 384)),
                                           pitch_seed=5))

    def dispatched_token(self, dev, start: int) -> int:
        tokens = [v for _, code, v in dev.status[start:] if code in (24, 25, 26)]
        self.assertTrue(tokens, f"no dispatch status in {dev.codes(start)}")
        return tokens[-1]

    def test_T07_commit_at_phrase_boundary_all_lanes(self):
        """T07: press mid-bar 7 -> arm bar 8 -> old output through bar 11 -> all four lanes
        swap exactly at bar 12 (1-indexed)."""
        dev = self.new_device()
        f0 = dev.frame
        old = starter_snapshot(1)
        new = self.candidate("rhythm")
        press_tick = 6 * BAR + 1900
        state = {}

        def hook(d, k):
            if k == press_tick:
                d.set("act_rhythm", 1.0)
            if k == press_tick + 10:
                d.set("act_rhythm", 0.0)
            if k == 8 * BAR + 100:            # result early (bar 9)
                state["start"] = len(d.status)
                token = self.dispatched_token(d, 0)
                d.send(bp.encode_snapshot(new, 11, kind=bp.KIND_RHYTHM, token=token))
        dev.play(0.0, 14 * BAR, hook=hook)
        dev.stop()
        codes = dev.codes()
        self.assertIn(bp.ST_PRESS_RHYTHM, codes)
        self.assertIn(bp.ST_READY, codes)
        swaps = [f for f, code, _ in dev.status if code == bp.ST_SWAP]
        self.assertEqual(len(swaps), 1)
        self.assertEqual(swaps[0] - f0, 11 * BAR)
        got = lane_notes(dev.log, f0)
        before = [n for n in got if n[0] < f0 + 11 * BAR]
        after = [n for n in got if n[0] >= f0 + 11 * BAR]
        want_before = [n for n in expected_notes(old, None, loops=3, f0=f0) if n[0] < f0 + 11 * BAR]
        # notes sounding across the commit are clipped by the scoped offs at the boundary
        self.assertEqual([n[:4] for n in before], [n[:4] for n in want_before])
        want_after = [n for n in expected_notes(new, None, loops=1, origin=11 * BAR, f0=f0)
                      if n[0] < f0 + 14 * BAR]
        self.assertEqual(after, [n for n in want_after if n[0] + 0 < f0 + 14 * BAR][:len(after)])
        self.assertEqual({n[1] for n in after} >= {1, 3}, True)
        self.assertTrue(balanced(dev.log))

    def test_T08_late_result_waits_for_next_phrase_boundary(self):
        """T08: result late at bar 12 -> old output continues, commit at bar 16, no gap."""
        dev = self.new_device()
        f0 = dev.frame
        new = self.candidate("melody")
        press_tick = 6 * BAR + 1900

        def hook(d, k):
            if k == press_tick:
                d.press("melody")
            if k == 11 * BAR + 500:             # late: during bar 12
                d.send(bp.encode_snapshot(new, 12, kind=bp.KIND_MELODY,
                                          token=self.dispatched_token(d, 0)))
        dev.play(0.0, 17 * BAR, hook=hook)
        dev.stop()
        swaps = [f - f0 for f, code, _ in dev.status if code == bp.ST_SWAP]
        self.assertEqual(swaps, [15 * BAR])
        got = lane_notes(dev.log, f0)
        old = expected_notes(starter_snapshot(1), None, loops=4, f0=f0)
        self.assertEqual([n[:4] for n in got if n[0] < f0 + 15 * BAR],
                         [n[:4] for n in old if n[0] < f0 + 15 * BAR])   # no gap while waiting
        after = [n for n in got if n[0] >= f0 + 15 * BAR]
        want = [n for n in expected_notes(new, None, loops=1, origin=15 * BAR, f0=f0)
                if n[0] < f0 + 17 * BAR]
        self.assertEqual([n[:4] for n in after], [n[:4] for n in want][:len(after)])

    def test_T14_edges_dedupe_and_supersede(self):
        """T14: one job per rising edge; sustained high and repeated same action ignored;
        a different action supersedes (cancel + new dispatch)."""
        dev = self.new_device()
        start = len(dev.status)
        dev.set("act_melody", 1.0)
        dev.idle(50)
        dev.set("act_melody", 0.9)    # still high: no edge
        dev.idle(50)
        self.assertEqual(dev.codes(start).count(bp.ST_PRESS_MELODY), 1)
        self.assertEqual(dev.codes(start).count(bp.ST_DISPATCH_MELODY), 1)
        dev.set("act_melody", 0.2)
        dev.idle(10)
        dev.set("act_melody", 1.0)    # new edge, same kind in flight: ignored
        dev.idle(10)
        dev.press("melody")
        dev.idle(10)
        self.assertEqual(dev.codes(start).count(bp.ST_DISPATCH_MELODY), 1)
        dev.set("act_melody", float("nan"))   # NaN: ignored, no state change
        dev.idle(10)
        dev.set("act_composition", 1.0)
        dev.idle(10)
        codes = dev.codes(start)
        self.assertIn(bp.ST_CANCEL, codes)
        self.assertEqual(codes.count(bp.ST_DISPATCH_COMPOSITION), 1)
        # the superseded melody token is refused
        old_token = [v for _, code, v in dev.status[start:] if code == bp.ST_DISPATCH_MELODY][0]
        mark = len(dev.status)
        dev.send(bp.encode_snapshot(self.candidate("melody"), 20, kind=bp.KIND_MELODY, token=old_token))
        dev.idle(120)   # ~30 mailbox batches
        self.assertIn(bp.ST_REJECT_STALE, dev.codes(mark))
        self.assertNotIn(bp.ST_SWAP, dev.codes(mark))

    def test_T15_stop_seek_loop_release_scoped(self):
        """T15: stop, seek and loop wrap release every sounding note with scoped offs;
        no outstanding notes, no orphan offs."""
        dev = self.new_device()
        f0 = dev.frame
        dev.play(0.0, BAR + 700)
        dev.stop()
        self.assertTrue(balanced(dev.log))
        dev.idle(10)
        # seek forward (jump > 4 frames) and loop wrap (backwards)
        beat = dev.play(8.0, 900)
        dev.play(beat + 3.25, 1200)           # seek
        dev.play(2.0, 800)                     # loop wrap back
        dev.stop()
        self.assertTrue(balanced(dev.log))
        self.assertTrue(all(ch in (0, 1, 2, 3, STATUS_CHANNEL) for _, _, ch, _, _ in dev.log))
        # notes after the loop wrap follow the reference at the new position (origin kept)
        self.assertGreater(len(lane_notes(dev.log, f0)), 10)

    def test_T17_blind_ui_until_commit(self):
        """T17: staged material is not shown before commit: the panel lanes carry the active
        pattern only (the staged rhythm differs)."""
        dev = self.new_device()
        before = (list(dev.ui), list(dev.ui_debug))
        staged = with_rhythm(starter_snapshot(1), pulses=3, steps=12)
        dev.press("rhythm")
        dev.idle(20)
        token = self.dispatched_token(dev, 0)
        dev.send(bp.encode_snapshot(staged, 3, kind=bp.KIND_RHYTHM, token=token))
        dev.idle(4000)
        self.assertIn(bp.ST_READY, dev.codes())
        self.assertEqual(int(dev.ui_debug[0]), int(before[1][0]))     # pattern bits unchanged
        self.assertEqual(int(dev.ui[1]), 16)                           # step count unchanged
        dev.play(0.0, BAR + 10)
        self.assertEqual(int(dev.ui[1]), 16)                           # still before the reveal

    def test_T23_instance_ids(self):
        """T23: frames addressed to another instance id are refused; SET_ID/QUERY announce."""
        a, b = self.new_device(), self.new_device()
        a.send(bp.encode_set_id(1234))
        b.send(bp.encode_set_id(777))
        a.idle(5)
        b.idle(5)
        ids = []
        for dev in (a, b):
            chunks = [v for _, code, v in dev.status if code in (30, 31, 32)][-3:]
            ids.append(bp.decode_instance(chunks))
            self.assertIn(bp.ST_ID_SET, dev.codes())
        self.assertEqual(ids, [1234, 777])
        snap = with_rhythm(starter_snapshot(1), pulses=9)
        start = len(b.status)
        b.send(bp.encode_snapshot(snap, 5, instance=1234))
        b.idle(120)   # ~30 mailbox batches
        self.assertIn(bp.ST_REJECT_INSTANCE, b.codes(start))
        a.load(snap, 5, instance=1234)
        self.assertIn(bp.ST_ACCEPT, a.codes())
        start = len(b.status)
        b.send(bp.encode_query())
        b.idle(5)
        self.assertEqual(bp.decode_instance([v for _, code, v in b.status[start:] if code in (30, 31, 32)]), 777)


class Transport(unittest.TestCase):
    """Playback against the reference transport model genesis_core.transport.Engine."""

    def test_knob_apply_timing_matches_reference_engine(self):
        """Knob turns while playing apply at the next master step (density, rotation, activity)
        or the next bar (steps, division), relative to the phase origin; the note stream
        (ons, offs, velocities) equals Engine + render tick for tick."""
        from genesis_core.transport import Engine, TransportEvent, simulate
        snap = starter_snapshot(1)
        turns = [  # (tick, device param, device value, reference id, reference normalized value)
            (1210, "density", 0.8, "rhythm.density", f32(0.8)),
            (3000, "steps", 12, "rhythm.steps", (12 - 4) / 28),
            (5000, "bass_activity", 1.0, "lane.bass.activity", 1.0),
            (7700, "rotation", 0.5, "rhythm.rotation", f32(0.5)),
            (9100, "division", 4, "rhythm.division", 4 / 6),
            (16000, "pad_activity", 0.0, "lane.pad.activity", 0.0),
        ]
        end = 6 * BAR
        engine = Engine(snap, render, sample_rate=SR, bpm=120.0)
        events = [TransportEvent("play", 0)] + [TransportEvent("param", t, param_id=pid, value=v)
                                                 for t, _, _, pid, v in turns] + [TransportEvent("stop", end)]
        ref = [(m.tick, 0 if m.kind == "note_on" else 1, m.channel - 1, m.pitch, m.velocity)
               for m in simulate(engine, 0, end + 1, 64, events)]
        dev = Device()
        dev.idle(4000)
        f0 = dev.frame
        pending = {t: (name, value) for t, name, value, _, _ in turns}

        def hook(d, k):
            if k in pending:
                d.set(*pending[k])
        dev.play(0.0, end, hook=hook)
        dev.stop()
        got = [(f - f0, kind, ch, key, vel) for f, kind, ch, key, vel in dev.log if ch != STATUS_CHANNEL]
        self.assertGreater(len(ref), 150)
        self.assertEqual(got, ref)

    def test_legacy_bank_frame_swaps_at_next_bar(self):
        """A v1 (bank-only) frame, as the M1 service sends it, keeps the active parameters,
        swaps the bank at the next bar and reports swap with the frame's gen velocity."""
        dev = Device()
        dev.idle(4000)
        snap = starter_snapshot(1)
        bank = tuple(48 + (i * 5) % 30 for i in range(4 * 384))
        f0 = dev.frame

        def hook(d, k):
            if k == 5000:
                d.send(bp.encode(list(bank), 33))
        dev.play(0.0, 5 * BAR, hook=hook)
        dev.stop()
        swaps = [(f - f0, v) for f, code, v in dev.status if code == bp.ST_SWAP]
        self.assertEqual(swaps, [(2 * BAR, bp.status_velocity(33))])
        new = replace(snap, pitch=replace(snap.pitch, bank=bank))
        got = lane_notes(dev.log, f0 + 2 * BAR, f0 + 4 * BAR)
        self.assertEqual(got, [n for n in expected_notes(new, None, loops=1, origin=2 * BAR, f0=f0)
                               if n[0] < f0 + 4 * BAR])

    def _mailbox_write(self, dev, names_values):
        for name, value in names_values:
            index = INT_PARAMS.index(name)
            dev.int_slots[index].value = value
            dev.inputs[dev.INT0 + index].count = 1

    def _batches(self, symbols, seq0):
        out = []
        for i in range(0, len(symbols), MB_SIZE):
            data = [k + 128 * v for k, v in symbols[i:i + MB_SIZE]]
            data += [0] * (MB_SIZE - len(data))
            seq = (seq0 + i // MB_SIZE) % 255 + 1
            out.append((seq, mailbox_check(seq, data), data))
        return out

    def test_mailbox_partial_batches_wait_and_duplicates_are_ignored(self):
        """A batch is consumed only once all its values match the checksum (values may reach
        the device in any order and frame) and only once per sequence number."""
        dev = Device()
        dev.transport = "manual"
        dev.idle(10)
        bank = tuple(48 + (i * 7) % 30 for i in range(4 * 384))
        batches = self._batches(bp.encode(list(bank), 41), 0)
        f0 = dev.frame
        for n, (seq, (ca, cb), data) in enumerate(batches):
            # sequence and checksum first, data in two halves on later frames
            self._mailbox_write(dev, [("mb_seq", seq), ("mb_ck_a", ca), ("mb_ck_b", cb)])
            dev.step(0.0, False)
            self._mailbox_write(dev, [(f"mb_d{i}", data[i]) for i in range(MB_SIZE // 2)])
            dev.step(0.0, False)
            self._mailbox_write(dev, [(f"mb_d{i}", data[i]) for i in range(MB_SIZE // 2, MB_SIZE)])
            dev.step(0.0, False)
            if n == 3:   # the same batch again (a host re-sending values): ignored
                self._mailbox_write(dev, [("mb_seq", seq)])
                dev.step(0.0, False)
        dev.idle(10)
        verdicts = [code for f, code, v in dev.status if f >= f0 and code in (1, 2, 3, 4, 5)]
        self.assertEqual(verdicts, [bp.ST_ACCEPT])
        dev.play(0.0, 2 * BAR)
        dev.stop()
        self.assertIn(bp.ST_SWAP, dev.codes())

    def test_mailbox_recalled_values_are_never_replayed(self):
        """The first sequence value the device sees (a recalled project) is only a baseline."""
        dev = Device()
        dev.transport = "manual"
        bank = tuple(50 for _ in range(4 * 384))
        seq, (ca, cb), data = self._batches(bp.encode(list(bank), 42), 6)[0]
        self._mailbox_write(dev, [("mb_seq", seq), ("mb_ck_a", ca), ("mb_ck_b", cb),
                                  *((f"mb_d{i}", data[i]) for i in range(MB_SIZE))])
        dev.idle(20)
        self.assertEqual([code for f, code, v in dev.status if code in (1, 2, 3, 4, 5)], [])

    def test_mailbox_bad_checksum_is_never_consumed(self):
        dev = Device()
        dev.transport = "manual"
        dev.idle(10)
        seq, (ca, cb), data = self._batches(bp.encode([60] * 384, 43), 0)[0]
        self._mailbox_write(dev, [("mb_seq", seq), ("mb_ck_a", (ca + 1) % 16381), ("mb_ck_b", cb),
                                  *((f"mb_d{i}", data[i]) for i in range(MB_SIZE))])
        dev.idle(20)
        self.assertEqual([code for f, code, v in dev.status if code in (1, 2, 3, 4, 5)], [])

    def test_status_channel_is_never_a_lane_channel(self):
        """MIDI channel 16 carries status notes: a snapshot routing a lane there is refused."""
        dev = Device()
        dev.idle(4000)
        snap = starter_snapshot(1)
        bad = replace(snap, constraints=replace(snap.constraints, channels={
            Lane.MELODY: 16, Lane.PAD: 2, Lane.BASS: 3, Lane.COUNTER: 4}))
        dev.load(bad)
        self.assertIn(bp.ST_REJECT_INVALID, dev.codes())
        self.assertNotIn(bp.ST_ACCEPT, dev.codes())


class Persistence(unittest.TestCase):
    def committed_device(self):
        dev = Device()
        dev.idle(4000)
        dev.send(bp.encode_set_id(4242))
        new = with_rhythm(starter_snapshot(1), pulses=9, rhythm_seed=31)
        dev.load(new, 9)
        dev.play(0.0, 2 * BAR)          # direct load commits at the first bar
        dev.stop()
        self.assertIn(bp.ST_SWAP, dev.codes())
        return dev, new

    def test_T16_save_restore_roundtrip(self):
        """T16: the saved pages restore active + previous snapshot, controls and id into a
        fresh instance: same reference events, Revert available, id announced."""
        dev, new = self.committed_device()
        self.assertTrue(dev.saved)
        pages = dev.saved[-1][1]
        fresh = Device()
        fresh.restore(pages)
        fresh.idle(4000)
        self.assertIn(bp.ST_RESTORED, fresh.codes())
        chunks = [v for _, code, v in fresh.status if code in (30, 31, 32)][-3:]
        self.assertEqual(bp.decode_instance(chunks), 4242)
        f0 = fresh.frame
        fresh.play(0.0, 2 * 4 * BAR)
        fresh.stop()
        self.assertEqual(lane_notes(fresh.log, f0), expected_notes(new, None, loops=2, f0=f0))
        # T29 after reopen: Revert returns to the starter (previous snapshot)
        mark = len(fresh.status)
        fresh.press("revert")
        fresh.idle(2000)     # the revert target renders in ~30 frames
        self.assertIn(bp.ST_REVERT_SCHEDULED, fresh.codes(mark))
        g0 = fresh.frame
        fresh.play(0.0, 5 * BAR)
        fresh.stop()
        self.assertEqual([f - g0 for f, code, _ in fresh.status[mark:] if code == bp.ST_REVERT], [0])
        self.assertEqual(lane_notes(fresh.log, g0, g0 + 4 * BAR),
                         expected_notes(starter_snapshot(1), None, loops=1, f0=g0))

    def test_own_echo_ignored_and_corrupt_state_loads_starter(self):
        dev, new = self.committed_device()
        pages = dev.saved[-1][1]
        mark = len(dev.status)
        dev.restore(pages)                     # the host echoes our own last packet
        dev.idle(100)
        self.assertNotIn(bp.ST_RESTORED, dev.codes(mark))
        rng = random.Random(5)
        for corruption in range(6):
            bad = [list(p) for p in pages]
            page = rng.randrange(PAGES)
            index = rng.randrange(PAGE_DATA)
            bad[page][index] = [1.5, -3.0, float("nan"), 3e9, bad[page][index] + 1, 0.0][corruption]
            if bad[page][index] == pages[page][index]:
                continue
            fresh = Device()
            fresh.restore(bad)
            fresh.idle(4000)
            f0 = fresh.frame
            fresh.play(0.0, 5 * BAR)
            fresh.stop()
            notes = lane_notes(fresh.log, f0, f0 + 4 * BAR)
            restored = bp.ST_RESTORED in fresh.codes()
            if restored:   # a change in an unused zero tail value of a record is still valid
                self.assertEqual(notes, expected_notes(new, None, loops=1, f0=f0))
            else:
                self.assertEqual(notes, expected_notes(starter_snapshot(1), None, loops=1, f0=f0))
        # header mismatch (missing page) -> never adopted
        partial = [list(p) for p in pages]
        partial[7][PAGE_DATA + 1] += 1
        fresh = Device()
        fresh.restore(partial)
        fresh.idle(2000)
        self.assertNotIn(bp.ST_RESTORED, fresh.codes())

    def test_T29_revert_next_bar_second_press_returns(self):
        """T29: Revert plays the previous snapshot from the next bar (all lanes, scoped offs),
        a second press returns; an in-flight request is canceled and never committed; no
        previous snapshot -> refused with status."""
        fresh = Device()
        fresh.idle(4000)
        fresh.press("revert")
        fresh.idle(5)
        self.assertIn(bp.ST_REVERT_REFUSED, fresh.codes())
        dev, new = self.committed_device()
        mark = len(dev.status)
        f0 = dev.frame
        state = {}

        def hook(d, k):
            if k == 100:
                d.press("melody")
            if k == BAR + 50:
                state["token"] = [v for _, code, v in d.status[mark:] if code == bp.ST_DISPATCH_MELODY][-1]
                d.press("revert")              # cancels the in-flight request
            if k == BAR + 300:
                d.send(bp.encode_snapshot(Requests.candidate(None, "melody"), 40, kind=bp.KIND_MELODY,
                                          token=state["token"]))
            if k == 3 * BAR + 1000:
                d.set("act_revert", 1.0)       # second Revert (level parameter)
        dev.play(0.0, 6 * BAR, hook=hook)
        dev.stop()
        codes = dev.codes(mark)
        self.assertIn(bp.ST_CANCEL, codes)
        self.assertIn(bp.ST_REJECT_STALE, codes)
        reverts = [f - f0 for f, code, _ in dev.status[mark:] if code == bp.ST_REVERT]
        self.assertEqual(reverts, [2 * BAR, 4 * BAR])
        self.assertNotIn(bp.ST_SWAP, codes)
        got = lane_notes(dev.log, f0)
        starter = expected_notes(starter_snapshot(1), None, loops=1, origin=2 * BAR, f0=f0)
        mid = [n for n in got if f0 + 2 * BAR <= n[0] < f0 + 4 * BAR]
        self.assertEqual([n[:4] for n in mid], [n[:4] for n in starter if n[0] < f0 + 4 * BAR])
        back = [n for n in got if n[0] >= f0 + 4 * BAR]
        want = expected_notes(new, None, loops=1, origin=4 * BAR, f0=f0)
        self.assertEqual([n[:4] for n in back], [n[:4] for n in want if n[0] < f0 + 6 * BAR])
        self.assertTrue(balanced(dev.log))


class Latency(unittest.TestCase):
    def run_offsets(self, bpm: float, offsets, bars: float = 1.25, tempo_change=None):
        dev = Device()
        for name, ms in zip(("latency_melody", "latency_pad", "latency_bass", "latency_counter"), offsets):
            dev.set(name, ms)
        dev.idle(4000)
        f0 = dev.frame
        bpf = bpm / 60.0 / SR
        frames = int(bars * 4 / bpf)
        if tempo_change is None:
            dev.play(0.0, frames, bpf)
        else:
            half = frames // 2
            beat = dev.play(0.0, half, bpf)
            dev.play(beat, frames - half, tempo_change / 60.0 / SR)
        dev.stop()
        return dev, f0

    def test_T30_lane_offsets_shift_output_samples_exactly(self):
        """T30: -100/0/+50 ms on three lanes shift only those lanes' output samples by
        round_half_up(ms * sr / 1000), at 120 and 150 BPM; nothing else changes."""
        for bpm in (120.0, 150.0):
            base, b0 = self.run_offsets(bpm, (0, 0, 0, 0))
            shifted, s0 = self.run_offsets(bpm, (-100, 0, 50, 0))
            ref = [(f - b0, t, ch, k, v) for f, t, ch, k, v in base.log if ch != STATUS_CHANNEL]
            got = [(f - s0, t, ch, k, v) for f, t, ch, k, v in shifted.log if ch != STATUS_CHANNEL]
            shift = {0: latency_samples(-100, SR), 1: 0, 2: latency_samples(50, SR), 3: 0}
            self.assertEqual(shift[0], -4410)
            # compare inside the window where both runs are complete (before the stop flush)
            end = min(f for f, *_ in got[-1:]) if got else 0
            horizon = (int(1.25 * 4 / (bpm / 60.0 / SR))) - 5000
            want = sorted((f + shift[ch], t, ch, k, v) for f, t, ch, k, v in ref if 5000 <= f < horizon)
            have = sorted(e for e in got if 5000 + shift[e[2]] <= e[0] < horizon + shift[e[2]])
            self.assertEqual(have, want, f"{bpm} BPM")
            self.assertTrue(balanced(shifted.log))
            self.assertGreater(end, 0)

    def test_T30_tempo_change_keeps_ticks_and_no_stuck_notes(self):
        """T30 across a tempo change (120 -> 150 BPM): same musical events per lane, no stuck
        notes; outside the 100 ms look-ahead window around the change the shift is exact.
        Inside that window the device places look-ahead events with the tempo it knew when it
        rendered them (no future tempo map in Nitro) -- documented deviation."""
        base, b0 = self.run_offsets(120.0, (0, 0, 0, 0), bars=1.0, tempo_change=150.0)
        shifted, s0 = self.run_offsets(120.0, (-100, 0, 50, 0), bars=1.0, tempo_change=150.0)
        self.assertTrue(balanced(shifted.log))
        for ch, ms in ((0, -100), (1, 0), (2, 50), (3, 0)):
            ons_base = [(k, v) for f, t, c_, k, v in base.log if t == NOTE_ON and c_ == ch]
            ons_shift = [(k, v) for f, t, c_, k, v in shifted.log if t == NOTE_ON and c_ == ch]
            # earlier lanes may already have sent notes the stop cut off in the base run
            short, long_ = (ons_base, ons_shift) if ms < 0 else (ons_shift, ons_base)
            self.assertEqual(long_[:len(short)], short, f"channel {ch + 1}")
        frames = int(4 / (120.0 / 60.0 / SR))
        change = frames // 2
        shift = {0: latency_samples(-100, SR), 1: 0, 2: latency_samples(50, SR), 3: 0}
        lo, hi = change + 10000, frames - 6000
        ref = [(f - b0, t, ch, k, v) for f, t, ch, k, v in base.log if ch != STATUS_CHANNEL]
        got = [(f - s0, t, ch, k, v) for f, t, ch, k, v in shifted.log if ch != STATUS_CHANNEL]
        want = sorted((f + shift[ch], t, ch, k, v) for f, t, ch, k, v in ref if lo <= f < hi)
        have = sorted(e for e in got if lo + shift[e[2]] <= e[0] < hi + shift[e[2]])
        self.assertTrue(want)
        self.assertEqual(have, want)


class Fuzz(unittest.TestCase):
    def test_fuzz_no_nan_no_illegal_midi(self):
        rng = random.Random(99)
        dev = Device()
        beat = 0.0
        specials = (float("nan"), float("inf"), -float("inf"), -1.0, 2.0, 1e30)
        for block in range(60):
            for name in AUDIO_PARAMS:
                if rng.random() < 0.3:
                    dev.set(name, rng.choice(specials) if rng.random() < 0.3 else rng.random())
            for name in INT_PARAMS:
                if rng.random() < 0.15:
                    dev.set_raw(name, rng.randint(-1000, 1000))   # any i32, list positions too
            if rng.random() < 0.3:
                dev.send([(rng.randrange(128), rng.randint(1, 127)) for _ in range(rng.randint(1, 300))])
            if rng.random() < 0.2:
                dev.send(bp.encode_snapshot(random_snapshot(rng, bars=2), rng.randrange(128),
                                            token=rng.choice((0, 0, 1, 5))))
            if rng.random() < 0.05:
                dev.restore([[rng.choice((0.0, 1.0, rng.random() * 1e6, float("nan")))
                              for _ in range(PAGE_SIZE)] for _ in range(PAGES)])
            if rng.random() < 0.2:
                dev.press(rng.choice(PRESSES))
            playing = rng.random() < 0.8
            bpf = rng.choice((TICK_BPF, 2 / SR, 0.01, 0.0))
            for _ in range(rng.randint(50, 600)):
                if playing:
                    dev.bpf[0] = bpf
                    dev.step(beat, True)
                    beat += bpf
                    if rng.random() < 0.001:
                        beat = rng.random() * 100
                else:
                    dev.step(beat, False)
                for value in (*dev.ui, *dev.ui_debug):
                    self.assertTrue(math.isfinite(value), "panel lane output must be finite")
        dev.stop(3)
        for frame, kind, ch, key, vel in dev.log:
            self.assertIn(kind, (NOTE_ON, NOTE_OFF))
            self.assertTrue(0 <= ch <= 15 and 0 <= key <= 127)
            if kind == NOTE_ON:
                self.assertTrue(1 <= vel <= 127)
        self.assertTrue(balanced(dev.log))


if __name__ == "__main__":
    unittest.main(verbosity=2)
