# host/nitro — native GENESIS Note FX device (planned)

Status: **empty by design.** No Nitro source, device document or build script
is checked in yet. Spikes A/B/C are BLOCKED (no Bitwig on the research machine),
and the only upstream note-device examples are not licensed for copying.
See [ADR 0001](../../docs/adr/0001-integration-strategy.md) and
[host-matrix](../../docs/host-matrix.md).

## What will live here

| Item | Purpose |
|---|---|
| `genesis_core.nitro` | One Nitro `component`: transport clock from the host `transport_component`, master Euclid, derived gates, bank sampling, held-note registry, `event_outport NoteEvent` with `channel` = lane − 1, trigger edge detection, snapshot slot validation and swap. |
| device document builder | Original code producing `GENESIS.bwdevice` (UUID, category Note FX, parameter atoms with the spec §2.1/§2.2 stable IDs as `preset_identifier`, trigger atoms, persistence pages). |
| `bitwig-project.json`-style manifest | Target version/platform, expected ports, preflight contract. |
| golden-vector adapter | Runs the compiled core offline (LLVM IR) against `tests/golden` vectors for parity with `core/`. |

Patterns to follow (observed in source, **reference only — do not copy**):

- Note output: `polarity/bitwig-devices` `devices/step-sequencer/step_sequencer.nitro`
  (`event_outport NoteEvent note_out`, `send_emplace … NOTE_ON/NOTE_OFF`, off before on).
- Transport port indices: `components/prism/prism_core.nitro` header comment.
- Triggers: `trigger_value_atom` → `event_inport void` (`devices/step-sequencer/build.py`,
  `modulators/gesture-loop/gesture_loop.nitro`).
- Persistence of large state: `data_array_component` pages with serial/format
  headers and all-pages-agree restore (`modulators/gesture-loop/`).
- Constraints: one core, ≤30 audio inports/≤3 audio outports, decimal atoms → audio
  ports, choice/bool atoms → value ports, no `mix()`/`clamp()`, explicit array init
  (`bitwig-devices-blueprint/docs/AUTHORING.md`).

## Toolchain (from upstream evidence; none installed here)

| Tool | Version | Evidence |
|---|---|---|
| Bitwig Studio (jars + bundled JRE used as compiler inputs; never committed) | 6.1.7 Windows x64; `bitwig.jar` SHA-256 `a5b30346…3367`, `libs.jar` `f7b857c7…5885` | `bitwig-devices/scripts/compiler_profiles.py` |
| Python | 3.12 x64 | `bitwig-devices-blueprint/docs/BUILD.md` |
| Rust + Cargo | 1.85+ (edition 2024), MSVC linker | same |
| JDK (`javac`) | 17+ (JDK 25.0.4.1 also satisfies the Patchbay mod build) | same; `Patchbay/docs/sdk/README.md` |
| Python packages | `skia-python==144.0.post2`, `llvmlite==0.50.0`, `jsonschema==4.26.0`, `scipy==1.18.1` (only those GENESIS actually needs) | `bitwig-devices/scripts/requirements-preflight.txt` |
| MIT library usable | `tools/nitro_ast` (Blake Bratcher, MIT) | `bitwig-devices*/tools/nitro_ast/LICENSE` |
| GPL tools (separate local tools only, never vendored) | `tools/host_compiler` (Nitro bridge), `tools/document_codec` | their `LICENSE` files |

No build command is given yet: it will be written only after the builder exists
and has been run against real local Bitwig jars.

## Licensing gate

Before any code lands here, record in `docs/third-party.md` how the device
document is produced: permission from the polarity author for their builders, or
an original builder (MIT `nitro_ast` + GPL tools invoked as external programs).
