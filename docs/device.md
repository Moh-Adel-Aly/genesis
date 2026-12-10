# GENESIS device (M2): native Nitro Note FX

`host/nitro/genesis/` is the real GENESIS device for Bitwig Studio 6.1.7 (Windows x64):
a Note FX named **GENESIS**, UUID `834dbe83-ac35-5307-bd60-8201783f1f5f`, creator GENESIS.
It is a native port of the reference engine in `core/genesis_core` (render, gates, pitch,
bank, prng, starter, controls, triggers, statemachine, notes, transport). It needs no AI and
no service to play: a fresh device (or one whose saved state does not validate) builds
`starter_snapshot(seed=1)` itself and plays four lanes, Melody ch1, Pad ch2, Bass ch3 and
Counter ch4.

Status: **offline only.** Everything below was checked with the exact 6.1.7 compiler IR
(JIT-simulated) and the offline preflight. Nothing has run in Bitwig yet; see
[Real-host checklist](#real-host-checklist).

## Files

| File | Purpose |
|---|---|
| `host/nitro/genesis/genesis.nitro` | Engine: renderer, request state machine, held-note registry, latency stage, snapshot receive, persistence, panel lanes. The header documents the wire protocol, the status notes and the state layout. |
| `host/nitro/genesis/panel.sksl` | Status-only panel backdrop (blind UI, T17). |
| `host/nitro/genesis/build.py` | Document glue. It runs inside the pinned external builder copy and is never vendored. |
| `host/nitro/genesis/bitwig-project.json` | Manifest, preflight profile, control contract, recall-safety contract. |
| `host/nitro/genesis/test_dsp.py` | Simulated DSP tests: parity with `genesis_core` plus spec T-IDs. |
| `host/nitro/build-genesis.ps1` | Pinned-builder check, stage, tests, preflight, build, hash. Copies to `-OutDir` (default: the scratch `genesis-device-out`). It writes to `C:\BML-devices\genesis` only when `-Install` is passed. |
| `host/nitro/genesis-bank-spike/bank_protocol.py` | Shared wire protocol. Extended compatibly with v2 op codes (append-only). |

## Parameters

Each parameter atom's `preset_identifier` is the stable spec ID, so the extension writes
`Device.setDirectParameterValueNormalized("CONTENTS/<id>", x)`. Values are normalized 0..1 at
the host boundary.

| Stable ID | Atom / widget | Range (native) | Default | Core port |
|---|---|---|---|---|
| `rhythm.density` | decimal 289 / knob | 0..1 (%) | 0.4375 | `density` (audio) |
| `rhythm.steps` | integer 394 / number field | 4..32 | 16 (norm. 0.4286) | `steps` (i32) |
| `rhythm.rotation` | decimal 289 / knob | 0..1; index = round(x(steps−1)) | 0 | `rotation` |
| `rhythm.division` | indexed 180 / popup 1714 | 1/32, 1/16T, 1/16, 1/8T, 1/8, 1/4, 1/2 | 1/16 (norm. 1/3) | `division` (i32) |
| `lane.bass.activity` | decimal / knob | 0..1 | 0.65 | `bass_activity` |
| `lane.pad.activity` | decimal / knob | 0..1 | 0.35 | `pad_activity` |
| `lane.counter.activity` | decimal / knob | 0..1 | 0.25 | `counter_activity` |
| `generation.variation` | decimal / knob | 0..1 | 0.5 | `variation` |
| `action.ai_rhythm` | decimal / small knob | 0..1 level, rising edge ≥ 0.5 | 0 | `act_rhythm` |
| `action.new_melody` | decimal / small knob | 0..1 level | 0 | `act_melody` |
| `action.new_composition` | decimal / small knob | 0..1 level | 0 | `act_composition` |
| `action.revert` | decimal / small knob | 0..1 level | 0 | `act_revert` |
| `action.ai_rhythm.press` | trigger 239 / button 1880 | click | – | `press_rhythm` (event) |
| `action.new_melody.press` | trigger / button | click | – | `press_melody` |
| `action.new_composition.press` | trigger / button | click | – | `press_composition` |
| `action.revert.press` | trigger / button | click | – | `press_revert` |
| `setup.genre` | indexed / popup | 14 genres (§2.3 order) | Melodic Techno | `setup_genre` |
| `setup.key` | choice / list (C, C#, … B) | 12 entries | C | `setup_key` (position 0..11) |
| `setup.scale` | indexed / popup | Natural Minor, Major, Dorian, Phrygian, Lydian, Mixolydian, Locrian, Harmonic Minor, Melodic Minor, Minor Pentatonic, Major Pentatonic, Active scale | Natural Minor | `setup_scale` |
| `setup.phrase_bars` | indexed / popup | 2, 4, 8, 16 | 4 (norm. 1/3) | `setup_phrase` |
| `setup.pad_voices` | choice / list (1, 2, 3) | 3 entries | 1 | `setup_pad_voices` (position 0..2) |
| `lane.melody.latency_ms` | choice / list, 5 ms steps | −100..+100 ms (41 entries) | 0 ms | `latency_melody` (position i = 5·i − 100 ms) |
| `lane.pad.latency_ms` | choice / list, 5 ms steps | −100..+100 ms (41 entries) | 0 ms | `latency_pad` (position i = 5·i − 100 ms) |
| `lane.bass.latency_ms` | choice / list, 5 ms steps | −100..+100 ms (41 entries) | 0 ms | `latency_bass` (position i = 5·i − 100 ms) |
| `lane.counter.latency_ms` | choice / list, 5 ms steps | −100..+100 ms (41 entries) | 0 ms | `latency_counter` (position i = 5·i − 100 ms) |

- Discrete parameters are native integer or indexed atoms, so they snap.
- Trigger atoms cannot be mapped to controllers or written by the extension. Each action
  therefore also has a mappable 0..1 level parameter. A press fires once on the rising edge at
  ≥ 0.5 and re-arms below 0.5 (T14). A level that is already high on the first frame does not
  fire, matching `triggers.MomentaryTrigger`.
- Setup values are read by the extension for the next request. The device reads them only to
  mark a pending request stale and to refuse single-domain requests when key, scale or length
  differ (§2.3).
- **Remote Controls page:** not built. The pinned builder has no support for writing one, so
  you create the page yourself in Bitwig (docs/routing.md §3).

## Snapshot transfer (bank protocol v2)

The protocol is the bank spike's note-stream framing (BEGIN, LEN, DATA, CK, COMMIT, with the
same velocities and checksum rule). It is extended only with new op codes, documented in the
`genesis.nitro` header and in `bank_protocol.py`:

- **META, velocities 65..96:** the snapshot meta block (608 7-bit values, `META_FIELDS`),
  placed after LEN and before DATA. The checksum covers META first, then the cells.
- **ID chunk, velocities 97..99, and SET_ID, velocity 100:** assign the instance id.
- **QUERY, velocity 101:** the device answers with its instance id (status keys 30..32).
- **Legacy frames** (no META) are still accepted. They mean "active parameters with a new bank",
  and the bank swaps at the next bar.

The device has three realtime slots: active, previous (for Revert) and staged. A fourth
scratch slot only validates recalled state. Incoming frames always write the staged slot.
Meta token 0 means a direct load at the next bar. Tokens 1..126 must match the request in
WORKING, or the frame is refused with status 7. A frame whose constraints differ from the
active snapshot is refused with status 6. A READY result commits at the first phrase boundary
at or after `max(arm + P, now)`.

### Status notes

Status notes go out on MIDI channel 16, which is why channel 16 is never a lane channel.

| Keys | Meaning |
|---|---|
| 1–5 | Frame result: accept, bad checksum, bad length, bad sequence, bad frame. Same as the spike. |
| 6–9 | Frame refused: constraints differ, stale or foreign token, other instance id, invalid meta. |
| 10 | Commit. |
| 11 | Revert. |
| 12 | Revert refused: no previous snapshot. |
| 13 | Restored from saved state. |
| 14 | Instance id set. |
| 15 | Revert scheduled. |
| 16 | Press rejected. Velocity 1 = no pitch degree; velocity 2 = key/scale/length change needs New Composition. |
| 17 | Timeout. |
| 18 | Controls changed too often (press again). |
| 20–22 | Press accepted. |
| 24–26 | Job dispatched. Velocity = token. |
| 27 | Job cancelled. Velocity = token. |
| 28 | Result ready. Velocity = token. |
| 30–32 | Instance id chunks. |

## Commit, notes and transport

- **Commit:** all four lanes swap together at the commit tick, with a new phase origin.
- **Held-note registry** (`notes.py` semantics):
  - Note-offs are scoped and sent before note-ons on the same tick.
  - There are no orphan offs.
- **Stop, seek and loop wrap** release every held note (T15).
- **Per-lane latency offsets** (T30): chosen from a list in 5 ms steps (−100..+100 ms; changed 2026-12-10 from 1 ms number fields so the value is picked from a list instead of dragged).
  - Samples = `(2·ms·sr + 1000) // 2000`.
  - The output stage looks ahead by the largest negative offset (≤ 100 ms).
  - A per-wire `cp_last` guard means an early-sent event never crosses a commit or stop.
- **Knob turns** apply at the next master step (density, rotation, activity) or at the next bar
  (steps, division), relative to the phase origin. This is checked tick-for-tick against
  `genesis_core.transport.Engine`.
- **Overrides:** AI Rhythm, New Composition and direct loads release the knob overrides at
  their commit. New Melody keeps them.

## Persistence

State is stored in 19 native data arrays (`GENESIS_STATE_V1_P00..P18`, 256 floats each), wired
`saved0..18` → array → `restore0..18`. This is the feedback pattern used by upstream
gesture-loop and the bank spike.

Contents: the active snapshot and the previous snapshot (meta + cells each), override flags and
values, the origin bar, the revision, the instance id and both checksums.

Recall:

- A recalled state is validated completely before adoption: page headers, serial, ranges,
  checksums, and a full `decode_slot` in the scratch slot.
- Anything corrupt or partial is ignored, so the device plays the starter.
- The device's own echo is ignored.
- The state is saved after every commit, revert, override latch change and id change. It is
  never saved at startup.

**Instance id (T23):** the device has no entropy source, so its id is 0 ("accept any") until
the extension assigns one with SET_ID. The id is persisted. Duplicating a device (Ctrl+D)
copies the id, so the extension must detect duplicates (QUERY) and re-assign.

## Blind UI (T17)

The panel lanes carry only:

- the active master step strip (pattern bits of the active schedule)
- the current step
- the request status: idle, queued/armed/ready, working, error
- the target bar
- flags: playing, previous available, revert pending, receiving

Staged pitches, patterns and values are never sent to the panel.

## Tests (simulated, offline)

| Suite | Result |
|---|---|
| `host/nitro/genesis/test_dsp.py` (exact 6.1.7 IR, JIT) | 23 tests, all pass |
| `host/nitro/genesis-bank-spike/test_dsp.py` (unchanged spike, extended protocol) | 23 pass |
| `tests/unit/test_bank_protocol.py` + `tests/integration/test_host_delivery.py` | 37 pass |

What `host/nitro/genesis/test_dsp.py` covers:

- **Parity** with `genesis_core.render` (tick, pitch, lane/channel, velocity, duration):
  starter, golden fixtures, 14 randomized snapshots, 8 randomized knob overlays, a 16-bar
  phrase.
- **Knob-apply timing** against `transport.Engine`.
- **Legacy v1 frame** handling.
- **Spec T-IDs:** T01, T02 (partial: 2 instances × 3 loops), T07, T08, T11, T14, T15, T16,
  T17, T23, T29, T30 (exact shift, and across a tempo change).
- **Fuzz:** no NaN, no illegal MIDI.

Run everything with `host\nitro\build-genesis.ps1`. Offline preflight result: **PASS**, both
for the upstream gate (`bitwig-6.1.3-note-hybrid`, ready-for-controlled-host-test) and for the
6.1.7 `NitroFile` reader.

## Deviations and limits

- **Render warm-up:** the schedule renders incrementally in about 30 frames (≈1 ms at 48 kHz).
  A knob or commit swap waits until its render is ready, so it can land late by at most that
  long after a change.
- **Lookahead across tempo changes:** events inside the ≤ 100 ms lookahead window around a
  tempo change are placed with the tempo known when they were rendered, because Nitro has no
  future tempo map. Outside that window, placement is exact.
- **Limits:**
  - At most 4 counter transforms per lane.
  - Range bounds are limited to −8192..8191.
  - Snapshots up to 6,144 cells (16 bars).
  - Lane channels 1..15; channel 16 is reserved for status.
- **First-frame high level:** a level that is already high on the first frame never fires.
- **Instance id** is 0 until SET_ID (see above).
- **No Remote Controls page**, because the builder has no support for one.
- **Status notes share the note output** (spike design). A downstream router must drop
  channel 16.

## Real-host checklist

None of these have been run in Bitwig yet. All of them need Bitwig 6.1.7.

1. **Device loads.** The device registers after a Bitwig restart, loads as a Note FX and shows
   the panel. Check the layout: knobs, buttons, setup column, and that the status strip
   renders.
2. **Starter playback.** With Monitor ON, the four lanes play the starter on ch1–4 with no
   service running. Play/stop leaves no stuck notes.
3. **Parameters by ID.** `CONTENTS/<id>` writes from the extension reach every parameter in
   the table above. Integer and choice parameters snap. Normalized division and phrase values
   map to the expected index.
4. **Level parameters.** The 0..1 action levels are mappable to a controller. Trigger buttons
   fire on click.
5. **Frame delivery.** A v2 frame sent through the parameter mailbox (production, bridge.md §3.1) or the note input (tests) is accepted (status 1), then
   READY, then committed at the phrase boundary. A legacy frame swaps at the next bar.
6. **Persistence (T16).** Save and reopen a project: the device restores the active and
   previous snapshot (status 13) and Revert returns to the previous one. A duplicated device
   reports the same id.
7. **Transport (T15).** Stop, seek and loop wrap release notes. Behaviour during a tempo change
   and per-lane latency is correct (T30, measured with a MIDI monitor).
8. **CPU.** Measure realtime cost, especially at render frames and at large `MAX_TICKS_PER_FRAME`
   seeks. State size is about 361 KB per instance.
