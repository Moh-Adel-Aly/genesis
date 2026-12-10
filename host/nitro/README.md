# host/nitro — native GENESIS Note FX devices

Status (2026-12-10): **GENESIS Spike revision 3** (adds Revert and persisted
snapshot state) builds and passes the offline gates. **Revision 3 is not
host-tested**; revision 2 host results are in docs/host-matrix.md §6.

Builder licence: polarity's builder is used as a local external tool under the
[ADR 0001 amendment of 2026-12-10](../../docs/adr/0001-integration-strategy.md)
(personal use). It runs from a scratch working copy pinned to
`polarity/bitwig-devices@9a0748c54d90ad325a781d075e8d60aebdc294b3`. No polarity
file is copied into this repository. Our glue imports the builder's modules
when it runs inside that working copy.

## GENESIS device (M2)

The real device lives in `genesis/` and is built with `.\host\nitro\build-genesis.ps1`. By
default it writes to the scratch `genesis-device-out` folder; `C:\BML-devices` is written only
with `-Install`. Parameters, protocol v2, persistence, tests and the real-host checklist are in
[docs/device.md](../../docs/device.md). The device is offline-verified only and has not been
host-tested.

## Files (all GENESIS-authored)

| Path | Purpose |
|---|---|
| `genesis-spike/genesis_spike.nitro` | The DSP: transport clock, master Euclid, 4 lanes, New/Revert snapshot model, state packet, note-offs |
| `genesis-spike/panel.sksl` | Panel backdrop shader. The note profile requires one drawing with two `f32<4>` lanes. |
| `genesis-spike/bitwig-project.json` | Manifest: UUID `481b8e7c-ae05-5373-85ad-7a5b703107e8`, Note FX, 6.1.7 target, preflight contract |
| `genesis-spike/build.py` | Builds the document graph using the builder's `devices/common` helpers. It embeds the compiler's raw-DEFLATE 6.1.7 AST. |
| `genesis-spike/test_dsp.py` | **Simulated** DSP tests. They JIT the exact 6.1.7 compiler's LLVM IR with llvmlite. |
| `genesis_preflight.py` | Runs upstream `device_preflight.py` with one documented 6.1.7 adaptation, then the 6.1.7 `NitroFile` reader check |
| `build.ps1` | End-to-end reproducible build |

## Build

```powershell
# From the repo root (Windows PowerShell 5.1 or 7). Bitwig may stay running; it is not touched.
.\host\nitro\build.ps1
```

Defaults: the builder source clone is `<scratch>\upstream\bitwig-devices` and the
working copy is `<scratch>\build\bitwig-devices`. The venv is
`<scratch>\builder-venv` (Python 3.12, `nitro_ast` editable install plus
`scripts/requirements-preflight.txt` pins). `<scratch>` is
`C:\Users\Senchi\AppData\Local\Temp\claude\s\597758912414\scratchpad`; override
it with `-Scratch`, `-BuilderSource`, `-WorkRoot` or `-Venv`.

When the working copy, venv or compiler inputs are missing, the script creates
them. For the compiler inputs it runs upstream `scripts/build-local-host-tools.py
--profile-id windows-x86_64-bitwig-6.1.7` under `D:\BuildTools` vcvars64, with
Rust (`~/.cargo/bin`), Temurin `javac` 25 and Bitwig's own `jre\bin\java.exe`.
The script then:

1. Refuses to run unless the working copy HEAD is the pinned commit and has no tracked changes.
2. Copies `genesis-spike/` to `<work>\devices\genesis-spike`.
3. Runs `test_dsp.py`.
4. Runs `genesis_preflight.py`.
5. Runs `build.py` and checks the artifact is byte-identical to the preflighted one.
6. Copies it to `C:\BML-devices\genesis\GENESIS Spike.bwdevice`.
7. Prints the builder commit, jar hashes and artifact SHA-256.

### Result of the 2026-12-10 run (offline only)

| Item | Value |
|---|---|
| Builder | `polarity/bitwig-devices@9a0748c54d90ad325a781d075e8d60aebdc294b3` |
| Compiler profile | `windows-x86_64-bitwig-6.1.7` (`bitwig.jar` `a5b30346…3367`, `libs.jar` `f7b857c7…3885`) |
| Nitro source SHA-256 | `93bf0a7508b4cefbed559aae883c81fb4413f14d4feeb932d7bea0a1844bdbc6` (revision 3, Revert + persistence) |
| Artifact | `C:\BML-devices\genesis\GENESIS Spike.bwdevice` |
| Artifact SHA-256 | `7f818501bcc294f2a621f4b357d4b178f0ec5d80402ee512d79b07c005d4b478` (revision 3; rev 2 `6fbff306…411970`, rev 1 `192c06bd…dfbfd0`) |
| Upstream gate (`bitwig-6.1.3-note-hybrid` profile, 6.1.7 inputs) | 18/18 checks pass, 0 findings, `PASS (ready-for-controlled-host-test)` |
| 6.1.7 `NitroFile` reader on embedded payload | pass (1 payload) |
| Simulated DSP tests | 28/28 pass |

The offline gates verify the following:
- Exact-version parser plus Bitwig's semantic analysis and LLVM IR verification.
- Two clean builds are byte-identical.
- Document codec roundtrip.
- Note shell ABI: the root note proxy reads a 44-byte native `NoteEvent` output, `note_thru` comes from the root note proxy, the core is scheduled, and the device is `note_to_note`/type 1.
- Parameter-port families.
- Panel height and overlaps, and the knob/trigger control contract.
- Identity.
- SkSL compiled in local Skia.

The DSP tests run the real compiled DSP against a simulated transport at 120 BPM and 44.1 kHz. They check:
- Euclid pulse steps for P=7, 16 and 0.
- Four events per pulse with channel/key (0/60, 1/64, 2/48, 3/72) and velocity 100/127.
- Each gate ends 0.225 beat after its note-on.
- Snapshot = transpose offset. New steps 0→2→4 (mod 12) at the first frame of the next bar; several requests in one bar = one step.
- Revert swaps active⇄previous at the next bar; twice returns; it cancels a pending New (never committed later); New after Revert in one bar replaces it; same frame → Revert wins; Revert without a previous snapshot is ignored and cancels nothing; a request in a bar's last frame commits on the next bar's first frame.
- `action.revert` has the same edge rules as `action.new_composition` (held high = one request, high at load does not fire).
- Persistence (simulated): no state is sent at startup; each commit sends one packet; a recalled packet (also with the cold-start timestamp) restores active/previous and Revert works afterwards; invalid packets are ignored; the echo of the own packet is harmless.
- `action.new_composition` level edge detection: a rise to ≥0.5 is one request; a held or repeated high value is one request; 1.0→0.5→1.0 does not re-arm, 0.49 does; chatter across 0.5 counts each genuine crossing but arms one toggle per bar; a level already high at load does not fire; button and level in one bar arm once.
- Stop and transport jumps release every held note.
- Incoming notes are not forwarded.

Not verified offline: native JIT in the audio engine, browser registration,
panel paint and mouse use, the host's event capacity and scheduling, MIDI routing
of channels ≠ 0, and project recall.

### The one preflight adaptation

Upstream has no 6.1.7 note profile. Its note checks call `decompile_nitrobin` on
the compiled payload (`scripts/device_preflight.py:1144` at `9a0748c`). On 6.1.7
that payload is raw-DEFLATE (`scripts/compiler_profiles.py`, `astCompression`).
Run unmodified, the gate therefore stops with
`NitroParseError: Expected leading bool flag (0x09/0x0A), got 0xA5` (observed on
2026-12-10). `genesis_preflight.py` wraps that single call with upstream's own
`compiler_profiles.unpack_ast`, which is how `scripts/build-617-collection.py`
analyses 6.1.7 ASTs. The embedded bytes remain the compiler's original payload,
the same storage the upstream 6.1.7 Step Sequencer uses, and that device passed
Spike A step 1.

## Device contract (GENESIS Spike)

| Item | Value |
|---|---|
| Name / creator / category | `GENESIS Spike` / `GENESIS` / Note FX (`note_to_note`) |
| `rhythm.density` | `decimal_value_atom` (class 289) with `preset_identifier` `rhythm.density`, named "Density". Range 0..1, default and initial value 0.4375. Automation and modulation allowed. Native knob (size 3); unit field set to 1, as upstream Chord Arp does for Gate. Wired to `audio_inport f32 density`. |
| `action.new_composition` | `decimal_value_atom` (class 289), named "New Composition" (short "New"). Range 0..1, default and initial value 0, no smoothing. Automation and modulation allowed, so it appears in the automation list and can be mapped like Density. Small native knob "New" (size 1). Wired to `audio_inport f32 new_composition`. The DSP does the edge detection: a request fires when the value is ≥0.5 while re-armed; it re-arms only when the value is <0.5. The detector starts disarmed, so a value that is already high when the device loads does not fire. |
| `action.revert` | `decimal_value_atom`, named "Revert" (short "Rev"), 0..1, default 0, same edge rules as New Composition. Small native knob "Rev". Wired to `audio_inport f32 revert`. |
| `action.revert.press` | `trigger_value_atom`, named "Revert Button" (short "REV"). Native trigger button "REV" (panel only). Wired to `event_inport void revert_press`. |
| Snapshot model | Snapshot = transpose 0..11. Pending action commits at the next bar boundary before that step's notes. NEW: previous := active, active := (active + 2) mod 12. REVERT: swap active⇄previous. Rule in one bar: **last request wins** (Revert cancels a pending New; New replaces a pending Revert); New and Revert in the same frame → Revert. Revert with no previous snapshot (fresh device) is ignored (spec §2.2). |
| State persistence | `data_array_component` (class 1870, `GENESIS_SPIKE_STATE_V1`, 8 floats `[1, active, previous, has_previous, serial, 0, 0, 0]`), pattern of upstream `modulators/gesture-loop`: owned inline by the core's `restore` connection, listed in the root child list by reference, fed by `event_outport f32[8] saved` on each commit. A valid restored packet that differs from the last observed one is adopted at once (recall, preset, undo). Recall in Bitwig is **not host-verified**. |
| Panel state | Bottom row of the backdrop: 12 cells +0..+11, bright = active, dim = previous; right cell = pending (amber New, blue Revert). |
| `action.new_composition.press` | `trigger_value_atom` (class 239), named "New Composition Button" (short "NEW"). Native trigger button "NEW", for the mouse: one click is one request. Wired to `event_inport void new_composition_press`. Triggers are not offered as automation targets (observed in Bitwig 6.1.7 with revision 1), so this one is for the panel only. |
| Transport | `transport_component` outputs 0 (playing), 1 (f64 beat time), 2 (beats per frame) |
| Notes | `event_outport NoteEvent note_out`. On each master pulse it sends 4 note-ons with `channel` 0/1/2/3 and `key` 60/64/48/72 (+2 when transposed) and `v` = 100/127. |
| Note-off | Same channel and key. Sent at 0.225 beat after the step, or earlier on the next pulse, on transport stop, or on a transport jump. Offs are always emitted before ons in the same frame. |
| Bar | 16 steps of 0.25 beat (4/4 assumed; host bar length is not read), anchored at beat 0 |

`NoteEvent.channel` is written directly (`note.channel = 0..3`), the same way
`components/prism/prism_core.nitro` writes `pending_channel` from a variable.
Whether Bitwig routes channels ≠ 0 to Note FX Layer or Note Receiver channel
filters is the Spike C question and is still **unknown**.

## Not implemented / deviations (and why)

- **New Composition is a decimal level, not a host trigger.** In Bitwig 6.1.7
  (coordinator, revision 1) the `trigger_value_atom` was not offered in the
  automation chooser, and Remote Controls mapping by clicking the button only
  pressed it. Since revision 2 `action.new_composition` is a 0..1 decimal with
  edge detection in DSP (spec: "otherwise a tested momentary
  parameter/controller mapping"). There is no hysteresis band beyond the spec's
  ≥0.5/<0.5 rule, so a signal chattering across 0.5 produces several requests.
  Requests inside one bar still arm a single toggle.
- **No momentary mouse button for the level.** No upstream panel widget gives a
  press=1/release=0 gesture on a decimal (the upstream "momentary" controls
  are trigger buttons). The mouse path is therefore the separate native NEW
  trigger button (one click = one request). The level knob also works by mouse:
  drag it to ≥50 % to fire and back below 50 % to re-arm.
- **Snapshot is only a transpose.** Revert swaps the transpose; bank, phase
  origin and settings of the full F13 COMMIT path do not exist in the spike.
- **Restored state applies immediately**, not at a bar boundary (held notes are
  still released with the key they started with).
- **Bar length is fixed at 4 beats.** Transport output 9 (bar length, per a
  `prism_core.nitro` comment) is not used, to keep "16 sixteenths per bar" exact.
- **Incoming notes are dropped** (the `note_thru` port is required by the note shell).
- **Remote Controls pages** are not defined; there is no upstream evidence of how to do this (host-matrix §3).
- Panic on device removal or bypass is not handled; that path cannot be observed in DSP.
- **Untested risk:** upstream identifiers are always uppercase without dots.
  `rhythm.density`/`action.new_composition` pass every offline check, but
  Bitwig's handling of dotted identifiers in presets and automation is unverified.

## Testing in Bitwig (coordinator)

1. Restart Bitwig through Patchbay. Framework: Nitro Devices registers device
   files at launch, so a new or changed file needs a restart. `C:\BML-devices`
   must be in Device Folders, and the file is under `genesis\`.
2. Insert **GENESIS Spike** (Note FX, creator GENESIS) on an instrument track
   and play.
3. For the monitor, capture with `tests/host/midi_monitor.py` through an HW
   Instrument per channel. Also check one HW Instrument with all channels, since
   it may remap the channel.
