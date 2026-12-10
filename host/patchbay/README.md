# host/patchbay — Patchbay integration (planned)

Status: **empty by design.** No Java code is checked in. Writing mod code needs
obfuscated Bitwig names from a local `bitwig.jar`, which this machine does not
have, and the Java → running-device write path is unproven
([ADR 0001](../../docs/adr/0001-integration-strategy.md), unknowns 2–3).

## What will live here

1. **Device registration (no code).** Install notes for Patchbay's
   *Framework: Nitro Devices* (`custom-device-registrar` 1.3.0-dev.3, needs
   Patchbay ≥ 0.36.0-dev.11): add the folder holding `GENESIS.bwdevice` under
   Tools → Device Folders. Source: `Patchbay/frameworks/custom-device-registrar/README.md`.
2. **Control-plane mod `genesis-bridge` (only if Spike B proves a write path).**
   - Polls the companion service (`127.0.0.1`, token, spec §6.3) on its own thread,
     never on Bitwig's UI or audio threads.
   - Hands validated, immutable candidate bytes to Bitwig's document thread, which
     writes the inactive slot of the GENESIS device (parameter atoms or
     `data_array_component` pages). The DSP, not Java, decides the swap.
   - Uses frameworks where they apply (Patchbay rule): Settings for service URL /
     mode, Notifications for status, Inspector for setup rows. No hooks of its own on
     builders those frameworks cover.
   - Within the JVM, a bounded SPSC queue (e.g. JCTools `SpscArrayQueue`, Apache-2.0)
     between the poller and the document-thread task. No shared memory with the DSP is
     assumed.
3. `mod.json`, sources and a build script — written from Patchbay's modder guide
   (`docs/sdk/writing.md`, `docs/sdk/building.md`) once a real jar is available.

Threading facts to respect (from upstream docs): hooks run on the calling Bitwig
thread and must be short and exception-safe; framework callbacks run on Bitwig's UI
thread; `bml.api.Settings` reads are safe on any thread and are per-install (not
per-project, so not usable for spec §8 project state). OpenWig (GPL, reference
only) marshals document edits onto the document thread with a timeout.

## Toolchain (from upstream evidence; none installed here)

| Tool | Version | Evidence |
|---|---|---|
| JDK | **25.0.4.1**, compile with `javac --release 21` | `Patchbay/docs/sdk/README.md`, `docs/sdk/building.md` |
| Patchbay mod kit | `bml-api.jar`, `bml-modkit.jar` from the Patchbay 0.36.0-dev.17 release (`modkit\`) | `Patchbay/docs/sdk/README.md` |
| Compile jar | generated locally from the installed `bitwig.jar` by `bml-modkit compile-jar` (never committed) | `docs/sdk/building.md` line ~49 |
| Reference Bitwig names | 6.1.4 (`"bitwig_version": "6.1.4"`), remapped to 6.1.7 by map packs; or write against 6.1.7 and support only 6.1.7 | `Patchbay/docs/sdk/README.md` "Facts to keep in mind" |
| Python 3 + PowerShell 7 | for Patchbay's offline check (`prepare-mod.cmd`, `PREPARE_OK`) | same |
| Runtime | Bitwig's bundled Java (or Java 21+) runs Patchbay | `Patchbay/tools/release/INSTALL-windows.md` |

No code skeleton is provided: Patchbay's example mod (`docs/sdk/writing.md`,
"Device: Show Device Name") is MIT but unrelated to GENESIS, and any real mod needs
names verified against the installed jar.
