# GENESIS Grid — M5 Grid extensibility (spec §7.4, §9 M5)

Status (2026-12-10): the **GENESIS Grid** module (`.bwmodule`, revision 1) builds and
passes upstream's offline Grid module gate, Bitwig 6.1.7's `NitroFile` reader, and
16/16 simulated DSP tests. **It has not been tested in Bitwig.** All host behaviour
below is **BLOCKED** until the manual run in §6.

## 1. What the external builder supports (evidence)

Builder: `polarity/bitwig-devices@9a0748c` (local external tool, ADR 0001 amendment;
nothing copied into this repo). Paths are relative to that tree.

| Question | Answer | Evidence |
|---|---|---|
| Grid modules supported? | **Yes**, as a third surface next to devices and modulators. | `schemas/bitwig-project.schema.json:11` (`"surface": ["device", "modulator", "grid-module"]`); `grid-modules/` holds Audio Buffer, Sonogram, Vectorscope; `docs/development.md:3` |
| Host-proven? | Upstream Audio Buffer: "Revision 4 passed monophonic FX Grid registration, insertion, …" in Bitwig through Patchbay (upstream claim, not ours). | `grid-modules/audio-buffer/README.md:3-6` |
| Packaging | `.bwmodule` document, metadata type `application/bitwig-module`, root `generic_module` (class 1904), `device_id = module:<uuid>`. Patchbay's Nitro Devices framework registers `.bwdevice/.bwmodulator/.bwmodule` files. | `grid-modules/audio-buffer/build.py:29,157,208`; `scripts/modulator_preflight.py:38-42`; `docs/patchbay-launcher.md:95`; host-matrix §3 |
| Signal jacks | Input jack = `audio_destination_atom` (2002), output jack = `audio_source_atom` (2000), both "channel_count 6" with a `preset_identifier`, wired to Nitro `audio_inport/outport f32<2>[4]` = four stereo Grid frames per engine frame (Grid runs at 4× sample rate). Control jacks read the left lane. An unpatched input jack delivers its `default_value`. | `devices/common/grid_module.py:48-59`; `devices/common/hybrid_controls.py:125-132` ("Grid audio port … must use f32<2>[4]"); `grid-modules/audio-buffer/audio_buffer.nitro:3-14`; Audio Buffer README "Control jacks use the left lane" |
| Controls | Decimal (`decimal_value_atom` 289 → scalar `audio_inport f32`) and boolean (87 → `value_inport bool`). No choice/integer control in any Grid module. | `devices/common/grid_module.py:62-83`; `scripts/modulator_preflight.py:351` |
| Output count | **Exactly one Grid output jack**, reading the first output of a core; every upstream Grid module has one. | `scripts/modulator_preflight.py:355-356` ("Expected one Grid audio output …"), `:420-426` |
| Transport / notes in a module | **None.** No upstream Grid module uses `transport_component`, and the gate only allows jacks, controls, cores, last-voice adapters and drawings at the root. The Grid ABI has no `NoteEvent` port (`compiled_ports(grid_abi=True)` maps audio/value ports only). | `scripts/modulator_preflight.py:350-356`; `devices/common/hybrid_controls.py:110-160`; `grep transport_component grid-modules` → nothing |
| Pitch/gate/phase "port types" | There are none: pitch, gate, velocity and phase are plain Grid signals on the same jack type. Conventions come from Bitwig's guide: pitch = `(MIDI − 60)/120` (Note Out: "C-2 (`-0.5`) and G8 (`+0.558`)"; Keytrack "C3 is a 'zero' signal"); a "high-logic signal" at Gate In; velocity ≥ 0. No numeric gate threshold is documented. | bitwig.com/userguide/latest/grid_modules (Note Out, Pitch Shift), fetched 2026-12-10 |
| Native Note In | "Provides gate, expressions, and channel of every incoming note"; a channel setting 1–16 makes it "only respond to active notes from the selected channel". | same page (Note In) |

Consequences for the spec's adapter ("common phrase phase, shared Pitch, master Gate,
per-lane pitch/gate/velocity"):

- A module cannot read the host transport → the clock enters as a **Phase jack**
  (spec: external phase inputs only "after verifying … phase semantics" → host check).
- A module cannot read notes → the **notes-in mode cannot be inside the module**.
  The shared-engine path is native: GENESIS Note FX → Note Grid → one **Note In per
  lane with channel filter 1–4**. Our DSP tests check the module's lane signals
  against a model of that path (§4).
- One output per module → one module type with **Lane** and **Signal** selectors;
  the full set (3 master + 12 lane signals) is up to 15 instances.

## 2. Files

| Path | Purpose |
|---|---|
| `host/nitro/genesis-grid/genesis_grid.nitro` | DSP: Nitro port of the reference engine (PCG32 bank, master Euclid, derived gates, durations/velocities, pitch rules) + phase-driven gate/pitch/velocity runtime |
| `host/nitro/genesis-grid/build.py` | Document builder (imports the builder's `devices/common/grid_module.py` helpers at build time) |
| `host/nitro/genesis-grid/bitwig-project.json` | Manifest: UUID `f1aa5a35-16e8-4260-b979-10fad2d25ebb`, surface `grid-module`, category `Data`, preflight profile `source-document`, `dspTest` |
| `host/nitro/genesis-grid/test_dsp.py` | **Simulated** DSP tests on the exact 6.1.7 compiler's IR (also staged as `<builder>/tests/test_genesis_grid.py`, where the upstream gate runs it) |
| `host/nitro/genesis-grid/reader_check.py` | Bitwig 6.1.7 `NitroFile` reader on the embedded payload |
| `host/nitro/build-genesis-grid.ps1` | End-to-end build; output to scratch, never installs unless `-Install` |

## 3. Module contract

| Item | Value |
|---|---|
| Name / creator / category | `GENESIS Grid` / `GENESIS` / `Data` |
| Inputs | **Phase** jack (`PHASE`, unpatched = −16777216 → stopped): 0..1 ramp over the four-bar phrase (15,360 ticks @ 960 PPQ). **Play** jack (`PLAY`, unpatched = 1): ≥ 0.5 = playing. |
| Controls | **Lane** `grid.lane` 0..4 (0 Master, 1 Melody, 2 Pad, 3 Bass, 4 Counter = MIDI channel order 1–4 of the Note FX), **Signal** `grid.signal` 0..2 (0 Pitch, 1 Gate, 2 Velocity; Master 2 = Phase), **Density** `rhythm.density` 0..1 (default 0.4375 = 7/16). Decimal knobs, values rounded in DSP. |
| Output | **Out** jack (`OUT`), same value on L and R. |
| Master | Pitch = shared bank pitch at the current tick (changes every 10 ticks, also inside a gate). Gate = master onsets, `min(round(0.7 × 240), next onset − t, phrase end − t)` = 168 ticks max. Phase = the input phase. |
| Lanes | Gate from the reference onsets/durations; Pitch `(MIDI−60)/120` and Velocity `v/127` of the latest onset, held behind the gate. |
| Engine | `starter_snapshot(seed=1)`: C natural minor, 4 bars, 16 steps of 1/16, rotation 0, templates/activities of `core/genesis_core/starter.py`. Tables are built on the first frame and when Density changes (bounded work, no allocation). |
| Gate semantics | Rises only when the phase crosses an onset (or starts/jumps to < 0.5 tick after one); starting mid-note waits for the next onset; a pitch change never touches the gate; a new onset while the same lane's gate is still high (note clipped to the next onset, or a jump onto an onset) gives **one low Grid frame** then high; Play low / Phase unpatched drops the gate in the same frame. A phase step from > 0.99 to < 0.01 is the phrase loop; any other backward step or a forward step > 0.01 is a jump. |
| Core | One Nitro core, `is_polyphonic = true` like Audio Buffer's main core (every Poly Grid voice computes the same deterministic signal). |

## 4. Offline results (2026-12-10)

`.\host\nitro\build-genesis-grid.ps1` (builder working copy
`<scratch>\genesis-grid-work\bitwig-devices`, venv `<scratch>\builder-venv`):

| Check | Result |
|---|---|
| Simulated DSP tests (`test_dsp.py`) | **16/16 pass** |
| Upstream Grid module gate (`scripts/modulator_preflight.py`, source-document) | **PASS (ready-for-controlled-host-test)**: source lint 0 findings; exact-version semantic analysis + LLVM IR (mono, and polyphonic 1024-frame); Grid DSP regression tests 16 executed; deterministic build; document roundtrip; Grid module ABI; artifact identity; document lints 0 |
| Bitwig 6.1.7 `NitroFile` reader | pass (1 payload) |
| Nitro source SHA-256 | `7a5c896f0e65d2eca4081191d99586d5265cb60c0d15d91c487733b985ab9f35` |
| Artifact | `<scratch>\genesis-grid-out\GENESIS Grid.bwmodule` (not installed) |
| Artifact SHA-256 | `d7f8f293e86993c330122b4a829c512fb148cd80a2ec440a6f9c8cee215e0c15` |

What the DSP tests check (Phase ramps as f32, as a Grid signal):
- **Bank parity**: shared Pitch equals `core/genesis_core` bank cells for all 1,536 cells, seeds 1, 2, 3.
- **Gate timing parity**: master and all four lanes, 8 (seed, density) configurations incl. counter onsets (seeds 2/3) and the bass/pad low-register guard (seeds 5/6): one rising edge per reference onset, at the first Grid frame at/after the onset tick; high until, and low from, the first frame at/after `tick + duration`. Also the first bar at the real 120 BPM / 44.1 kHz Grid rate.
- **Pitch/velocity parity** at every onset; constant inside every gate.
- **Held pitch change (spec §7.4)**: shared Pitch changes inside held master gates (> 3 times), and the gate has exactly one rising edge per master onset (fast sweep and audio rate).
- **Retrigger**: clipped (legato) lane notes show exactly one low Grid frame at the new onset, carrying the new pitch.
- Start mid-note waits; start exactly on an onset fires; Play low / unpatched Phase release; resume inside a note does not re-fire; phrase wrap fires onset 0; backward jump re-anchors.
- Density 0: no gates, pitch and phase continue; Density 0.75 matches the reference pulses.
- Polyphonic build output = monophonic build output.
- **Notes-in channel routing (model)**: in every configuration, channel n of the reference events carries only lane n (Melody 1, Pad 2, Bass 3, Counter 4), and the note-on pitch/velocity sequence of that channel equals the module's Lane n signals.
- Mutation check: changing the bass Q16 chance, the octave probability or disabling the low-register guard makes the suite fail.

## 5. Limits

- **Not shared with the Note FX engine.** The module plays the fixed starter snapshot
  (seed 1). It does not follow New Composition, Revert, AI banks or Density changes of
  the GENESIS Note FX device; there is no evidence of any safe device↔module state
  channel. Per spec §7.4, the shared-engine path is the Note FX feeding a Note Grid via
  standard notes (Note In per channel). This module is the self-contained signal source.
- **Clock is an input.** Phase must be a phrase-length (4-bar) ramp anchored at beat 0.
  Whether Bitwig's Grid *Transport* module can produce that (rate options, anchor,
  behaviour on stop/loop) is not documented → host check. A 1-bar ramp would replay
  bar 1 only.
- **One output per module** (builder gate). The full signal set needs up to 15 instances;
  each computes the engine (tables ≈ 10⁵ simple operations once per instance and per
  Density change).
- **Selectors are decimal knobs** (no evidence for choice controls in Grid modules); the
  value display is unverified. The panel legend lists the mapping.
- **Mono pad** only (starter `pad_voices = 1`); multi-voice pad ports are not implemented.
- **Gate dip** is one Grid frame (1/4 sample). Whether Bitwig's gate consumers register
  such a short low is unverified.
- **Grid pitch scale** `(MIDI−60)/120` comes from the user guide's Note Out range, not
  from a measurement.
- No Remote Controls, no persistence (nothing to persist: the module is stateless apart
  from runtime tables).

## 6. Host check (manual, Bitwig 6.1.7 + Patchbay) — all BLOCKED until run

1. Build and install: `.\host\nitro\build-genesis-grid.ps1 -Install` (or copy
   `<scratch>\genesis-grid-out\GENESIS Grid.bwmodule` to `C:\BML-devices\genesis\`).
   Check the printed SHA-256 is `d7f8f293…0c15`. Restart Bitwig through Patchbay.
2. **Registration**: new project, instrument track, insert **Note Grid**. In the Grid
   module browser, find *GENESIS Grid* (creator GENESIS, category Data). Insert it.
   Record: listed? inserts? panel shows Phase/Play/Out jacks, Lane/Signal/Density knobs
   and the legend? `BitwigStudio.log` / engine log errors?
3. **Clock**: add the Grid *Transport* module (LFO category) and *Transport Playing*.
   Record Transport's rate options. Set a 4-bar cycle if offered; patch Transport →
   Phase, Transport Playing → Play. Start playback from bar 1.
4. **Held pitch / no retrigger (spec §7.4)**: two GENESIS Grid modules, both Lane 0:
   Signal 1 (master Gate) → Note Out *Gate In*, Signal 0 (shared Pitch) → Note Out
   *Pitch In*; velocity fixed. Route the Note Grid output to a HW Instrument on a
   loopMIDI port and record 8 bars with `tests/host/midi_monitor.py`. Also put a Display
   module on each signal if available. Pass: 28 gate onsets per 4 bars (default density);
   the gate scope shows no dip when the pitch steps inside a gate. Record what Note Out
   does with a pitch change while its gate is high (new note or not); that is Note Out's
   behaviour, not a gate retrigger.
5. **Lane parity**: for Lane 1, 3, 2 (Signal 1 → Gate In, Signal 0 → Pitch In, Signal 2 →
   Velocity In) record 4 bars each and compare with `render(starter_snapshot(1))`:
   per phrase Melody 28, Bass 26, Pad 9, Counter 0 notes at Density 0.4375; same
   pitches; velocities 100/112 (melody), 100/115 (bass), 80/90 (pad). Check legato bass
   notes retrigger (one note-on each).
6. **Poly Grid**: repeat step 4 in a Poly Grid with ≥ 4 voices held; all voices must
   show the same signals; check CPU and that no crash occurs.
7. **Notes-in path** (shared engine): GENESIS Note FX → Note Grid with four Note In
   modules set to channels 1–4, each feeding its own Note Out (or a Display). Pass:
   each Note In only fires for its lane; no duplicates; zero stuck notes on stop.
8. Stop / loop: stop mid-note (gates drop at once), loop a 1-bar region (onsets at the
   loop start fire, no stuck gates), project save/reopen (module reloads, same output).
9. Record results, Bitwig build, artifact SHA-256 and evidence files under
   `tests/host/evidence/` and in `docs/host-matrix.md`.
