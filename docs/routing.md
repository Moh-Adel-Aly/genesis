# Routing and Remote Controls

Status: **design, not host-verified.** Every Bitwig-side step below is to be
proven in Spike C / T13 / T22 ([tests/host/README.md](../tests/host/README.md)).
Bitwig features named here come from the official user guide (spec §12 refs 5–8)
and are labelled [doc]; GENESIS-specific behaviour (custom Nitro device emitting
channels 1–4) is [unk] until Spike C.

## 1. Lanes and logical channels

| Lane | Logical MIDI channel (default, configurable, unique) | `NoteEvent.channel` in Nitro (0-based) | Range (spec §4.4) | Voices |
|---|---|---|---|---|
| Melody | 1 | 0 | 60–83 | 1 |
| Pad | 2 | 1 | 48–83 | 1 default, up to 3 |
| Bass | 3 | 2 | 36–59 | 1 |
| Counter | 4 | 3 | 60–95 | 1 |

Matches `DEFAULT_CHANNELS` in `core/genesis_core/types.py`. The logical channel is
kept until the split; the physical channel on each synth is set independently on
its HW Instrument (spec §7.4).

## 2. Signal chain (preferred design)

```
[GENESIS track]  (instrument track, no instrument, output: none / not to hardware)
   GENESIS (Nitro Note FX) ── emits ch1..ch4 note events only
        │
        ├── Option A: Note FX Layer inside the GENESIS track
        │       layer "Melody":  Note filter = ch 1 → HW Instrument (port X, phys ch a)
        │       layer "Pad":     Note filter = ch 2 → HW Instrument (port Y, phys ch b)
        │       layer "Bass":    Note filter = ch 3 → HW Instrument (port Z, phys ch c)
        │       layer "Counter": Note filter = ch 4 → HW Instrument (port W, phys ch d)
        │
        └── Option B: one track per synth
                [Synth n track] Note Receiver (source = GENESIS track, channel filter = n)
                                → HW Instrument (port, physical channel)

[Drum machine track]  — untouched; not fed by GENESIS; transport sync unchanged.
```

Rules:

1. Only the four HW Instrument devices send to hardware. The GENESIS track's own
   note output must not reach any hardware port (no direct track note output).
2. Each HW Instrument receives exactly one lane (one channel filter). No layer or
   receiver passes "all channels".
3. GENESIS never emits CC, program change, clock or transport messages (spec §5.2);
   it never sends global all-notes-off to other devices (spec §4.5).
4. No feedback: synth MIDI outputs and controller inputs are not routed back into
   the GENESIS track's note input. The controller used for Remote Controls is a
   controller-extension/Remote-Control mapping, not a note input to the GENESIS
   track. If a synth echoes MIDI thru on the same interface, disable MIDI thru on
   the synth or exclude that port from track inputs.
   The GENESIS Bridge controller (0.3) has no MIDI ports and the GENESIS track needs
   no MIDI input (track input "No input"): AI banks arrive through the device's hidden
   mailbox parameters (bridge.md §3.1). No loopMIDI / virtual ports are needed; the
   optional test ports (GENESIS Monitor, Melody, Pad, Bass, Counter) are for tests only.
5. The drum machine keeps its existing track and clock configuration; it is not on
   any HW Instrument port that GENESIS targets. Verify by monitoring its port during T13.
6. Option A is preferred (single track, single save). Option B is the fallback if
   Note FX Layer filtering of a custom device's channels fails, or for separate
   mixer tracks per synth.

Verification fixture (T13): replace each HW Instrument destination with a software
MIDI loopback port (Windows MIDI Services loopback or loopMIDI) read by a MIDI
monitor; one monitor per lane plus one on the drum machine port.

## 3. Remote Controls page (one page, spec F07, §2.1, §2.2)

Parameter IDs are the stable host IDs (native `preset_identifier` values in the
Nitro device; spec §2.1 requires they never change). Values are normalized 0..1
at the host boundary.

| Remote slot | Stable ID | Label | Type | Default (normalized) |
|---|---|---|---|---|
| 1 | `rhythm.density` | Density | continuous | 0.4375 |
| 2 | `rhythm.steps` | Steps | discrete 4–32 (29 values) | 0.4286 (16 steps = (16−4)/28) |
| 3 | `rhythm.rotation` | Rotation | discrete 0..steps−1 | 0.0 |
| 4 | `rhythm.division` | Division | enum 7 values (1/32 … 1/2) | index 2 = 1/16 (0.3333 if index = round(6x); exact enum normalization to be fixed in `contracts/`) |
| 5 | `lane.bass.activity` | Bass Act | continuous | 0.65 |
| 6 | `lane.pad.activity` | Pad Act | continuous | 0.35 |
| 7 | `lane.counter.activity` | Ctr Act | continuous | 0.25 |
| 8 | `generation.variation` | Variation | continuous | 0.50 |

Triggers (momentary; rising edge at ≥0.5, re-arm below 0.5; repeated highs ignored):

| Button | Stable ID | Label |
|---|---|---|
| 1 | `action.ai_rhythm` | AI Rhythm |
| 2 | `action.new_melody` | New Melody |
| 3 | `action.new_composition` | New Composition |
| 4 | `action.revert` | Revert (next-bar swap to previous snapshot, F13) |

Per-lane output latency offset (F14): setup parameter per lane, −100..+100 ms, default 0, stored with routing; not on the Remote Controls page.

Mapping notes:

- Bitwig Remote Controls pages hold eight controls; the four triggers (three generation actions + `action.revert`, spec v1.1) are mapped
  directly as device parameters (controller buttons via MIDI learn or a controller
  extension), not as a second remote page, unless Spike A shows a page is the only
  persistent route. [unk]
- Whether the Nitro device can ship a predefined page is unknown (upstream Blueprint
  log reports "missing factory remote controls"). Plan: user-created page saved in
  the GENESIS preset; verify recall in T16/T22.
- Discrete parameters must snap (T22). Soft takeover / pickup is a host/controller
  setting; test both absolute and relative encoders.
- No mixer, mute, solo, volume or lane enable controls are exposed (spec F07).
- Spec §2.1 lists `rhythm.rotation` default 0 and normalized rotation retained when
  steps change; the device stores the normalized value, not the index.
