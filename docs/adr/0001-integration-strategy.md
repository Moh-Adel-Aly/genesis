# ADR 0001 — Host integration strategy

- Status: **Proposed** (evidence from source reading only; all host spikes BLOCKED)
- Date: 2026-12-10
- Context docs: spec §3.1, §6, §7, §8; [host-matrix.md](../host-matrix.md); [third-party.md](../third-party.md)

## Context

GENESIS must emit four note streams from one transport-locked engine, expose
eight rotary Remote Controls and three trigger buttons, persist its active bank
in the project, and swap a privately generated snapshot atomically at a bar
boundary (spec §3, §7.5). The candidate paths are spec §7.5 (1) native Note FX,
(2) native Grid module, (3) CLAP note effect, (4) virtual MIDI bridge.

What the upstream sources establish (labels as in host-matrix):

1. Native Nitro **note generators already exist** and emit `NoteEvent`s through an
   `event_outport` with a `channel` field: polarity Step Sequencer, Chord Arp,
   Prism [src]. Live behaviour is mostly unverified upstream [doc].
2. They read host transport (playing, f64 beat time, beats/frame, bar length)
   per audio frame and schedule notes from absolute beat position [src] — the
   same model as spec §3 (no Java timers).
3. Native parameter atoms with stable `preset_identifier` strings, native trigger
   atoms feeding `event_inport void`, and `data_array_component` pages
   (60 × 256 `f32` in Gesture Loop) all persist with project/preset [src];
   recall of the array mechanism is claimed confirmed on Windows 6.1.7 [doc].
4. Patchbay only **registers** such device files (Framework: Nitro Devices); it
   has no Nitro SDK and no API to push data into a running Nitro instance [src].
5. No upstream shows a Java → Nitro runtime write path, Remote Controls pages
   defined by a custom device, or channel ≠ 0 routing [unk].
6. The device-building code (document graph builders, preflight scripts) in both
   polarity repos has **no license**; only `tools/nitro_ast` and `schemas` are MIT,
   and the compiler bridge / document codec are GPL-3.0 [src].

## Decision

**Preferred path: §7.5 option 1 — a single native Nitro Note FX device
("GENESIS") registered through Patchbay's Framework: Nitro Devices, with the
deterministic playback engine implemented in Nitro, and all AI/generation off
the audio engine in the Python companion service.**

Shape of the design (to be proven by spikes, not assumed):

- **Playback core (Nitro).** One core, per-frame `process`, transport from the
  `transport_component`; master Euclid, derived gates, bank sampling and a held-note
  registry; one `event_outport NoteEvent` writing `channel = lane channel − 1`
  (spec channels 1–4 → `NoteEvent.channel` 0–3, *if* Spike C shows Bitwig honours it).
- **Controls.** Eight native decimal/choice atoms with `preset_identifier` equal to
  the spec §2.1 stable IDs; three native `trigger_value_atom`s with the §2.2 IDs
  feeding `event_inport void` handlers; rising-edge/dedup logic in DSP.
- **Snapshot transfer (two candidates, Spike B chooses):**
  - **B1 — staged array pages.** Two slots of `data_array_component` pages (bank
    1,536 cells packed 3 × 7-bit per `f32` ≈ 512 floats + rules/header → 3–4 pages
    per slot). Every page carries `generationId`, page index, page count and a
    checksum; DSP accepts a slot only when all pages agree (the Gesture Loop
    validate-then-replace pattern), then swaps the active slot index at the scheduled
    bar. The writer is a Patchbay Java mod editing document values on Bitwig's
    document thread (pattern evidenced by OpenWig/Agent Bridge, not by us).
  - **B2 — recipe, not bank.** Because spec §4.1 makes the bank a pure function of
    PCG32 seed/stream + degree weights + transition factors + octave probability,
    transfer only the compact recipe (+ a bounded list of reviewer cell patches) through
    a small number of hidden parameter atoms or one array page, and let the DSP
    regenerate the inactive bank incrementally (bounded cells per block) before the
    reveal boundary. Requires bit-exact Nitro/Python parity via golden vectors.
- **Persistence.** Active snapshot persisted by the same array pages / atoms; pending
  candidates never persisted (spec §8).
- **Control plane.** Companion service (loopback HTTP, spec §6.3) ↔ Patchbay Java mod
  (polls service off the UI thread; posts document edits to Bitwig's document thread).
  If no Java write path exists, B2 via parameter atoms written by the mod or, last
  resort, by host automation/MIDI CC is the reduced variant.
- **Routing.** Note FX on a GENESIS source track → channel split → HW Instrument per
  synth ([routing.md](../routing.md)).

### Build-tool licensing constraint

GENESIS must not copy polarity's unlicensed builders. Options, in order:
(a) ask the author (Polarity / Robert Agthe) for a license or permission for
`devices/common/*.py` and `scripts/device_preflight.py`; (b) write an original
document builder in this repo, using only the MIT `nitro_ast` and `schemas`, and
the GPL `host_compiler` / `document_codec` only as **separate, locally built
tools** invoked by path (never vendored); (c) during private spikes only, run the
user's own local checkout of the blueprint as an external tool without committing
any of it. Record the choice in third-party.md before M2.

## Fallback triggers

| Trigger (observed in a spike) | Action |
|---|---|
| A: a Nitro note core with our graph cannot be inserted / produces no MIDI on a monitor on 6.1.7 | Retry with Step Sequencer (unmodified upstream build) to separate "our device" from "host". If upstream also fails → evaluate §7.5 (2) Grid module; if Grid also fails → (3) CLAP. |
| C: `NoteEvent.channel` ≠ 0 is dropped/normalised by Bitwig | Do not split by pitch range (lane ranges overlap, spec §4.4). Four separate device instances would each need their own copy of the engine and would break the single shared engine (spec F01, §7.4), so escalate to §7.5 (3) CLAP with explicit `clap_event_note.channel` (0..15, `free-audio/clap include/clap/events.h`). First re-test with a Note Receiver per synth in case only the Note FX Layer path drops channels. |
| A: Remote Controls cannot be defined/persisted for the custom device, or trigger atoms cannot be mapped | Try user-created remote pages saved in the device preset; then a Patchbay mod via the Inspector/Actions frameworks; if still impossible → CLAP (host-standard parameters). |
| B: no Java write path (neither parameter atoms nor array pages) reaches the running DSP, or writes are not atomic/bounded | Use B2 with values carried by automatable parameters; if the recipe cannot fit or parity fails → CLAP (shared-memory SPSC inside the plugin is then possible). |
| B: any write causes audio-engine recompilation, dropouts or graph rebuild during playback | Reject that write path (spec §7.3: no unsafe updates during playback). |
| (3) CLAP: Bitwig does not forward plugin-generated notes/channels to the next device | §7.5 (4) virtual MIDI bridge for engine testing only; requires explicit user acceptance; not the MVP. |

## Consequences

- Playback logic is written twice (Python reference in `core/`, Nitro in
  `host/nitro/`), so cross-language golden vectors (spec §4.5, §9 `tests/golden`)
  are mandatory. Polarity's LLVM-IR test approach (`tests/cold_recall_support.py`,
  `tests/grid_dsp_support.py`, reference only) shows DSP can be exercised offline
  with only the Bitwig jars present — not with Bitwig running.
- The product depends on an unofficial loader and reverse-engineered device format;
  every Bitwig update can break it. Pin exact Bitwig + jar hashes (host-matrix §1.2).
- Real-time guarantees are inside the Nitro core; the Java mod and service are never
  on the audio path.

## Unknowns blocking M0 (must be resolved by spikes)

1. Does Bitwig route `NoteEvent.channel` 1–3 (0-based) through Note FX Layer / Note
   Receiver channel filters / HW Instrument unchanged? (Spike C)
2. Can a Patchbay Java mod write parameter atoms and/or `data_array_component` values of
   a **running** Nitro device; latency, ordering and whether partial page updates are
   observable? (Spike B)
3. Does such a write trigger recompilation or a graph rebuild? (Spike B)
4. Can Remote Controls pages be defined for (or saved with) a custom Nitro device, and do
   trigger atoms behave as momentary mappable buttons? (Spike A, T22)
5. Is `process` per frame with sample-accurate `send_emplace` timing in practice? (T26)
6. Licensing of the device builder (above).
7. Is the audio engine a separate process (memory not shared with Java)? Inferred from
   upstream "audio-engine logs"; confirm in Task Manager during Spike A.

## Amendment 2026-12-10 — builder licence decision

GENESIS is a personal-use project and will not be sold or distributed (owner decision, 2026-12-10). On that basis the polarity device builder (`polarity/bitwig-devices` @ `9a0748c`, `polarity/bitwig-devices-blueprint` @ `bdc5341`, both without a licence file as re-checked via the GitHub API on 2026-12-10) is used **locally as an external tool only**:

- It runs from an out-of-repo clone pinned to the commits above; no polarity code is copied into this repository.
- This repository holds only GENESIS-authored Nitro source and build notes naming the builder commit used.
- If GENESIS is ever shared, this decision must be revisited first: obtain a licence from the author or replace the builder with one written on the MIT-licensed `tools/nitro_ast` and `schemas`.

Spike A step 1 (2026-12-10) passed with an upstream prebuilt Note FX device; see host-matrix §6.1.
