# Real-host acceptance procedures (manual)

Status: **all procedures BLOCKED** — written 2026-12-10 on a machine without
Bitwig Studio. Nothing here has been executed. A procedure is only "passed"
when its evidence checklist is complete and recorded in
[docs/host-matrix.md §6](../../docs/host-matrix.md).

These are `host` tests (real Bitwig), not `simulated`. Spec test IDs are named
in each heading. Upstream procedure basis: polarity
`bitwig-devices/docs/BITWIG-TESTING.md` and
`bitwig-devices-blueprint/docs/BITWIG-TEST.md` (reference only, not copied).

## 0. Common preconditions

1. Windows x64 with **Bitwig Studio 6.1.7**. Record Help → About and
   `Get-FileHash -Algorithm SHA256` of `bin\bitwig.jar` and `bin\libs.jar`;
   compare with host-matrix §1.2 expected hashes.
2. **Patchbay 0.36.0-dev.17** unpacked to its own folder; Maps page says the
   installed Bitwig is supported; **Framework: Nitro Devices** ticked. Record map
   pack id/version and framework version.
3. A **separate test project** (never the user's live set) and, if possible, a
   separate Bitwig user profile. Back up `%LOCALAPPDATA%\BML\mods\custom-device-registrar\config.json`
   and record its SHA-256 before changing Device Folders.
4. A dedicated scan folder holding only the artifact under test (one build per
   device UUID; never scan a folder containing two builds of the same UUID).
5. MIDI observation: four software loopback ports (Windows MIDI Services loopback
   endpoints, or loopMIDI) + a monitor that logs timestamp, port, channel, status,
   note, velocity (MIDI-OX, or a small `mido`/`python-rtmidi` logger). One extra
   monitor on the drum machine's port.
6. Audio: 48 kHz, 128-sample buffer for timing tests; record driver and device.
7. After every session: close Bitwig, restore the registrar config byte-for-byte,
   verify its hash, remove temporary scan folders.

Every run records: date, host build + jar hashes, Patchbay + map pack + framework
versions, artifact SHA-256 (and its offline preflight report status), exact steps
performed, observed result, Bitwig/engine log excerpts for errors, screenshots.

## Spike A — native device and remote mapping (spec §7.2)

Preconditions: §0; offline-built minimal artifacts per `host/nitro/README.md`:
(A1) an unmodified upstream note generator build (polarity Step Sequencer for
6.1.7) as host control; (A2) a minimal GENESIS Nitro Note FX with one normalized
decimal parameter `rhythm.density`, one trigger `action.ai_rhythm`, emitting
MIDI 60 on every quarter while playing.

1. Register the scan folder in Patchbay → Tools → Device Folders; Load.
2. In the test project, insert A1 on an instrument track followed by a HW
   Instrument to loopback port 1. Press play. Confirm notes in the monitor.
   (Separates host problems from GENESIS problems.)
3. Replace A1 with A2. Confirm in the monitor: note-on 60 each beat, matching
   note-offs, velocity 1–127, channel as emitted. Stop transport: no hanging note.
4. Create a Remote Controls page on A2 with `rhythm.density` on slot 1. Map a
   hardware knob (or a virtual controller) to it. Move it: parameter readback
   changes; automation lane records it.
5. Map a controller button (CC) to `action.ai_rhythm`. Press once; hold high for 2 s
   sending repeated CC 127; release. Device must count exactly one rising edge
   per press (expose a debug counter via the panel or a note).
6. Save project; quit Bitwig fully (all processes); relaunch through Patchbay;
   reopen. Before touching anything: density value, remote page, mapping and
   trigger mapping are intact.
7. Save a device preset; insert it fresh; repeat check 6 on the preset.
8. Note in Task Manager whether an audio-engine process separate from the GUI exists.

Evidence checklist A: [ ] versions/hashes [ ] artifact SHA + preflight PASS
[ ] browser + inserted screenshots [ ] A1 monitor log [ ] A2 monitor log
[ ] remote page screenshot [ ] automation screenshot [ ] trigger edge count log
[ ] reopen readback (project) [ ] reopen readback (preset) [ ] process list
[ ] log errors (or "none").

## Spike B — real-time bank transfer (spec §7.3)

Preconditions: §0; Spike A passed; a test device with two slots (A plays MIDI 60,
B plays MIDI 67) and a debug Java mod or tool that writes slot B. Write paths to
try in order (ADR 0001): parameter atoms; `data_array_component` pages; recipe-only.

1. Play A. While A plays, write B (pitch + header + checksum) through the chosen path.
2. Schedule swap at bar N+1. Monitor: last 60 before bar N+1, first 67 exactly at
   bar N+1 (compare to bar grid timestamp), never a mixed/partial pattern.
3. Repeat with four lanes and a 1,536-cell bank with hash; corrupt one page
   deliberately: swap must be refused, A continues.
4. Repeat while turning a knob continuously; while writing faster than one
   candidate per bar (queue saturation); with stop, seek, loop wrap during
   staging; after duplicating the device (no cross-instance write); during
   offline bounce (bounce uses saved active bank only); after killing the service.
5. Watch for recompilation, audio dropouts, graph rebuilds or engine log errors at
   every write.

Evidence checklist B: [ ] write path + source file/line [ ] swap timing log
[ ] corrupted-page refusal log [ ] knob-while-staging log [ ] saturation log
[ ] stop/seek/loop logs [ ] duplicate-instance log [ ] bounce file hash
[ ] service-kill log [ ] dropout/xrun observation [ ] log errors.

## Spike C — Grid and four-channel routing (spec §7.4), also T13

Preconditions: §0; a test device emitting a fixed pattern on `NoteEvent.channel`
0, 1, 2, 3 (one distinct pitch per lane); routing per [docs/routing.md](../../docs/routing.md).

1. Build Option A (Note FX Layer + channel filters → four HW Instruments → four
   loopback ports). Play 8 bars.
2. Each monitor must show only its lane: correct channel (logical or remapped
   physical), pitch range, no duplicates; drum-machine monitor shows no GENESIS traffic.
3. Repeat with Option B (Note Receiver + channel filter per track).
4. Check for feedback: route a synth's MIDI out back in deliberately disabled;
   confirm GENESIS track has no note input from hardware.
5. Grid: feed GENESIS into a Note Grid; confirm per-channel notes arrive and a held
   pitch change does not retrigger gate.

Evidence checklist C/T13: [ ] routing screenshots (A and B) [ ] 4 lane logs + drum
log [ ] channel → port table observed [ ] duplicate count = 0 [ ] pad voice cap
obeyed [ ] Note Grid screenshot/log.

## T16 — host reopen with service off

1. With a committed non-starter bank playing, save, quit Bitwig, stop the companion service.
2. Relaunch through Patchbay, reopen; do not touch controls. Play 8 bars into monitors.
3. Compare monitor events with the reference renderer output for the saved
   snapshot (`tests/golden`): identical tick/pitch/velocity/channel.
4. Remote Controls page and IDs unchanged; buttons show service-unavailable status,
   playback unaffected.

Evidence: [ ] monitor log [ ] reference diff = empty [ ] remote page screenshot
[ ] status screenshot.

## T20 — realtime soak

1. 48 kHz / 128 samples. Record a baseline 60 min with the routing but GENESIS
   bypassed (DSP load, xruns, memory of Bitwig + engine processes).
2. Run 60 min at 120 BPM, then 60 min at 150 BPM, with generation requests every
   ~2 min (mix of the three triggers) and occasional knob moves.
3. Record xruns, stuck notes (monitor held-note count at end = 0), missed committed
   boundaries (commit log vs. bar grid), memory every 5 min.

Evidence: [ ] baseline metrics [ ] run metrics [ ] stuck-note count [ ] boundary
log [ ] memory curve.

## T22 — hardware remotes

1. Map all eight Remote Controls to hardware encoders; map three buttons to triggers.
2. Sweep each control fully: discrete params (steps, rotation, division) snap; no
   values outside range; automation records.
3. Test absolute and relative encoders; soft takeover/pickup if offered.
4. Press each trigger: exactly one job per press; hold: no retrigger; press a
   different trigger while one is in flight: newest supersedes (spec §2.2).
5. Confirm no MIDI feedback loop (controller LEDs/feedback do not re-enter as notes).

Evidence: [ ] mapping screenshot [ ] sweep log per control [ ] trigger/job log
[ ] encoder-mode notes [ ] feedback check.

## T26 — native note output timing

1. Device emits notes on a known grid (e.g. every 1/16) at 120 BPM.
2. Internal: route into a Bitwig instrument rendering a click; bounce offline and
   measure onset sample positions vs. theoretical positions (expected within host
   sample-offset precision).
3. External: loop a hardware MIDI out → MIDI in (or loopback) and record
   timestamps; report latency/jitter distribution separately (not attributed to
   GENESIS DSP).

Evidence: [ ] bounce file + analysis script output [ ] external latency histogram
[ ] buffer/sample-rate settings.
