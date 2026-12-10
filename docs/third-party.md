# Third-party references

Status: M0 research, 10 December 2026. Nothing below has been copied into this
repository yet. "Copy allowed" is a license reading, not legal advice; re-check
before any actual reuse and record the exact file + commit next to the copied code.

Commits were read with `git clone --depth 1` (core four) or `gh api
repos/<r>/commits/<default branch>` (others) on 2026-12-10. Licenses come from
the repository's `LICENSE` file or GitHub's SPDX detection, as noted.

## Core upstreams (inspected in source)

| Repo | Commit (date) | License | Intended use in GENESIS | Copy allowed? |
|---|---|---|---|---|
| https://github.com/shaboogen-dev/Patchbay | `4756a2178276068d488fcde3725eaa6c0ad57e5e` (2026-11-24, `main`, also tag `maps`); latest loader tag `0.36.0-dev.17` = `2dd780331657a2ef41c326143e8c8a7c836c5cd4` | MIT (`LICENSE`, "Copyright (c) 2026 shaboogen"); Themes framework notice in `THIRD_PARTY_NOTICES.md` | Runtime mod loader; **Framework: Nitro Devices** (`frameworks/custom-device-registrar`) to register the GENESIS `.bwdevice`; mod kit (`bml-api.jar`, `bml-modkit.jar`) for an optional Java control-plane mod; frameworks (Settings, Inspector, Notifications) for setup UI/status. | Yes, with MIT notice. Never ship Bitwig jars or anything derived from them. |
| https://github.com/polarity/bitwig-devices | `9a0748c54d90ad325a781d075e8d60aebdc294b3` (2026-11-30) | **No root license** (GitHub SPDX: none). Sub-licenses: `schemas/LICENSE` MIT (Robert Agthe), `tools/nitro_ast/LICENSE` MIT (Blake Bratcher), `tools/document_codec/LICENSE` GPL-3.0, `tools/host_compiler/LICENSE` GPL-3.0 | Reference for native Note FX/note generators (`devices/step-sequencer`, `devices/chord-arp`, `components/prism`), transport ports, trigger atoms, `data_array_component` persistence (`modulators/gesture-loop`), offline preflight/cold-recall test method. | **Device sources, builders (`devices/common/*.py`), scripts and tests: NO** (all rights reserved by default). `schemas/` and `tools/nitro_ast/`: yes (MIT). `document_codec`, `host_compiler`: GPL-3.0, reference or separate local tool only, not copied. |
| https://github.com/polarity/bitwig-devices-blueprint | `bdc5341ccfc8cf4fa87e28e9b7f818a1fdca88e0` (2026-11-17) | **No root license** (SPDX: none). Same MIT/GPL sub-licenses for `tools/nitro_ast`, `tools/document_codec`, `tools/host_compiler` | Build/preflight procedure (`docs/BUILD.md`), authoring rules (`docs/AUTHORING.md`), controlled host test (`docs/BITWIG-TEST.md`). Audio FX example only. | Blueprint Gain, `devices/common/*.py`, `scripts/*`: **NO** without permission from the author. `tools/nitro_ast`: yes (MIT). GPL tools: reference / separate local tool only. |
| https://github.com/Axyom/openwig | `0aefa84a94e4dbf8698a986fa25caf115e4e4201` (2026-11-29) | GPL-3.0 (`LICENSE`) | Reference only: evidence that a Patchbay mod can edit the live document (device parameters, model fields) by dispatching onto Bitwig's document thread (`mods/openwig/src/io/github/axyom/openwig/Bootstrap.java`, `onDocumentEvent`). | **No** (GPL-3.0; AGENTS.md rule). Not a runtime dependency. |

## Additional repos found useful (metadata checked, not cloned unless stated)

| Repo | Commit | License | Intended use | Copy allowed? |
|---|---|---|---|---|
| https://github.com/shaboogen-dev/Mods | `25e291df5bb8e21792af7fa21f37f7eb598fcae8` | MIT | Example Patchbay mods; `configurable-remote-control-pages/README.md` shows a mod interacting with Remote Controls pages (stored as device property ID 16001). Reference for Spike A remote-page work. | Yes (MIT), per file. |
| https://github.com/polarity/bitwig-mods | `8c871af0055ef8172454abbfae441ba651a78cab` | MIT | `agent-bridge/` (MIT alternative to OpenWig: document-model bridge with `device_parameter_set`, see `agent-bridge/COVERAGE.md` row DE-01) — candidate pattern for a Java control-plane mod that writes device parameters. | Yes (MIT), per file. Check each mod folder for its own notice. |
| https://github.com/arius77R/patchbay-launcher | `07353d94544d013f2a45cdbf5ec1dec589f99fe5` | MIT | Optional user-facing installer for Patchbay + device folders (packaging, §8). | Yes (MIT). |
| https://github.com/bitwig/bitwig-extensions | `35a3bc35f6e69da01137d1923f4c9f3636b21336` | MIT | Official controller-extension examples: how Remote Controls pages, `NoteInput` and hardware mappings behave from the controller side; useful for T22 controller tests and a possible test-harness extension. Does **not** provide a note-producing device. | Yes (MIT). |
| https://github.com/free-audio/clap | `e0657772aac32bb40ab383d9bc2e342ee77aab6a` | MIT | §7.5 fallback 3: CLAP note-effect adapter. Verified in `include/clap/events.h`: `clap_event_note` has `int16_t channel; // 0..15`, `note_id`, `port_index`; `include/clap/ext/note-ports.h` defines `CLAP_EXT_NOTE_PORTS` and note dialects. | Yes (MIT). |
| https://github.com/free-audio/clap-helpers | `a380c978f429103e08afc1d17e9efbf3e3c96ee2` | MIT | C++ plugin base classes for the CLAP fallback. | Yes (MIT). |
| https://github.com/free-audio/clap-wrapper | `c3a2531a5e66572b4246fc64271e2103d0de37bb` | MIT | Only if a VST3 build of the fallback is needed. | Yes (MIT). |
| https://github.com/free-audio/clap-plugins | `8c7e30f604b7d4f5c8cc450a56b041fada8d47a0` | MIT | CLAP example plugins (parameters, state). No note-generator example found by path search — do not assume one. | Yes (MIT). |
| https://github.com/imneme/pcg-c | `83252d9c23df9c82ecb42210afed61a7b42402d7` | Apache-2.0 | Reference PCG32 (`pcg32_random_r`, seed/stream semantics) for golden vectors of the §4.1 PRNG across Python/Nitro/C++. | Yes (Apache-2.0, keep NOTICE). Prefer re-implementing the tiny algorithm from the paper and testing against its vectors. |
| https://github.com/KilianB/pcg-java | `8ff5cef143abd1d55fdb7bab9568ad8e39bef5e3` | MIT | Java PCG reference if the Java mod needs PRNG parity. Not updated since 2021. | Yes (MIT). |
| https://github.com/JCTools/JCTools | `8b7fb37eb41d36dcc2f66155a4344fe1c045fa40` | Apache-2.0 | Java SPSC queues (`SpscArrayQueue`) for worker → Java-mod hand-off **inside the Java process only**. Not usable across the Java ↔ Nitro engine boundary. | Yes (Apache-2.0). |
| https://github.com/rigtorp/SPSCQueue | `cd49c7cb430fbb298d981c1793c0d46348c4c9d5` | MIT | C++ SPSC reference for the CLAP fallback (worker → audio thread snapshot pointer hand-off). | Yes (MIT). |
| https://github.com/microsoft/MIDI | `7819759ebec1cc98eab68140ae7a932b423da1bf` | MIT | Windows MIDI Services: built-in virtual loopback endpoints (`docs/kb/virtual-loopback.md`, `docs/kb/loopback-feedback-protection.md`) — candidate for §7.5 fallback 4 and for routing Bitwig HW-Instrument outputs to software MIDI monitors in T13 without extra drivers. Availability on this Windows build unverified. | Yes (MIT). |
| https://github.com/mido/mido | `d261ee41db32717fb73dfaa14162159fb6529ef5` | MIT | Python MIDI message parsing for an automated monitor/recorder in `tests/host` (T13, T15, T26 evidence logs). | Yes (MIT). |
| https://github.com/SpotlightKid/python-rtmidi | `2640bda101aaaf96c7af1e607e8cc0b9837e24bf` | MIT-style (`LICENSE.md`; SPDX: NOASSERTION) | Port backend for mido on Windows (WinMM). | Use as dependency; review LICENSE.md before vendoring. |
| https://github.com/jdormit/bwpreset | `202bf50c31ac551f1e5d345bab5a39c1bed32a12` | MIT | Spec §12 ref 9: optional Grid preset tooling for an example routing patch. | Yes (MIT). |
| https://github.com/cyberphone/json-canonicalization | `32a48195b9b20fe67b1795e39e4509f14d860b45` | Apache-2.0 per its LICENSE (SPDX: NOASSERTION) | RFC 8785 JCS test vectors for §6.1 canonical hashing. | Test vectors yes; confirm license file before vendoring. |

## Not found on GitHub / not open source

| Item | Status |
|---|---|
| teVirtualMIDI / loopMIDI (Tobias Erichsen) | Freeware, closed source; no official GitHub repo found. Usable as an installed tool for manual tests only; never bundled. Prefer Windows MIDI Services loopback if present. |
| MIDI-OX | Freeware, closed source. Usable as a manual monitor only. |
| Bitwig Studio jars, factory devices, Nitro std library | Proprietary. Never copied, committed or redistributed. Local build inputs only. |


**Personal-use decision (2026-12-10):** GENESIS is personal-use only. The polarity builders and their GPL tools are run locally as external tools from pinned out-of-repo clones (see ADR 0001 amendment); still not copied into this repository.

## Song analysis dependencies (optional `analysis` extra, docs/analysis.md)

Installed as Python packages, not copied into this repository. Licences read from each
installed wheel's metadata / LICENSE on 2026-12-10.

| Package | Version | License | Use |
|---|---|---|---|
| librosa | 0.11.0 | ISC | loading, HPSS, onset/tempo/beat tracking, CQT chroma, MFCC |
| soundfile (libsndfile) | 0.14.0 | BSD-3-Clause | audio decoding incl. MP3 |
| soxr (python-soxr, pulled by librosa) | 1.2.0 | LGPL-2.1-or-later | resampling (dynamic library, unmodified) |
| basic-pitch (Spotify) | 0.4.0 | Apache-2.0 (LICENSE + NOTICE in the wheel) | note transcription, ONNX model; installed with `--no-deps` |
| onnxruntime | 1.32.0 | MIT | runs basic-pitch's ONNX model (no TensorFlow) |
| resampy, pretty-midi, mir-eval | 0.4.2, 0.2.11.post0, 0.8.2 | ISC, MIT, MIT | basic-pitch runtime dependencies |

Krumhansl–Kessler key profiles (`analysis/scales.py`): published experimental values
(Krumhansl, *Cognitive Foundations of Musical Pitch*, 1990), typed in, no code copied.
