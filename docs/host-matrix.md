# Host matrix — M0 host feasibility

Status: **M0 research complete; spikes A, B and C BLOCKED** (no Bitwig Studio
on the research machine). No host test has been run. Nothing here is a pass.
Last updated: 10 December 2026.

Evidence labels used throughout:

- **[src]** verified by reading upstream source at the pinned commit (path given).
- **[doc]** claimed in an upstream README/doc, not verified by us.
- **[unk]** unknown; needs a real-host spike.

Upstream clones used for this research live outside the repo (scratchpad,
`upstream/<name>`); paths below are relative to each upstream repo root.

## 1. Environments

### 1.1 Research machine

Initial research run (10 Dec 2026, morning) found no Bitwig, Patchbay, JDK, Rust or MIDI tools. The toolchain was then installed on the user's instruction the same day:

| Item | Value | How checked |
|---|---|---|
| OS | Windows 11 Pro 10.0.26300, x64 | session environment |
| Bitwig Studio | **6.1.7** at `C:\Program Files\Bitwig Studio` (winget `bitwig.bitwig` 6.1.7, installer hash verified by winget). **Licence not yet activated** (user signs in). | `Test-Path` |
| `bitwig.jar` SHA-256 | `a5b303466cf66a80e0fd7df00e49fb14eb41c23e59d30b300c0554b6769b3367` — **matches** expected 6.1.7 profile | `Get-FileHash` |
| `libs.jar` SHA-256 | `f7b857c77ac67607daa8b02b502f51229c186a0a1c870e1f857bb331ceb23885` — **matches** | `Get-FileHash` |
| Bitwig bundled Java | `C:\Program Files\Bitwig Studio\jre\bin\java.exe` | `Test-Path` |
| Patchbay (BML) | `0.36.0-dev.17` unpacked to `C:\BML\BML-0.36.0-dev.17-windows`; zip SHA-256 `801a300a349fc80c99abc5b093b80dc1b605202ace15ed8954cb3b71b18b11e2` = GitHub release digest. Not yet launched / Bitwig path not yet confirmed in its Settings | `gh release`, `sha256sum` |
| JDK | Eclipse Temurin 25 (`javac 25.0.5.1`; upstream docs name 25.0.4.1 — same major, `--release 21` unaffected) | `javac -version` |
| Legacy Java | Java 8 Update 491 JRE still on PATH: always call the Temurin or Bitwig Java explicitly | `java -version` |
| Python | 3.12.10 x64 (`py -3.12`) for upstream device tooling; 3.11.9 venv for GENESIS core/service | `py -3.12 --version` |
| Rust / Cargo | rustup, stable `rustc 1.100.1`, target `x86_64-pc-windows-msvc` (needs ≥1.85) | `rustc --version` |
| MSVC | Visual Studio Build Tools 2022 17.14 at `D:\BuildTools`, C++ x64 tools component present | `vswhere -requires ...VC.Tools.x86.x64` |
| Virtual MIDI | loopMIDI 1.0.16.27 installed; **no ports created yet** (created in its GUI) | winget |
| MIDI monitor | `tests/host/midi_monitor.py` (mido 1.3.3 + python-rtmidi 1.5.8 in `.venv`), JSONL evidence + stuck-note summary | `mido.get_input_names()` |
| Git | 2.46.1.windows.1 | `git --version` |

Consequence: the toolchain for spikes A/B/C is present. Spikes remain **BLOCKED** until: Bitwig licence activated, loopMIDI ports created, Patchbay pointed at Bitwig and its Maps page confirms 6.1.7 support. Nothing in this table is a host test result.

### 1.2 Target host baseline (to be filled on the real machine)

| Item | Required value | Source of requirement | Recorded value |
|---|---|---|---|
| OS | Windows x64 | spec §7.1 | _fill in_ |
| Bitwig Studio | **6.1.7** (exact) | spec §7.1; Patchbay README lists 6.1.7 as supported [doc]; polarity 6.1.7 builds (`bitwig-devices/Bitwig-6.1.7/README.md`); OpenWig requires 6.1.7 [doc] | _Help → About_ |
| `bitwig.jar` SHA-256 | `a5b303466cf66a80e0fd7df00e49fb14eb41c23e59d30b300c0554b6769b3367` expected for Windows x64 6.1.7 | `bitwig-devices/scripts/compiler_profiles.py` profile `windows-x86_64-bitwig-6.1.7` [src] | _Get-FileHash_ |
| `libs.jar` SHA-256 | `f7b857c77ac67607daa8b02b502f51229c186a0a1c870e1f857bb331ceb23885` expected | same file [src] | _Get-FileHash_ |
| Patchbay | `0.36.0-dev.17` (tag → `2dd7803…`); ≥ `0.36.0-dev.11` needed by Framework: Nitro Devices | `Patchbay/CHANGELOG.md`; `frameworks/custom-device-registrar/README.md` [doc] | _Patchbay window_ |
| Map pack | the pack Patchbay's **Maps** page reports for 6.1.7 | `Patchbay/docs/maps.md` [doc] | _pack id + version_ |
| Framework: Nitro Devices | `custom-device-registrar` `1.3.0-dev.3` | `frameworks/custom-device-registrar/mod.json` [src] | _version_ |
| Audio | 48 kHz, 128-sample buffer (T20) | spec §10 | _driver/device_ |

## 2. Upstream pins

| Repo | Commit | Date | License | Notes |
|---|---|---|---|---|
| shaboogen-dev/Patchbay | `4756a2178276068d488fcde3725eaa6c0ad57e5e` | 2026-11-24 | MIT | HEAD of `main` (= tag `maps`). Loader release tag `0.36.0-dev.17` = `2dd780331657a2ef41c326143e8c8a7c836c5cd4`. |
| polarity/bitwig-devices | `9a0748c54d90ad325a781d075e8d60aebdc294b3` | 2026-11-30 | none at root (see third-party.md) | Note FX examples exist. |
| polarity/bitwig-devices-blueprint | `bdc5341ccfc8cf4fa87e28e9b7f818a1fdca88e0` | 2026-11-17 | none at root | Audio FX example only. |
| Axyom/openwig | `0aefa84a94e4dbf8698a986fa25caf115e4e4201` | 2026-11-29 | GPL-3.0 | Reference only. |

Full list including extra repos: [third-party.md](third-party.md).

## 3. What upstream actually supports

| Question | Answer | Evidence | Label |
|---|---|---|---|
| What is Patchbay? | Unofficial launch-time Java mod loader. Patches Bitwig's code in memory; Bitwig's jar on disk unchanged. Mods use obfuscated Bitwig names, written against 6.1.4 and remapped by map packs to other builds. | `Patchbay/README.md`, `Patchbay/docs/sdk/README.md`, `Patchbay/docs/maps.md` | [doc] |
| Supported Bitwig versions | 6.0, 6.0.11, 6.1, 6.1.1–6.1.4, 6.1.7 on Windows x64 (Linux/macOS only 6.1.4 tested) | `Patchbay/README.md` "Supported" | [doc] |
| What is Nitro? | Bitwig's internal DSP language: `component` blocks with typed `audio_inport`/`value_inport`/`event_inport`/`*_outport` ports, a per-frame `process` block, compiled to LLVM and JIT-ed by the audio engine. Stored in `.bwdevice` documents either as source text (`code_storage#10421`, `is_code_storage_binary_ast#14616=false`) or as a (6.1.7: raw-DEFLATE) binary AST. | `bitwig-devices/devices/step-sequencer/step_sequencer.nitro`; `bitwig-devices/devices/common/nitro_storage.py`; `bitwig-devices/scripts/compiler_profiles.py` (`astCompression: raw-deflate` for 6.1.7); `bitwig-devices-blueprint/docs/BUILD.md` (LLVM IR checks) | [src] syntax; [doc] JIT |
| How are custom native devices loaded? | Framework: Nitro Devices scans user folders, reads each `.bwdevice/.bwmodulator/.bwmodule` UUID with Bitwig's reader and registers it in Bitwig's native device registry. No code needed. | `Patchbay/frameworks/custom-device-registrar/README.md`, `.../src/com/bitwig/mods/customdeviceregistrar/NitroRegistration.java` | [src]/[doc] |
| Is there an official Nitro SDK in Patchbay? | **No.** Patchbay registers files; it does not compile Nitro or define device graphs. Device building is done by polarity's tools against the user's local Bitwig jars. | `Patchbay` tree (no Nitro compiler); `bitwig-devices/docs/development.md` | [src] |
| Note FX / note-output example exists? | **Yes.** `Step Sequencer` (`category: "Note FX"`, preflight profile `bitwig-6.1.3-note-hybrid`, `requiredNoteOutputCount: 1`, `requireNativeNoteThru: true`), `Chord Arp` (Note FX), `Prism` (note generator, `components/prism/prism_core.nitro`). Core declares `event_outport NoteEvent note_out;` and emits with `send_emplace note_out note { note.type = note.NOTE_ON; note.channel = 0; note.key = …; note.v = …/127.0; }`. | `bitwig-devices/devices/step-sequencer/bitwig-project.json`, `.../step_sequencer.nitro` lines ~68–80, ~330–345; `components/prism/prism_core.nitro` header comment ("a note device core exposes one NoteEvent event_outport") | [src] |
| Live-tested? | Step Sequencer/Chord Arp/Prism built for 6.1.3 and recompiled for 6.1.7; root README says "Live insertion, audio and project recall are still unverified for most builds." | `bitwig-devices/README.md` § Compatibility | [doc] |
| `NoteEvent.channel` honored downstream? | Field exists and is writable; every example writes `channel = 0`; Prism stores per-event `pending_channel` for offs. Whether Bitwig routes channel ≠ 0 to Note FX Layer/Note Receiver channel filters/HW Instrument is **unknown**. | `prism_core.nitro` lines ~196, ~836, ~1206–1216 | [src] field; [unk] routing |
| Transport inputs | `transport_component` outputs: 0 playing flag, 1 beat time (f64), 2 beats per frame, 9 bar length, 15 key-signature hash — "Reference observations… Bitwig 6.1.3, Windows". Step Sequencer derives steps from absolute host beat at the current audio frame. | `components/prism/prism_core.nitro` header; `devices/step-sequencer/README.md` | [src] comment / [doc] |
| Parameters | Native document atoms feed Nitro inports: `settable_decimal_value_atom` (class 2037), integer/choice atoms, each with a stable `preset_identifier#701` string (e.g. `"GAIN"`, `"LOOP_START"`). Decimal atoms must connect to the audio-port family, indexed/boolean atoms to the value family ("Mixing them aborts inside the host converter"). | `bitwig-devices/devices/step-sequencer/build.py` (`integer_atom`, `toggle_atom`, class ids); `bitwig-devices-blueprint/docs/AUTHORING.md` ("Keep the stable preset identifier `GAIN`"); `components/prism/README.md` § Contract notes | [src] |
| Trigger parameters | `trigger_value_atom` (class 239) with `preset_identifier`, bound to a `trigger_panel_item`, wired to `event_inport void` handlers (Step Sequencer dice; Gesture Loop `REC`/`CLR`). | `devices/step-sequencer/build.py` ~313–330; `modulators/gesture-loop/gesture_loop.nitro` lines 73–78 | [src] |
| Remote Controls pages | **No upstream evidence** of defining Remote Controls pages inside a custom `.bwdevice`. Blueprint live log: "`BitwigStudio.log` reported missing factory remote controls" for the custom device. Mods can manipulate remote pages (`shaboogen-dev/Mods/configurable-remote-control-pages`). | `bitwig-devices-blueprint/docs/BITWIG-TEST.md` line ~78 | [unk] |
| Many values packed per parameter | Step Sequencer packs three 7-bit values per `f32` lane ("Pitch and the first eight velocities arrive via the MIDI value packer"; `unpack(word, divisor) = (int(word)/divisor) % 128`). | `devices/step-sequencer/step_sequencer.nitro` | [src] |
| Persistence | (a) parameter atoms saved with project/preset by `preset_identifier`; (b) **`data_array_component`** pages: Gesture Loop rev 3 persists 15,003 `f32` in 60 pages × 256 via `event_outport[60] f32[256] saved` (DSP → document) and `value_inport[60] f32[256] restore` (document → DSP), each page carrying serial/format/count fields so only a complete snapshot replaces the running loop. Project/preset recall "confirmed for revision 3 on Windows Bitwig 6.1.7". (c) Patchbay `bml.api.Settings` is per BML install, not per project. | `modulators/gesture-loop/gesture_loop.nitro` lines 5–8, 85–140, 479; `.../build.py` ~515–533 (`class_name: data_array_component`, `preset_identifier#6614`); `modulators/gesture-loop/README.md` § Saved recordings; `Patchbay/docs/sdk/writing.md` ~280 | [src] mechanism; [doc] live recall |
| Java → Nitro bulk transfer | **No verified mechanism.** Nothing in Patchbay, polarity or OpenWig writes runtime buffers into a running Nitro instance. Plausible but unproven: a Java mod writes document values (parameter atoms or `data_array_component` values) on Bitwig's document thread and the engine syncs them to the DSP (OpenWig `device.set_parameters` / `device.set_model_fields`; Agent Bridge `device_parameter_set`). | `openwig/mods/openwig/src/io/github/axyom/openwig/OpenwigDocument.java` ~3266–3274; `polarity/bitwig-mods/agent-bridge/COVERAGE.md` DE-01 | [unk] |
| Threading | Patchbay hooks run "on whatever thread calls the Bitwig method"; framework callbacks run on Bitwig's UI thread; Notifications are "safe from any thread". OpenWig marshals every document edit onto Bitwig's document thread (`DirectAccess.dispatch` + `CompletableFuture` with timeout). Nitro `process` runs per frame in the audio engine; upstream docs refer to separate "Bitwig and audio-engine logs", so Java and DSP probably do **not** share memory — a Java↔DSP lock-free queue is likely impossible and atomicity must be implemented in DSP (validate-then-swap). | `Patchbay/docs/sdk/writing.md` line ~139; `Patchbay/docs/sdk/frameworks.md` lines 61, 223; `openwig/.../Bootstrap.java` ~570–583; `bitwig-devices/docs/BITWIG-TESTING.md` | [doc]/[src]; process split [unk] |
| Nitro limits | ≤30 audio inports, ≤3 audio outports per core (6.1.3 hybrid profile); `mix()`/`clamp()` are traps; runtime arrays need explicit init; keep one core where possible; cold multi-core compile can fail. | `bitwig-devices-blueprint/docs/AUTHORING.md` § Known limitations | [doc] |

## 4. Toolchain required (from evidence)

| Purpose | Tool | Version | Evidence |
|---|---|---|---|
| Run Patchbay | Bitwig's bundled Java, else Java 21+ | — | `Patchbay/tools/release/INSTALL-windows.md` line 15; `loader/src/loader/find-java.cmd` (`MAJOR LSS 21`) |
| Build a Patchbay Java mod | JDK **25.0.4.1**, `javac --release 21`; Patchbay mod kit (`bml-api.jar`, `bml-modkit.jar`); compile jar from local `bitwig.jar`; PowerShell 7 recommended | `Patchbay/docs/sdk/README.md`; `docs/sdk/building.md` lines 14, 72 |
| Build/preflight a Nitro device | Python **3.12 x64** (venv/uv); Rust **1.85+** with Cargo (edition 2024) + Windows linker (MSVC Build Tools); a JDK with `javac` **17+**; Bitwig's bundled `jre\bin\java.exe` to run the compiler bridge; pip pins `skia-python==144.0.post2`, `llvmlite==0.50.0`, `jsonschema==4.26.0`, `scipy==1.18.1`; the exact local `bitwig.jar`/`libs.jar` | `bitwig-devices-blueprint/docs/BUILD.md`; `bitwig-devices/docs/development.md`; `bitwig-devices/scripts/requirements-preflight.txt` |
| Installed on this machine | see §1.1 (all required tools present as of 10 Dec 2026) | §1.1 |

No install was performed (task rule). Installing these is a user decision.

## 5. Spike status

| Spike | Status | Blocking reason |
|---|---|---|
| A — native device + remote mapping | **PASS** (2026-12-10, trial licence) | Own device rev 2: Remote Controls page persists, CC→trigger gives one event per held high, dotted IDs fine. Trigger must be a 0..1 parameter (Bitwig trigger type is not mappable). See §6.2–6.3. |
| B — real-time bank transfer | **PASS (M1, M2, P1, stress, persistence, duplicate, offline bounce)** (2026-12-10) | Note-stream protocol into the device's note input, via loopMIDI (M1) or the GENESIS Bank Bridge extension over TCP (M2): full bank accepted, bar-exact swap, corrupt/truncated frames ignored, latest bank wins. Density write by id (P1) works only through `Device.setDirectParameterValueNormalized("CONTENTS/rhythm.density", …)`. See §6.4–§6.6. |
| C — Grid + four-channel routing | **PASS (Option A)** (2026-12-10) | Instrument Layer, 4 layers with layer channel filter 1–4 → HW Instrument per port: each port gets only its lane. Note Grid (default patch) keeps lane channels: PASS. See §6.3–6.4. |

Step-by-step procedures, preconditions and the evidence checklist for each
spike are in [../tests/host/README.md](../tests/host/README.md). Summary of what
each run must capture, recorded back into §6 below:

- **A:** artifact SHA-256 and preflight report status; Bitwig build + jar hashes; Patchbay version, map pack id, Nitro Devices framework version; screenshot of device in browser and inserted; MIDI-monitor log of note output (pitch, velocity, channel, timestamps); parameter readback after save/close/reopen; Remote Controls page created + persisted; trigger behaviour from a MIDI CC held high (one rising edge = one event).
- **B:** A→B swap log (MIDI 60 → 67) showing exactly one swap at the bar boundary and no mixed notes; the write path used (parameter atoms / data array / other) with source file + line; timing of the write vs. boundary; behaviour under stop, seek, loop wrap, duplicate device, offline bounce, service kill; any engine log errors.
- **C:** four monitor logs (one per lane), proof that channel 1–4 events reach only their destination, no duplicates, no drum-machine traffic, no feedback; screenshots of the routing chain.

## 6. Results log

| Date | Spike/Test | Host build | Artifact SHA-256 | Result | Evidence location |
|---|---|---|---|---|---|
| 2026-12-10 | A, B, C | none (Bitwig not installed) | — | BLOCKED | this file §1.1 |
| 2026-12-10 | A (step 1: upstream note device → MIDI) | Bitwig 6.1.7 **trial** (Win x64, jar hashes §1.1) via Patchbay 0.36.0-dev.17, map 2.0.0-dev.12, Framework: Nitro Devices 1.3.0-dev.3 | `Step Sequencer.bwdevice` (polarity/bitwig-devices `9a0748c`, `Bitwig-6.1.7/`) `0e69259ddfe327954fa64962e9d552a40e360401a8b5459f6aa76f376f052149` | **PASS (partial)** | `tests/host/evidence/2026-12-10_spikeA_step-sequencer.jsonl` |
| 2026-12-10 | A + C (own device GENESIS Spike) | Bitwig 6.1.7 trial via Patchbay 0.36.0-dev.17 (same as above) | `GENESIS Spike.bwdevice` `192c06bd3dac99c26ba8b7ca5980ce0e6880eaebeb6f79040de8894876dfbfd0` (builder polarity/bitwig-devices `9a0748c`, run externally) | **PASS (partial)** | `tests/host/evidence/2026-12-10_spikeAC_genesis-spike.jsonl`, `..._spikeA_after-reopen.jsonl` |
| 2026-12-10 | A (rev 2: mappable trigger, CC) + C (4 ports) | same | `GENESIS Spike.bwdevice` rev 2 `6fbff3069e93ad789fefc2cc203a76de43b53fe6789fa04173d5277887411970` | **PASS** | `tests/host/evidence/2026-12-10_spikeC_four-ports.jsonl`, `..._spikeA_cc-trigger*.jsonl`, `..._spikeA_cc-density*.jsonl` |
| 2026-12-10 | A Revert (rev 3), C Note Grid, B bank transfer (M1) | same | Spike rev 3 `7f818501bcc294f2a621f4b357d4b178f0ec5d80402ee512d79b07c005d4b478`; Bank Spike `0412fbddbceb4157b97ea3046c94274d9882e30ec4bc80691be9c4998ecf19dd` | **PASS** | `tests/host/evidence/2026-12-10_spikeA_revert*.jsonl`, `..._spikeC_note-grid.jsonl`, `..._spikeB_M1*.jsonl` |


### 6.1 Spike A step 1 — notes (2026-12-10)

Setup: `C:\BML-devices\upstream-6.1.7` registered in Patchbay Device Folders; Bitwig launched from Patchbay Load. Project "New 1": Inst 1 track = `Step Sequencer` (Note FX, default pattern: gates on steps 1/5/9/13, rate 1/16, length 16) → Bitwig `HW Instrument` (MIDI out `GENESIS Monitor` = loopMIDI, Ch 1). Transport 110 BPM, played ~10 s, stopped.

Observed:
- The custom device appears in Bitwig's browser (type Note FX, vendor Polarity) and its native panel renders after insertion.
- Monitor captured 19 note-on / 19 note-off, all channel 1, pitch 60, velocity 100; note-on spacing median 545.36 ms (min 544.13, max 546.82) = quarter note at 110 BPM (545.45 ms). Spread includes loopMIDI + MME + Python polling (0.5 ms), so it is not a measure of device timing accuracy.
- Zero stuck notes after transport stop (monitor summary).

Proven: a Patchbay-registered Nitro **Note FX** device runs on this host and its `event_outport NoteEvent` output reaches an external MIDI port through Bitwig's HW Instrument, transport-synced.

Not yet proven (Spike A remains open): a device **we** build (needs the device builder — upstream builder code is unlicensed, see ADR 0001); channels other than 1 / channel field ≠ 0 (Spike C); Remote Controls page + mappable trigger; save/close/reopen recall; MIDI CC one-shot semantics. Host was running the 30-day trial, not an activated licence.

Tooling note: Windows MME exposes loopMIDI ports with an index suffix (`GENESIS Monitor 0`); `tests/host/midi_monitor.py` matches by prefix.

### 6.2 Spike A/C — own device "GENESIS Spike" (2026-12-10)

Source `host/nitro/genesis-spike/`, built with `host/nitro/build.ps1` (offline preflight PASS, 7/7 simulated DSP tests). Bitwig restarted via Patchbay Load; the device appeared in the browser (Note FX, creator GENESIS) and its panel rendered (step strip, Density knob, NEW button). Chain: GENESIS Spike → HW Instrument (MIDI out `GENESIS Monitor`, channel mode **Keep Ch.**). 110 BPM.

Run 1 (22 s capture, NEW pressed once by mouse ~5 s after play):
- 148 note-on / 148 note-off, zero stuck notes after stop.
- Every pulse = four simultaneous notes: ch1/60, ch2/64, ch3/48, ch4/72 → `note.channel = 0..3` maps to MIDI channels 1..4 when HW Instrument is set to **Keep Ch.** (with "Ch 1" Bitwig would force all to ch 1 — not tested, by design of that option).
- Default density 0.4375 → P=7 → first-bar steps [0,3,5,7,10,12,14] = E(7,16) as specified.
- Transpose: all four lanes switched to +2 (62/66/50/74) at exactly step 48.00 = bar boundary (start of bar 4 of the capture), never mid-bar; 21 groups at 0, 16 at +2.

Density knob: dragged up by mouse; panel showed 16/16 steps active immediately.

Save / close / reopen: project saved as `GENESIS Spike Test`, Bitwig quit, relaunched via Patchbay, project reopened from Recent. Run 2 (12 s): 184 on / 184 off, four lanes ×46, every sixteenth played → the high Density value was **recalled**; transpose state came back at 0 (it is not persisted — acceptable for the spike; GENESIS proper persists via `data_array_component`).

Not yet tested (Spike A/C still open):
- Remote Controls page creation and persistence; MIDI CC mapped to `action.new_composition` (does a held CC give exactly one event?).
- Whether dotted identifiers (`rhythm.density`) show correctly in automation lanes / remote mapping.
- Four separate per-lane ports (Melody/Pad/Bass/Counter) — needs one HW Instrument per lane or a Note Receiver/channel filter split; Grid variant untested.
- Spike B (bank transfer) not started.

### 6.3 Remote Controls, CC triggers, four-port routing (2026-12-10)

**Trigger parameters (rev 1 finding).** Bitwig's automation chooser for rev 1 listed only "On/Off" and "Density". The Nitro trigger parameter `action.new_composition` was **not** offered as an automatable or remote-mappable parameter, and clicking the NEW button in remote-mapping mode just pressed it. → GENESIS triggers must be ordinary normalized 0..1 parameters with edge detection inside the device (spec semantics: rise at ≥0.5, re-arm below 0.5). Rev 2 does this (`action.new_composition` = 0..1 "New" knob; the panel button became `action.new_composition.press`). Dotted IDs are fine: `rhythm.density` shows as "Density".

**Remote Controls page.** The device ships no factory page ("No Pages"). A user page created in the device (+ → "Perform"; slot 1 Density, slot 2 New) **persisted** through save, quit, relaunch via Patchbay and reopen, and survived replacing the .bwdevice with rev 2 (same IDs). Plan: ship the page in the GENESIS project template / preset.

**CC → remote slots.** Bitwig had auto-added every loopMIDI port as a "Generic" controller. On the `GENESIS Monitor` one, Remote Controls CC 1 = CC 20 and CC 2 = CC 21 were set (Settings → Controllers); remote slots follow the selected device. Helper `tests/host/cc_send.py` sent the CCs.
- CC 21: 0, then 127 ×4 at 1 s intervals (held high), 0 → exactly **one** toggle; a later 127/0 → the second toggle. Both took effect on a bar line (steps 64 and 144 of the capture, 1-step capture-start offset). Trigger semantics PASS.
- CC 20 = 20 sent on its own: **ignored**, because Takeover mode is **Catch** (default) and the knob was near the top. A sweep 127→20 caught it: pattern went from 16 to 3 hits per bar (E(3,16), 20/127 → P=3). Density changes apply mid-bar in the spike (not bar-quantized).
- Implication: triggers must be sent low-then-high (Catch needs the knob value crossed; trigger rests at 0 so a 0→127 press works). Document Catch vs. Immediate for users; spec T22 should cover both.

**Four-port routing (routing.md Option A).** GENESIS Spike → Instrument Layer with 4 layers; each layer's own **Channel** filter (Inspector, no extra device) = 1/2/3/4 → HW Instrument → `GENESIS Melody/Pad/Bass/Counter`, output channel "Ch 1". 14 s capture: each port received only its lane (Melody 62, Pad 66, Bass 50, Counter 74; 61 on/61 off each), re-channelled to ch 1; nothing on any other port; zero stuck notes. Note: Instrument Layer layer channel filters were reset to "All" when set while a different layer was selected; set them with the layer selected and verify.

**Risk found: loopback feedback.** Bitwig auto-registers every loopMIDI port as a controller input, and the track was armed with input "All ins". Bitwig's own output therefore comes back as track input. The spike drops incoming notes, so no feedback occurred, but GENESIS must either drop note input or the template must set the GENESIS track input to "No input" (routing rule 4).

(Superseded by §6.4.)

### 6.4 Revert, Note Grid, Spike B bank transfer (2026-12-10)

**Revert (F13) — rev 3 device.** Snapshot = transpose offset; New: previous:=active, active:=active+2 (mod 12) at the next bar; Revert (`action.revert`, 0..1 "Rev" knob; panel REV = `action.revert.press`) swaps active⇄previous at the next bar; last request in a bar wins, Revert cancels a pending New. Remote slot 3 = Rev, Generic controller CC 3 = CC 22. Scripted CC run, Melody port: **60 → 62 → 64 → 62 → 64 → 62**, every change on a bar line (steps 48/64/96/112/144). The last step (New then Revert inside one bar) produced a single swap back → Revert cancelled the pending New. **Persistence:** saved, quit, relaunched via Patchbay, reopened: playback resumed at 62 (active) and one Revert went to 64 (saved previous) on the bar line → active and previous snapshots persist (`data_array_component`). Zero stuck notes.

**Note Grid.** Inserted a Note Grid (default patch Note In → Note Out, 12 voices, Note Thru off) between GENESIS Spike and the 4-layer Instrument Layer. Each port still received only its own lane (12 notes each, ch remapped to 1), nothing elsewhere, zero stuck notes → a Grid in the chain keeps the custom device's per-note channel. Not tested: "held pitch change does not retrigger gate" (needs GENESIS held notes; the spike only plays short notes).

**Spike B — bank transfer, M1 (no extension).** Design and evidence: `docs/research/spike-b-write-paths.md`. New project "GENESIS Bank Spike Test": GENESIS Bank Spike → HW Instrument (Keep Ch., out `GENESIS Pad`); track input `GENESIS Monitor – All Channels` (the only loopMIDI port Bitwig offered as a note input; Monitor/Pad swapped vs. the doc to avoid an output→input loop); track armed for input monitoring, global record off. Writer `tests/host/bank_writer.py --midi "GENESIS Monitor"`.
- gen 1, pitch 67: 1,543 symbols / 3,086 MIDI messages sent in ~0.45 s (incl. ~0.25 s port open). Device acked accept (ch16 key 1 vel 2) and swapped 60→67 at **exactly 3.000 bars** (ch16 key 10 same instant). No mixed bar.
- gen 3, pitch 69, `--corrupt 700`: rejected (ch16 key 2 vel 4), 67 continued.
- gen 4, `--seed 42`: accepted, swapped at **exactly 11.000 bars** to a varying C-minor line.
- REV button: ch16 key 11, swap back to the previous bank (67) at **exactly bar 3.000**.
- Monitor summary flagged one ch1/67 note-on without note-off in the REV capture; the capture ended ~1 s before transport stop, so the note-off most likely fell outside the window (not re-verified).

Not tested: M2 (controller extension + TCP; built at `host/extension/build/GENESIS Bank Bridge.bwextension`, needs copying into the user's Bitwig Extensions folder), parameter-by-id density write (P1), the stress checklist (writes faster than one per bar, stop/seek/loop during write, duplicate device, offline bounce, writer killed mid-frame), and persistence of the active bank (not built).

Superseded by §6.5 for M2, P1 and part of the stress list.

Remaining open overall (as of §6.4): Spike B M2/stress items above; routing Option B (Note Receiver per track); Grid held-note retrigger; activated licence (host still on trial).

### 6.5 Spike B — M2 over TCP, P1, stress (2026-12-10)

Setup: "GENESIS Bank Spike Test"; controller "GENESIS Bank Bridge" (MIDI in `GENESIS Counter`); track input `Bank Bridge – GENESIS Bank`; output `GENESIS Pad`. Extension installed in `Documents\Bitwig Studio\Extensions` with the user's approval (final build SHA-256 `45ac60beee2e616602c43e76d9ad6076c19dcfeb7a835c31378add3898106657`, includes a spike debug log to `%TEMP%\bitwig\genesis-bank-bridge.log`).

Two setup traps found while debugging the M2 failures:
1. **Lost hello.** The bridge's debug log showed that bytes sent immediately after connect can arrive before the extension's receive callback is installed (the hello was lost, so the next frame was treated as an unauthorised first message and the bridge disconnected). Fix: `bank_writer.py` waits `--connect-wait-ms` (default 500) after connect. All callbacks run on the "Control Surface Session" thread; the `scheduleTask` wrapper added during debugging is harmless but not required.
2. **Track arm is not restored after a restart.** With the track disarmed, input-monitoring is off and *no* route reaches the device (M1 also silent). Re-arming fixed it. The template must ensure input monitoring is on (or set monitoring to "On" rather than "Auto").

Results (evidence `tests/host/evidence/2026-12-10_spikeB_*`):
- M1 via bridge MIDI port (gen 12, pitch 72): accept at bar 2.862, swap at **exactly 3.000**. (`_M2tcp_armed`)
- **M2 over TCP, full bank in one unpaced burst** (gen 13, pitch 71; 1,543 symbols in 25 messages of ≤64 pairs): accept at bar 6.893, swap at **exactly 7.000**. **PASS.** (`_M2tcp_armed`)
- ~~With the transport stopped the device emits no status notes~~ — that observation was made while the track was disarmed and is void; see §6.7 for the valid stopped-transport result.
- **P1 FAIL:** `--set-density 0.25` → bridge replies `density-set 0.25 … densityExists=true density=1.0`; hits per bar stayed 16 for the next 3+ bars. `createSpecificBitwigDevice(...).createParameter("rhythm.density")` reports existing, but `value().set()` has no audible or readable effect on the Nitro device. Use M1/M2 note protocol or Remote Controls instead; a direct parameter write is unproven.
- **Writer killed mid-frame** (gen 20, paced, killed after ~1.3 s): no accept, no reject, old bank kept playing; the next bank decoded normally (decoder resyncs). **PASS.** (`_stress`)
- **Banks faster than one per bar** (62, 64, 66, 67 sent back to back, ~0.8 bar apart): each accepted bank swapped on the next bar line, swaps exactly 1.000 bar apart; 66 and 67 both arrived within one bar and only **67** played (latest wins). 15–17 hits per one-bar bucket throughout (bucket jitter only), 0 stuck notes. **PASS.** (`_stress`; capture started mid-bar, so swaps read x.875 on the capture clock)

Security finding: Bitwig's `RemoteSocket` (the only TCP API for extensions) listens on `::` port 58017, all interfaces, process BitwigStudioApp. The API has no bind-address parameter, so the bridge **cannot** be made loopback-only. This conflicts with the spec's localhost-only rule. Mitigation: keep a Windows Firewall *block* rule for inbound 58017 (the user should deny the Windows network-access prompt that appeared when the socket opened), and the bridge requires the `GENESIS-BANK-1` hello before accepting anything. M1 (loopMIDI) has no network exposure and remains the default route.

Still not tested: stop/seek/loop-wrap during a write, duplicating the device onto another track, offline bounce, persistence of the active bank.

### 6.6 P1 debugged — density by parameter id (2026-12-10)

Diagnostic bridge build (status lists candidate ids, remote-control page and the host's direct parameter ids; ops `d`, `r`, `x`):
- `createSpecificBitwigDevice(UUID).createParameter("rhythm.density")` binds correctly: `exists=true name="Density" disp="100 %"`. Other candidates (`CONTENTS/rhythm.density`, `density`, `Density`) do not exist through that API. The device has no Remote Controls pages.
- `Device.addDirectParameterIdObserver` reports exactly one id: **`CONTENTS/rhythm.density`** (name "Density").
- Writing 0.25 via `Parameter.value().set()` on the specific-device parameter: **ignored** (reads back 1.0 / "100 %").
- Writing 0.25 via `Device.setDirectParameterValueNormalized("CONTENTS/rhythm.density", 0.25, 1)`: reads back 0.25 / "25.0 %".
- Musical check while playing (`tests/host/evidence/2026-12-10_spikeB_P1direct*`): `D` (old path) at beat 16.5 → bars stay 15–17 hits; direct write at beat 31.1 → the next bar has exactly **4** hits (round(0.25 × 16)). Density restored to 1.0 afterwards.

Fix: the bridge's `D` op now uses the direct path (`DENSITY_DIRECT_ID = "CONTENTS/rhythm.density"`); the specific-device parameter is kept for reading. Rebuilt build SHA-256 `61e6a6b55a204c9a4b260038ba50d6958a8705f784b208353dcea5bc9aa410b2`, installed (Bitwig hot-reloads changed extensions), `D 0.5` reads back "50.0 %". **P1 PASS.** Rule for GENESIS: write Nitro parameters with the direct API and the `CONTENTS/` prefix; do not rely on `SpecificBitwigDevice` parameter writes.

### 6.7 Spike B — transport stress via the bridge (2026-12-10)

Method: the bridge gained test-only transport ops (`T` + `p` play, `s` stop, `j` setPosition, `J` seek via play-start marker, `a` arm, `m` monitor mode, `L` arranger loop); `tests/host/transport_probe.py` logs MIDI and the bridge-reported transport beat on one clock (50 ms poll, so bar positions are ±~0.01 bar). Scripts: `tests/host/stress_transport.sh`, `stress_seek.sh`, `stress_seek_ready.sh`. Track monitor mode set to **ON** through the API (`track.monitorMode`), which removes the arm dependency found in §6.5; it persists in the project.

Host API facts found:
- `Transport.setPosition()` is ignored while playing. Seeking while playing works with `playStartPosition().set(beat)` + `jumpToPlayStartPosition()`, which also starts playback (a following `play()` stops it again).
- With monitoring ON the device receives notes while the transport is stopped: a bank written while stopped is accepted immediately and swaps on the first bar after play. (The earlier "nothing while stopped" observations were made with the track disarmed and are void.)

Results (evidence `2026-12-10_spikeB_transport_run1/run2*`, `_seek*`, `_seek_ready*`, `_stress_stop*`):
| Scenario | Result |
|---|---|
| Bank written while stopped (two banks) | both accepted while stopped; latest wins; swap at bar 0.000 on play. PASS |
| Stop during a paced write, play 2 s later | accept after restart, swap at bar 0.993 (≈1.000). PASS |
| Seek (bar 0.8 → 10.0) during a paced write | accept 11.897, swap **11.989** (bar 12 on the new timeline). PASS |
| Seek between accept and bar line (accept 0.779, seek to 1.389 mid-bar) | swap **1.990** (next bar line after the seek). PASS |
| Arranger loop beats 48–56 (2 bars), paced write across 4 wraps | accept 12.543, swap **12.989** inside the loop. PASS |
| Seek backwards after swaps | no stuck notes, pattern continues. PASS |
No stuck notes in any run (the two flagged in `_stress_stop` and `_seek` are captures ending ≤0.5 s before the stop). Not tested: a seek landing exactly on a bar line while READY.

### 6.8 Persistence, duplicate device, offline bounce (2026-12-10)

Device revision 2 (bank persistence; design in the `.nitro` header: 3 cells per f32, five 256-float data-array pages with a repeated header, saved after every commit/swap/revert, never mid-write, restore validated then announced with ch16 key 13). Simulated: `test_dsp.py` 23/23. Artifact `C:\BML-devices\genesis\GENESIS Bank Spike.bwdevice` SHA-256 `2b213368590078f1ff542c4c137c3a1032c2722168842a210fd9685a918cf283` (rev 1 kept in the scratchpad).
- **Persistence (host):** banks 71 then 73 written (73 active, 71 previous) → save → quit → restart via Patchbay → reopen. Status **key 13** on project open; play → **73 from bar 0**; REV → **71 at bar 3.990** (status key 11). PASS. (`_persist_before`, `_persist_reopen_mon`, `_persist_after`)
- **Duplicate track (Ctrl+D):** the copy announced key 13 (state copied), started on the same bank (71: 48 notes on each port), both copies accepted bank 76 together and swapped at the same instant (bar 2.988); 67 notes of 76 on each. PASS. (`_duplicate`)
- **Offline bounce:** duplicate track with Polysynth instead of HW Instrument, File → Export Audio, Real-time **off**, bars 1–9, 24-bit WAV. `tests/host/bounce_check.py` + grid analysis: every one of 127 sixteenth boundaries shows an attack (≥0.90 dB rise) and no off-grid point does (≤0.02 dB) → one note per sixteenth, 16 per bar, 8 bars; pitch on every sixteenth = MIDI **76** (active bank). PASS. (`_offline_bounce.txt`)

### 6.9 Routing Option B, Grid held-note check (2026-12-10)

**Option B — Note Receiver per lane** ("GENESIS Spike Test"): source track GENESIS Spike (lanes ch1–4) with its Instrument Layer (Option A) switched off; four instrument tracks, each Note Receiver (source = the GENESIS Spike device, Mutes: Input on) → Channel Filter (only its lane) → HW Instrument (Ch 1) to Melody / Pad / Bass / Counter. 12 s capture on all five loopMIDI ports: Melody only 60, Pad only 64, Bass only 48, Counter only 72, 45 note-ons each with 45 matching offs, 0 duplicate note-ons, nothing on GENESIS Monitor (no feedback, even though GENESIS Counter is also the bridge's input), 0 stuck notes. Source track sends nothing to hardware. PASS. (`2026-12-10_optionB_*`)
Note: the project's GENESIS Spike had been replaced by GENESIS Bank Spike at some earlier point; it was re-inserted for this test, and dropping it replaced the Note Grid (the Grid channel test is §6.4).

**Grid "no gate retrigger from a held pitch change" (spec §7 Grid adapter): BLOCKED.** The test belongs to the custom Grid adapter (shared pitch/gate signals), which is not built. Through standard notes a pitch change is always off-before-on (spec render rules), so a held pitch change cannot occur with the current devices.

Remaining open overall: Grid adapter (and its retrigger test); activated licence (host still on trial); RemoteSocket `::` exposure (firewall rule, §6.5); a template project that sets monitor mode ON and track input "No input" where not needed.

### 6.10 Production device, bridge v2 and service delivery (2026-12-10)

Host: Bitwig 6.1.7 (trial) via Patchbay, project "GENESIS Spike Test", production GENESIS device (`834dbe83-…`) on track "Instrument Layer", GENESIS Bridge v2 controller (input: loopMIDI "GENESIS Bridge In", device-UUID preference set to the production UUID), slot 1 track = "Instrument Layer", track input = "Bridge - GENESIS 1".

| Check | Result | Evidence |
|---|---|---|
| Device standalone, no service: four lanes play | **PASS** — Melody 58 / Bass 53 / Pad 19 notes in ~8 bars, Counter 0 (as the seed-1 bank defines), no stuck notes, no non-note messages | `2026-12-10_device_standalone.*` |
| Note-for-note parity with `render(starter_snapshot(1))` | **PASS** — 130 notes, 0 pitch/velocity mismatches on all lanes | same `.txt` |
| Bridge note inputs "GENESIS 1–4" listed under "Bridge" in the track input menu | **PASS** | screenshot (session) |
| Per-project "Slot k track" settings visible and editable (controller panel) | **PASS** | — |
| Token hello (service ↔ bridge) | **PASS** — `bridge_connected`; note: a service run inside a sandbox with a private `%LOCALAPPDATA%` fails with `bridge_refused:service_token_unavailable` (the bridge reads the real one) | `2026-12-10_e2e_service.jsonl` |
| Composition job → bank over the bridge → device swap | **PASS** — waiting → sent 1.8 s → committed (`estimated_bar_swap`, no monitor port). Output changed: Counter 0 → 2 notes, Pad range 60–72 → 51–67 | `2026-12-10_e2e_service.jsonl`, `2026-12-10_e2e_after.*` |
| Rhythm job (parameter writes `P`) | **PASS (partial)** — committed, no refusal; step strip pattern changed. Exact written values not read back (bridge debug log off) | `2026-12-10_e2e_service.jsonl` |
| Device button press → service job | **MISSING** — the device acknowledges a press on ch16, but no component turns it into a job (the bridge only watches Revert). Requests come only from a client calling `/v1/jobs` | — |
| Panel labels readable | **PASS after fix** — panel widened 136 → 174 units; all captions and setup names fit | `2026-12-10_panel_labels.jpg` |
| Panel step strip after project reload | **FAIL (pre-existing)** — a device loaded from a saved project shows no strip; Bitwig logs `skia error: failed to compile skia shader: missing 'main' function`. A freshly inserted device draws it. Sound is unaffected. Same with the earlier build (`01eeb064…`) | Bitwig log |
| Revert, save/reopen status, stop/seek, duplicate device, Grid module, GENESIS.exe GUI, Anthropic models | **NOT RUN** this pass | — |

## 7. Bitwig 6.1.10 support (offline evidence, 2026-12-10)

Bitwig 6.1.10 is the newest stable release (6.2 is a public beta). Patchbay supports it through the
*Patchbay Maps: Bitwig 6.0 to 6.1.10* release (map packs 2.0.0-dev.15, tested by its author in 6.1.10
on Windows 11). The polarity builder at `9a0748c` has no 6.1.10 profile. Checks run against the signed
`Bitwig Studio 6.1.10-x64.msi` (SHA-256 `4b0288bb...89e7e2`, Authenticode valid, Bitwig GmbH),
unpacked with `msiexec /a` (not installed):

| Check | Result |
|---|---|
| `bitwig.jar` 6.1.10 SHA-256 | `7095e738b5b6e7dcf15c160f271d1ad6a729c0f189318329ad7df27c60fa4cb3` |
| `libs.jar` | identical to 6.1.7 (`f7b857c7...3885`) |
| Compile `genesis.nitro` and `genesis_grid.nitro` with each version's `NitroFile` (NitroBridge text-to-binary) | **byte-identical** output (`e7c1bd20...`, `a793b86d...`) |
| 6.1.10 `NitroFile` reader (NitroReadProbe) on the payloads embedded in the shipped `GENESIS.bwdevice` and `GENESIS Grid.bwmodule` | **accepted** (exit 0) |
| Document container of Bitwig's own modules | same header (`BtWg0003 0004`) in both versions |
| `Library/nitro-std`, `sksl-library` | same entries, same sizes (contents encrypted per release); `nitro-image`: 3 stock devices changed (eg_ahd, analogADSR, GateSyncOut), none used by GENESIS |
| Semantic/LLVM probe | **not run**: 6.1.10 re-obfuscated the internal classes the probe uses |

Conclusion: the same GENESIS device, Grid module and bridge are shipped for both versions; the
launcher accepts either exact jar set and, on 6.1.10, requires the `windows-6.1.10` map pack.
**Not host-tested in Bitwig 6.1.10** (insertion, audio, panel, recall remain live checks).


Latest versions checked 2026-12-10 (all supported by this build):

| Software | Latest | Notes |
|---|---|---|
| Bitwig Studio | 6.1.10 (6.2 is a public beta, not supported by Patchbay) | GENESIS accepts 6.1.10 and 6.1.7 |
| Patchbay | 0.36.0-dev.17; the zip on this PC is byte-identical to the current release asset (`801a300a...b11e2`) | unchanged requirement |
| Patchbay map pack for 6.1.10 | `patchbay-map-windows-6.1.10-2.0.0-dev.15.zip` (`b5d5a56c...82269`, matches the release SHA256SUMS); pack id `windows-6.1.10-map1`, `target_jar_sha256` = the 6.1.10 `bitwig.jar` above | launcher's `patchbay_map` check verified against the real pack |
| Framework: Nitro Devices | 1.3.0-dev.3 (ships inside the current Patchbay zip) | unchanged |
| loopMIDI | 1.0.16.27 (official page); installed on this PC | unchanged |

## 8. Bank over parameters (2026-12-10) — NOT host-tested

loopMIDI is no longer part of the production path. Bridge 0.3 declares no MIDI
ports and writes banks into the GENESIS device's hidden mailbox parameters
(bridge.md §3.1). Evidence so far is offline only:

| Check | Result | Label |
|---|---|---|
| Device DSP tests (6.1.7 compiler IR, llvmlite) with every frame delivered through the mailbox, plus partial/reordered batches, duplicate seq, bad checksum, recalled values | 26/26 pass | simulated |
| Bridge offline check (Proxy stubs): stream equals the encoder's symbols, checksum + seq per batch, one batch per scheduled task, older device refused, no MIDI | 23/23 pass | simulated |
| Service: send window opens early enough for the paced transfer | pytest pass | simulated |

Host checks still needed: see bridge.md §8 item 1. The rows above about note
inputs and loopMIDI (§6) describe the earlier 0.2 path.

