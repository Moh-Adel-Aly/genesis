"""Offline DSP test of the GENESIS Grid module: run the exact Bitwig 6.1.7 compiler's LLVM IR.

GENESIS-authored. Label: **simulated** (not host). Spec tests: §7.4 Spike C
"no gate retrigger from a held pitch change" and "confirm channel routing"
(T13 channel part, notes-in model), §4.5 parity with the reference engine.

Bitwig's own Nitro front end produces the IR of genesis_grid.nitro (upstream
tests/grid_dsp_support.py: NitroSemanticProbe, 44.1 kHz, block size 1,
monophonic; the polyphonic build is compiled too) and llvmlite JIT-executes
it. Grid jacks use the f32<2>[4] ABI (four stereo Grid frames per engine
frame) that upstream's Audio Buffer test exercises. The Phase jack is driven
with f32 ramps over the four-bar phrase, as a Grid phase signal would be.

Parity reference: core/genesis_core (render, master_ticks, starter_snapshot)
of this repository (GENESIS_REPO_ROOT, else ../../.. of this file).

Not exercised: Bitwig's Grid scheduling and gate threshold, the native
Transport / Transport Playing modules feeding Phase / Play, Poly Grid voice
allocation, and native Note In channel filtering (the notes-in path is
checked against a model of it).

Run inside the builder working copy (GENESIS_BUILDER_ROOT, else ../.. of this
file). With BITWIG_PREFLIGHT_LLVM_DIR set (upstream gate), the seed-1 IR comes
from the gate; seed variants are always compiled here.
"""
from __future__ import annotations

import ctypes as c
import os
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GENESIS_BUILDER_ROOT") or HERE.parents[1]).resolve()
REPO = Path(os.environ.get("GENESIS_REPO_ROOT") or HERE.parents[2]).resolve()
SOURCE = Path(os.environ.get("GENESIS_GRID_SOURCE") or HERE / "genesis_grid.nitro").resolve()
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(REPO / "core"))
import grid_dsp_support  # noqa: E402  (external builder helper)
from grid_dsp_support import aligned, grid_ir  # noqa: E402
from genesis_core.render import EffectiveControls, master_ticks, render  # noqa: E402
from genesis_core.starter import starter_snapshot  # noqa: E402
from genesis_core.types import DEFAULT_CHANNELS, Lane  # noqa: E402

SR = 44100
PHRASE = 15360
SUB = 4
UNPATCHED = -16777216.0
LANE_ORDER = (None, Lane.MELODY, Lane.PAD, Lane.BASS, Lane.COUNTER)  # Lane control 0..4
REALTIME_STEP = 2.0 / SR * 960.0 / SUB  # ticks per Grid frame at 120 BPM, 44.1 kHz
FAST_STEP = 0.37  # ticks per Grid frame for the long parity sweeps (not a multiple of 10 or 40)
SEED_LINE = "   const i32 SEED = 1;"


class AudioIn(c.Structure):
    _fields_ = [("phase", c.c_void_p), ("play", c.c_void_p), ("lane", c.c_void_p),
                ("signal", c.c_void_p), ("density", c.c_void_p)]


ENGINES: dict = {}


def engine(seed: int = 1, polyphonic: bool = False):
    """JIT of the shipped source; other seeds compile a copy with only SEED changed
    (test variants: seed 1 has no counter onsets at the default density)."""
    key = (seed, polyphonic)
    if key not in ENGINES:
        import llvmlite.binding as llvm
        llvm.initialize_native_target()
        llvm.initialize_native_asmprinter()
        if seed == 1:
            (ir,) = grid_ir(SOURCE, sample_rate=SR, polyphonic=polyphonic)
        else:
            text = SOURCE.read_text(encoding="utf-8")
            assert text.count(SEED_LINE) == 1
            saved = grid_dsp_support.PREFLIGHT_LLVM_DIR, grid_dsp_support.PREFLIGHT_POLY_LLVM_DIR
            grid_dsp_support.PREFLIGHT_LLVM_DIR = grid_dsp_support.PREFLIGHT_POLY_LLVM_DIR = None
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    variant = Path(tmp) / "genesis_grid.nitro"
                    variant.write_text(text.replace(SEED_LINE, f"   const i32 SEED = {seed};"), encoding="utf-8")
                    (ir,) = grid_ir(variant, sample_rate=SR, polyphonic=polyphonic)
            finally:
                grid_dsp_support.PREFLIGHT_LLVM_DIR, grid_dsp_support.PREFLIGHT_POLY_LLVM_DIR = saved
        module = llvm.parse_assembly(ir)
        module.verify()
        machine = llvm.Target.from_default_triple().create_target_machine()
        jit = llvm.create_mcjit_compiler(module, machine)
        jit.finalize_object()
        ENGINES[key] = (jit, module)
    return ENGINES[key][0]


class Core:
    """One module instance (one Lane/Signal selection), one engine frame per call."""

    def __init__(self, lane: int, signal: int, density: float = 0.4375, seed: int = 1,
                 polyphonic: bool = False):
        jit = engine(seed, polyphonic)

        def entry(name, result, *args):
            address = jit.get_function_address(f"__NCgenesis_grid_{name}")
            if not address:
                raise AssertionError(f"missing entry {name}")
            return c.CFUNCTYPE(result, *args)(address)

        p = c.c_void_p
        self.state = aligned(c.c_uint8 * entry("sizeof", c.c_uint64)())
        shared = None
        if jit.get_function_address("__NCgenesis_grid_mono_sizeof"):
            shared = aligned(c.c_uint8 * entry("mono_sizeof", c.c_uint64)())
            entry("mono_ctor", None, p)(shared)
        self.shared = shared
        entry("ctor", None, p, p, p)(self.state, shared, None)
        self._process = entry("process", c.c_int32, p, p, c.c_uint64, p, p, p, p)
        self.phase = aligned(c.c_float * (2 * SUB))
        self.play = aligned(c.c_float * (2 * SUB))
        self.controls = [aligned(c.c_float * 1) for _ in range(3)]
        for box, value in zip(self.controls, (lane, signal, density)):
            box[0] = float(value)
        self.out = aligned(c.c_float * (2 * SUB))
        self.audio_in = aligned(AudioIn)
        self.audio_in.phase, self.audio_in.play = c.addressof(self.phase), c.addressof(self.play)
        self.audio_in.lane, self.audio_in.signal, self.audio_in.density = (c.addressof(b) for b in self.controls)
        self.audio_out = aligned(c.c_void_p * 1)
        self.audio_out[0] = c.addressof(self.out)
        self.flags = aligned(c.c_uint64)
        self.dummy = aligned(c.c_uint8 * 64)

    def frame(self, phases, plays):
        for k in range(SUB):
            self.phase[2 * k] = self.phase[2 * k + 1] = phases[k]
            self.play[2 * k] = self.play[2 * k + 1] = plays[k]
        self._process(self.state, c.addressof(self.audio_in), 0, c.addressof(self.audio_out),
                      c.addressof(self.flags), c.addressof(self.dummy), c.addressof(self.dummy))
        values = [self.out[2 * k] for k in range(SUB)]
        assert values == [self.out[2 * k + 1] for k in range(SUB)], "left and right differ"
        return values


class Module:
    """Pitch, Gate and Velocity/Phase instances of one lane run in lockstep."""

    def __init__(self, lane: int, density: float = 0.4375, seed: int = 1, polyphonic: bool = False):
        self.cores = [Core(lane, signal, density, seed, polyphonic) for signal in range(3)]

    def run(self, start_tick: float, count: int, step: float, *, play: float = 1.0, patched: bool = True):
        """count Grid frames from start_tick (absolute ticks, may exceed one phrase).
        Returns rows (tick as the DSP sees it, pitch, gate, velocity-or-phase)."""
        rows = []
        n = (count + SUB - 1) // SUB
        for f in range(n):
            ticks, phases = [], []
            for k in range(SUB):
                t = start_tick + (f * SUB + k) * step
                loops, local = divmod(t, PHRASE)
                ph = float(c.c_float(local / PHRASE).value)
                if ph >= 1.0:  # f32 rounding at the very end of the phrase
                    ph = 0.0
                    loops += 1
                phases.append(ph if patched else UNPATCHED)
                ticks.append(loops * PHRASE + ph * PHRASE)
            outs = [core.frame(phases, [play] * SUB) for core in self.cores]
            rows.extend((ticks[k], outs[0][k], outs[1][k], outs[2][k]) for k in range(SUB))
        return rows[:count]


def grid_pitch(midi: int) -> float:
    return float(c.c_float((midi - 60) / 120.0).value)


def f32(x: float) -> float:
    return float(c.c_float(x).value)


def edges(rows):
    rise, fall = [], []
    prev = 0.0
    for i, (_, _, g, _) in enumerate(rows):
        if g >= 0.5 and prev < 0.5:
            rise.append(i)
        if g < 0.5 and prev >= 0.5:
            fall.append(i)
        prev = g
    return rise, fall


def first_at_or_after(rows, tick):
    """Index of the first row whose (DSP-visible) tick is >= tick."""
    step = (rows[-1][0] - rows[0][0]) / max(1, len(rows) - 1)
    i = min(len(rows) - 1, max(0, int((tick - rows[0][0]) / step) - 3))
    while i > 0 and rows[i - 1][0] >= tick:
        i -= 1
    while i < len(rows) and rows[i][0] < tick:
        i += 1
    return i


SNAPSHOT = starter_snapshot(seed=1)
EVENTS = render(SNAPSHOT)
MASTER = master_ticks(SNAPSHOT)
# (seed, density): shipped default first; the others add counter onsets, other pulse counts and
# (seeds 5, 6) cases where the bass/pad low-register-second guard changes the reference pitches.
PARITY_CONFIGS = ((1, 0.4375), (1, 0.5), (2, 0.4375), (2, 0.625), (3, 0.4375), (3, 1.0), (5, 0.75), (6, 0.4375))


def reference(seed=1, density=0.4375):
    snapshot = starter_snapshot(seed=seed)
    controls = EffectiveControls(density=density)
    return render(snapshot, controls), master_ticks(snapshot, controls)


def expected_lane(lane: Lane, events=None):
    return [e for e in (EVENTS if events is None else events) if e.lane is lane]


def expected_master(master=None):
    master = MASTER if master is None else master
    out = []
    for j, t in enumerate(master):
        nxt = master[j + 1] if j + 1 < len(master) else PHRASE
        out.append((t, max(10, min(168, nxt - t, PHRASE - t))))
    return out


RUNS: dict = {}


def phrase_run(lane: int, seed: int = 1, density: float = 0.4375, step: float = FAST_STEP):
    """One full phrase from tick 0 plus 600 ticks of the next loop."""
    key = (lane, seed, density, step)
    if key not in RUNS:
        RUNS[key] = Module(lane, density, seed).run(0.0, int((PHRASE + 600) / step), step)
    return RUNS[key]


def in_phrase(rows):
    return [r for r in rows if r[0] < PHRASE]


class GenesisGridTests(unittest.TestCase):
    def test_reference_engine_sanity(self):
        for lane in (Lane.MELODY, Lane.PAD, Lane.BASS):
            self.assertGreater(len(expected_lane(lane)), 0, lane)
        self.assertEqual(expected_lane(Lane.COUNTER), [], "seed 1 at 7/16 has no counter onsets (see PARITY_CONFIGS)")
        self.assertEqual(len(MASTER), 28)  # 7 of 16 steps, four bars

    def test_polyphonic_build_runs_identically(self):
        """Grid modules are compiled polyphonic too (upstream gate); a voice instance plays the same."""
        mono = Module(3).run(0.0, 4000, FAST_STEP)
        poly = Module(3, polyphonic=True).run(0.0, 4000, FAST_STEP)
        self.assertEqual(mono, poly)

    def test_shared_pitch_matches_reference_bank(self):
        for seed in (1, 2, 3):
            rows = phrase_run(0, seed)
            bank = starter_snapshot(seed=seed).pitch.bank
            for cell in range(len(bank)):
                self.assertEqual(rows[first_at_or_after(rows, cell * 10 + 5)][1], grid_pitch(bank[cell]),
                                 f"seed {seed} cell {cell}")

    def test_phase_output_is_phrase_position(self):
        rows = phrase_run(0)
        for i in range(0, len(rows), 997):
            tick, _, _, phase = rows[i]
            self.assertAlmostEqual(phase, (tick % PHRASE) / PHRASE, places=6)

    def check_gate_parity(self, rows, expected, label):
        rows = in_phrase(rows)
        rise, fall = edges(rows)
        self.assertEqual(len(rise), len(expected), f"{label}: one rising edge per reference onset")
        starts = {t for t, _ in expected}
        for (t, dur), r in zip(expected, rise):
            want = first_at_or_after(rows, t)
            # A previous note clipped to this onset keeps the gate high up to it:
            # the onset frame is then the one-frame dip and the rise follows.
            legato = want > 0 and rows[want - 1][2] >= 0.5
            self.assertEqual(r, want + 1 if legato else want, f"{label}: onset at tick {t}")
            end = first_at_or_after(rows, t + dur)
            self.assertGreaterEqual(rows[end - 1][2], 0.5, f"{label}: held until tick {t + dur}")
            if end < len(rows) and t + dur not in starts:
                self.assertLess(rows[end][2], 0.5, f"{label}: released at tick {t + dur}")

    def test_master_gate_timing_parity(self):
        for seed, density in PARITY_CONFIGS:
            with self.subTest(seed=seed, density=density):
                _, master = reference(seed, density)
                self.check_gate_parity(phrase_run(0, seed, density), expected_master(master), "master")

    def test_master_gate_timing_parity_at_audio_rate(self):
        """First bar at the real 120 BPM / 44.1 kHz Grid rate (4 frames per sample)."""
        rows = Module(0).run(0.0, int(3840 / REALTIME_STEP), REALTIME_STEP)
        expected = [(t, d) for t, d in expected_master() if t + d <= 3840 - 1]
        rise, _ = edges(rows)
        self.assertGreaterEqual(len(rise), len(expected))
        for (t, d), r in zip(expected, rise):
            self.assertEqual(r, first_at_or_after(rows, t))
            self.assertLess(rows[first_at_or_after(rows, t + d)][2], 0.5)
            self.assertGreaterEqual(rows[first_at_or_after(rows, t + d) - 1][2], 0.5)

    def test_lane_gate_pitch_velocity_parity(self):
        counter_notes = 0
        for (seed, density), lane_index in ((cfg, i) for cfg in PARITY_CONFIGS for i in range(1, 5)):
            lane = LANE_ORDER[lane_index]
            rows = phrase_run(lane_index, seed, density)
            events = expected_lane(lane, reference(seed, density)[0])
            counter_notes += len(events) if lane is Lane.COUNTER else 0
            with self.subTest(lane=lane.value, seed=seed, density=density):
                self.check_gate_parity(rows, [(e.tick, e.duration) for e in events], lane.value)
                body = in_phrase(rows)
                rise, _ = edges(body)
                for e, r in zip(events, rise):
                    self.assertEqual(body[r][1], grid_pitch(e.pitch), f"pitch at {e.tick}")
                    self.assertEqual(body[r][3], f32(e.velocity / 127.0), f"velocity at {e.tick}")
                for i in range(1, len(body)):
                    if body[i][2] >= 0.5 and body[i - 1][2] >= 0.5:
                        self.assertEqual(body[i][1], body[i - 1][1], "lane pitch constant inside a gate")
                        self.assertEqual(body[i][3], body[i - 1][3], "velocity constant inside a gate")
        self.assertGreaterEqual(counter_notes, 5, "counter parity is not vacuous")

    def test_held_pitch_change_does_not_retrigger_gate(self):
        """Spec §7.4: shared Pitch changes inside a held master Gate; the Gate stays high."""
        for step in (FAST_STEP, REALTIME_STEP):
            rows = phrase_run(0) if step == FAST_STEP else Module(0).run(0.0, int(3840 / step), step)
            rows = in_phrase(rows)
            inside = [i for i in range(1, len(rows))
                      if rows[i][1] != rows[i - 1][1] and rows[i][2] >= 0.5 and rows[i - 1][2] >= 0.5]
            self.assertGreater(len(inside), 3, "the bank changes pitch inside master gates")
            rise, fall = edges(rows)
            expected = [t for t in MASTER if t <= rows[-1][0]]
            self.assertEqual(len(rise), len(expected), "no extra gate edge from pitch changes")
            for i in inside:
                self.assertTrue(any(r <= i < f for r, f in zip(rise, fall + [len(rows)])))

    def test_clipped_note_retriggers_with_one_grid_frame_dip(self):
        found = 0
        for (seed, density), lane_index in ((cfg, i) for cfg in PARITY_CONFIGS for i in range(1, 5)):
            events = expected_lane(LANE_ORDER[lane_index], reference(seed, density)[0])
            rows = phrase_run(lane_index, seed, density)
            for a, b in zip(events, events[1:]):
                if a.tick + a.duration == b.tick:
                    i = first_at_or_after(rows, b.tick)
                    self.assertGreaterEqual(rows[i - 1][2], 0.5)
                    self.assertLess(rows[i][2], 0.5, "one-frame dip at the onset")
                    self.assertGreaterEqual(rows[i + 1][2], 0.5)
                    self.assertEqual(rows[i][1], grid_pitch(b.pitch), "new pitch during the dip")
                    found += 1
        self.assertGreater(found, 0, "the parity configs contain clipped (legato) lane notes")

    def test_start_mid_note_waits_for_next_onset(self):
        (t0, dur), (t1, _) = expected_master()[:2]
        rows = Module(0).run(t0 + dur / 2, int((t1 - t0) / FAST_STEP) + 100, FAST_STEP)
        first_high = next(i for i, r in enumerate(rows) if r[2] >= 0.5)
        self.assertGreaterEqual(rows[first_high][0], t1, "no gate before the next onset")
        self.assertEqual(first_high, first_at_or_after(rows, t1))

    def test_start_exactly_on_onset_fires(self):
        t1 = MASTER[1]
        rows = Module(0).run(t1, 10, FAST_STEP)
        self.assertGreaterEqual(rows[0][2], 0.5)

    def test_play_low_or_unpatched_phase_releases(self):
        m = Module(1)
        rows = m.run(0.0, 20, FAST_STEP)
        self.assertGreaterEqual(rows[-1][2], 0.5)
        stopped = m.run(20 * FAST_STEP, 20, FAST_STEP, play=0.0)
        self.assertTrue(all(r[2] == 0.0 for r in stopped), "Play low drops the gate at once")
        resumed = m.run(40 * FAST_STEP, 20, FAST_STEP)
        self.assertTrue(all(r[2] == 0.0 for r in resumed), "resuming inside the note does not re-fire it")
        m2 = Module(1)
        m2.run(0.0, 20, FAST_STEP)
        self.assertTrue(all(r[2] == 0.0 for r in m2.run(20 * FAST_STEP, 20, FAST_STEP, patched=False)))

    def test_density_zero_stops_gates_but_pitch_and_phase_run(self):
        rows = Module(0, density=0.0).run(0.0, 20000, FAST_STEP)
        self.assertTrue(all(r[2] == 0.0 for r in rows))
        self.assertGreater(len({r[1] for r in rows}), 1)
        self.assertGreater(rows[-1][3], rows[0][3])
        for lane_index in range(1, 5):
            self.assertTrue(all(r[2] == 0.0 for r in Module(lane_index, density=0.0).run(0.0, 8000, FAST_STEP)))

    def test_phrase_loop_wrap_fires_onset_at_tick_zero(self):
        rows = phrase_run(1)
        events = expected_lane(Lane.MELODY)
        self.assertEqual(events[0].tick, 0)
        i = first_at_or_after(rows, PHRASE)
        self.assertLess(rows[i - 1][2], 0.5)
        self.assertGreaterEqual(rows[i][2], 0.5, "the wrap to the next loop is continuous: onset 0 fires")

    def test_backward_jump_is_a_jump(self):
        """A transport loop back inside the phrase (not a wrap) re-anchors: an onset at the target
        fires, a mid-note target waits for the next onset."""
        m = Module(1)
        before = m.run(0.0, int(3000 / FAST_STEP), FAST_STEP)
        self.assertGreaterEqual(before[-1][2], 0.5, "a melody note is held when the jump happens")
        rows = m.run(float(MASTER[1]), 5, FAST_STEP)
        # Jumping onto an onset while a gate is high is a retrigger: one low Grid frame, then high.
        self.assertEqual([r[2] for r in rows[:2]], [0.0, 1.0])
        m.run(float(MASTER[1]) + 5 * FAST_STEP, int(1000 / FAST_STEP), FAST_STEP)
        rows = m.run(float(MASTER[1]) + 50, 5, FAST_STEP)
        self.assertTrue(all(r[2] == 0.0 for r in rows))

    def test_notes_in_channel_routing_model(self):
        """Notes-in path (spec §7.4 fallback): the GENESIS Note FX sends lane n on MIDI channel n
        (DEFAULT_CHANNELS); a channel-filtered Grid Note In per lane must see exactly that lane, and
        its note-on pitch/velocity sequence equals this module's Lane n signals. Model only: Bitwig's
        Note In module is not executed here."""
        self.assertEqual({lane: DEFAULT_CHANNELS[lane] for lane in Lane},
                         {LANE_ORDER[i]: i for i in range(1, 5)},
                         "Lane control n == MIDI channel n")
        for seed, density in PARITY_CONFIGS:
            events, _ = reference(seed, density)
            for channel in range(1, 5):
                lane = LANE_ORDER[channel]
                filtered = [e for e in events if e.channel == channel]
                with self.subTest(seed=seed, density=density, channel=channel):
                    self.assertEqual(filtered, expected_lane(lane, events), "channel carries only its lane")
                    body = in_phrase(phrase_run(channel, seed, density))
                    rise, _ = edges(body)
                    self.assertEqual([(body[r][1], body[r][3]) for r in rise],
                                     [(grid_pitch(e.pitch), f32(e.velocity / 127.0)) for e in filtered])
        self.assertEqual({e.channel for e in reference(2, 0.4375)[0]}, {1, 2, 3, 4})


if __name__ == "__main__":
    unittest.main(verbosity=2)
