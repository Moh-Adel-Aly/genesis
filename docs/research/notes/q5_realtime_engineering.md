# Q5 — Realtime-audio / MIDI engineering practice for GENESIS (M4/M5 hardening)

Researched 2026-12-10. Grounding read from repo: spec §3/§3.1, §4.5, §6, §7, §8, tests T15/T19/T20/T26/T29/T30, F13 (Revert), ADR 0001, host-matrix, third-party.md. Repos already listed in `docs/third-party.md` (Patchbay, polarity, OpenWig, clap/clap-helpers/clap-wrapper/clap-plugins, pcg, JCTools, rigtorp SPSCQueue, microsoft/MIDI, mido, python-rtmidi, json-canonicalization, bitwig-extensions) are not re-described except where new facts were found.

Evidence labels: **[src]** = read in source via `gh api` on 2026-12-10; **[doc]** = official docs; **[talk]** = conference talk/slides; **[peer]** = peer-reviewed; **[readme]** = README claim; **[snippet]** = seen only in a search-result summary, page not opened (treat as unverified).

## 1. Lock-free snapshot swapping and which pattern fits a one-level Revert

### Takeaway
Two maintained, permissively licensed C++ libraries cover the patterns: farbot (MIT, `RealtimeObject` with two modes) and crill (BSL-1.0, now mainly `seqlock_object`, `spin_mutex`, `progressive_backoff_wait`; it no longer ships a `reclaim_object` header). For GENESIS's bounded, fixed-size snapshot plus one-level Revert, the simplest design is not pointer swapping with deferred reclamation. It is **three preallocated fixed slots (ACTIVE / PREVIOUS / STAGING) selected by atomically published small indices**, committed only by the transport thread at a bar boundary. Revert just swaps the ACTIVE and PREVIOUS roles, and nothing is ever freed on the audio path. This matches ADR 0001 option B1 (slot index) and maps onto Nitro arrays.

### Cited Findings
- **farbot `RealtimeObject<T, Options>`** (MIT, last push 2026-11-05, 392 stars) [src][readme]. Options are `nonRealtimeMutatable` (non-RT thread writes, RT reads) or `realtimeMutatable` (the reverse). Access goes through `ScopedAccess<ThreadType::realtime|nonRealtime>`. The class comment says "one designated thread will never wait to get access to the object." — [github.com/hogliux/farbot](https://github.com/hogliux/farbot); source `include/farbot/RealtimeObject.hpp`, `include/farbot/detail/RealtimeObject.tcc`
  - Mechanism, `nonRealtimeMutatable` [src]: the RT reader takes the object with `pointer.exchange(nullptr)` and puts it back afterwards. The non-RT writer spins (`while (pointer.load() == nullptr);`) and publishes a new copy with `compare_exchange_weak(ptr, copy.get())`. So the writer can block while the RT thread holds the object, but the RT side never waits. — same file, lines ~22–72
  - Mechanism, `realtimeMutatable` [src]: a double buffer with a control word made of an `INDEX_BIT` and a `BUSY_BIT`. The RT side does `control.fetch_or(BUSY_BIT, acquire)`. The non-RT side swaps the index with `compare_exchange_weak(..., acq_rel)` once BUSY is clear. — same file, lines ~160–262
  - Other farbot classes [readme]: `fifo` (wait-free when single-producer/single-consumer, policy `return_false_on_full_or_empty` or `overwrite_or_return_default`), `AsyncCaller` (defers a lambda, e.g. deallocation or logging, from the RT thread to a non-RT thread), and realtime traits (`is_realtime_copy_assignable` etc.). It was presented at Meeting C++ 2019 [talk]: slides at [hogliux.github.io/farbot/presentations/meetingcpp_2019](https://hogliux.github.io/farbot/presentations/meetingcpp_2019/index.html) (linked from the README, not opened).
- **crill** (BSL-1.0, "Copyright (c) 2022 – Timur Doumler and Fabian Renn-Giles", last push 2025-11-30, README says "currently a work in progress") [src][readme]. Current `include/crill/` holds `bytewise_atomic_memcpy.h`, `contracts.h`, `platform.h`, `progressive_backoff_wait.h`, `seqlock_object.h`, `spin_mutex.h`. **There is no `reclaim_object.h` in the current tree**, so do not plan on it. — [github.com/crill-dev/crill](https://github.com/crill-dev/crill)
  - `seqlock_object<T>` [src] targets trivially copyable `T` and is described as "as proposed in P3825". It is inspired by Hans Boehm's paper "Can Seqlocks Get Along With Programming Language Memory Models?". Writes are wait-free with a single writer. Reads are "wait-free if there are no concurrent writes, otherwise none", and the header recommends `try_load` combined with `progressive_backoff_wait`. Commits on 2025-11-30 added a fallback for platforms without `std::atomic_ref`. — `include/crill/seqlock_object.h`
- **RCU in standard C++**: P2545 (Doumler co-author) proposes RCU for C++26. It states the "only C++ implementation experience that we are aware of is in the Folly library" and excludes thread-registration APIs [doc]. — [P2545R4](https://open-std.org/JTC1/sc22/wg21/docs/papers/2023/p2545r4.pdf)
- RCU background: updates are split into "removal" and "reclamation" phases, and `synchronize_rcu()` blocks until pre-existing readers finish [doc]. — [docs.kernel.org RCU](https://docs.kernel.org/6.17/RCU/whatisRCU.html)
- Doumler (as quoted on the JUCE forum) says `std::shared_ptr` is "fundamentally the wrong tool" for sharing objects with a realtime thread [talk/forum quote]. — [JUCE forum thread](https://forum.juce.com/t/timur-doumler-talks-on-c-audio-sharing-data-across-threads/26311/26)

### Inferences
- **Recommended Revert-compatible design (C++/CLAP fallback, and the conceptual model for Nitro):**
  - Use three preallocated `SnapshotV1` slots `S[0..2]` of fixed size (bank of 1,536 `uint8` plus rule tables). Pointer-sized indices are `active`, `previous`, `staging`.
  - **Worker** writes only `S[staging]`, then publishes `{slotIndex, generationId, fullHash}` with a release store (or one SPSC queue element). It never touches `active` or `previous`.
  - **Transport thread** acquire-loads the pending message at the bar boundary, validates `generationId`/hash, and then:
    - on Commit: `previous ← active; active ← staging; staging ← old previous`.
    - on Revert: swap `active ↔ previous`.
  - It publishes an ack (`committedRevision`, `freeSlot`) through a second SPSC queue or atomic. The worker may only reuse the slot named in the ack. This is "reclaim after acknowledgement" (spec §3.1) with zero frees, and memory stays bounded at three slots, which fits the spec §11 rationale.
  - Revert pressed twice swaps back (F13). A Revert that arrives while READY cancels the pending commit, so the staging slot is discarded, as T29 requires.
- farbot `nonRealtimeMutatable` is a close off-the-shelf fit for "one RT reader, one writer, writer may wait". It holds only one live object, though, so Revert would need a second wrapped object or a `std::array<Snapshot,3>` inside `T` plus index logic. The plain three-slot index protocol is clearer and easier to mirror in Nitro (ADR B1 already proposes slots plus an active-slot index).
- A seqlock (crill) fits small, trivially copyable control blocks, e.g. the 8 knob values plus revision IDs passed RT → UI for status display. It is not suitable for the 1.5 KB bank on the RT read side, because readers can retry under concurrent writes.
- Java side: the Java mod is never on the audio path (ADR), so plain `AtomicReference`/`VarHandle` release/acquire plus JCTools SPSC (already listed) is enough. No Java "RealtimeObject" equivalent is needed. (Not separately verified this session.)

### Gaps
- I did not open Renn-Giles' or Doumler's ADC talk videos/slides directly, only the farbot README link and the P2545 paper. Exact talk titles and years are unverified here.
- I could not determine why `reclaim_object` is absent from crill: it may have been removed or never merged. The git history was not inspected beyond the last 3 commits.
- Whether Nitro offers any atomic or ordering primitive between `data_array_component` writes and DSP reads remains [unk] (Spike B).

## 2. Deterministic cross-language golden testing

### Takeaway
Keep every value that touches an output decision in integers or fixed-point: ticks, PCG32 output, probabilities as integer thresholds. Treat floats as a portability hazard (FMA contraction, fast-math, libm transcendental differences, evaluation order). Drive parity with Hypothesis-generated inputs fed to a differential harness (Python reference vs Nitro/C++ via an offline runner), and freeze the results as approval-style golden files.

### Cited Findings
- Bruce Dawson, "Floating-Point Determinism" (2013-07-16) [blog, widely cited expert source]. Causes of divergence: x87 precision state, unspecified intermediate precision (`FLT_EVAL_METHOD`), **FMA contraction**, fast-math reordering, non-IEEE transcendental functions (sin/cos differ by library), SIMD estimate instructions, CPU-feature-dispatched code paths, and evaluation order. Mitigations: fix rounding/denormal modes, parenthesise and cast explicitly, disable contraction (`-ffp-contract=off`), avoid fast-math and estimate instructions, and write your own math routines when cross-platform equality matters. Dawson notes that cross-binary or cross-architecture determinism "requires much more discipline". — [randomascii.wordpress.com](https://randomascii.wordpress.com/2013/07/16/floating-point-determinism/)
- Hypothesis `floats()` supports `width=32` (values exactly representable as 32-bit float), `allow_nan`, `allow_infinity`, `allow_subnormal`, and stateful testing via `RuleBasedStateMachine` [doc]. — [Hypothesis strategies reference](https://hypothesis.readthedocs.io/en/latest/reference/strategies.html). Repo: [HypothesisWorks/hypothesis](https://github.com/HypothesisWorks/hypothesis), GitHub SPDX NOASSERTION (it is MPL-2.0 per project knowledge, not verified this session), pushed 2026-12-10 [src].
- ApprovalTests (snapshot/approval testing): Python [approvals/ApprovalTests.Python](https://github.com/approvals/ApprovalTests.Python) Apache-2.0, pushed 2026-12-07. Java [approvals/ApprovalTests.Java](https://github.com/approvals/ApprovalTests.Java) Apache-2.0, pushed 2026-12-10 [src: `gh api`].
- `oscairn/arpeggiator` (MIT, CLAP note effect) shows the test style worth copying [readme]: a CLI `arp-render PHRASE ... on@0:60:100 off@2:60` that "prints what a phrase plays, offline and deterministically", plus `tests/test_docs.cpp`, which fails if docs and code disagree. — [github.com/oscairn/arpeggiator](https://github.com/oscairn/arpeggiator)
- CLAP transport times are fixed-point: `CLAP_BEATTIME_FACTOR = 1LL << 31` and `CLAP_SECTIME_FACTOR = 1LL << 31` (`clap_beattime y = round(FACTOR * x)`) [src]. — [free-audio/clap `include/clap/fixedpoint.h`](https://github.com/free-audio/clap/blob/main/include/clap/fixedpoint.h)

### Inferences
- **Rules for GENESIS golden parity:**
  - (a) Express acceptance probabilities as integer thresholds, e.g. `u32 < round(p·2^32)` precomputed once in Python and stored in the snapshot. Nitro/C++ then compare integers and never compute `p[i]·factor` in float at runtime. The same applies to octave probability, activity×ruleChance thinning (§4.3) and velocity.
  - (b) Never call `math.exp`/`sin`/`pow` in the event path.
  - (c) Python floats are binary64 while Nitro likely uses `f32` (ADR mentions `f32` array pages). Any float that must match should be stored as `f32`-representable, which Hypothesis `width=32` generates.
  - (d) Compile the C++ fallback with `/fp:strict` (MSVC) or `-ffp-contract=off`.
- Ticks from CLAP: `tick = (song_pos_beats * 960) >> 31` is exact integer arithmetic, with the rounding rule documented. This keeps the §3 integer-tick discipline intact in the CLAP fallback.
- **Golden vector format:** use canonical JSON (RFC 8785 JCS; vectors already listed in third-party.md) for the *control plane*. For the *event stream*, use a line-oriented text format, one event per line: `tick lane channel pitch velocity duration voiceIndex gen`, sorted by the §3 tie-break. Diffs then stay readable in approval tests, and the same file can be produced by Python, a C++ offline renderer and a Nitro offline harness (polarity LLVM-IR approach, reference only). Hash the canonical text with SHA-256 for `eventSchedule` checks.
- **Differential harness:** a Hypothesis `@given(snapshot_strategy, controls_strategy, block_partition_strategy)` test that renders via Python and via the native renderer subprocess and asserts equality. Include random *block-size partitions* so that half-open `[start,end)` block handling is fuzzed against the whole-range render. This is T19 plus block-boundary parity. Use `RuleBasedStateMachine` for transport sequences (play/stop/seek/loop-wrap/commit/revert) to fuzz T15/T29 invariants: zero held notes after stop, no orphan offs.

### Gaps
- I did not open RFC 8785 or Python's float-repr docs this session. The JCS number-serialisation edge cases (`-0`, exponents) should be checked before relying on them for float fields. Prefer integer fields only.
- I found no published 2023–2026 study specifically on cross-language golden-vector testing for audio DSP.

## 3. CLAP note-effect plugins

### Takeaway
CLAP defines a `"note-effect"` feature string for "a note effect or a note generator/sequencer", four note dialects, and transport flags including loop-active and pre-roll. Open-source CLAP note-effect examples are rare: `oscairn/arpeggiator` (MIT, very new, 0 stars, macOS/Linux only) and nih-plug's `midi_inverter` example (ISC, Rust) are the only ones found. Bitwig-specific CLAP note-output behaviour is still unverified.

### Cited Findings
- `CLAP_PLUGIN_FEATURE_NOTE_EFFECT "note-effect"`: "Add this feature if your plugin is a note effect or a note generator/sequencer" [src]. — [clap `include/clap/plugin-features.h`](https://github.com/free-audio/clap/blob/main/include/clap/plugin-features.h)
- Note dialects [src]:
  - `CLAP_NOTE_DIALECT_CLAP` (`clap_event_note` plus note expression)
  - `_MIDI` (`clap_event_midi`, no polyphonic expression)
  - `_MIDI_MPE`
  - `_MIDI2` (`clap_event_midi2`)
  
  `clap_note_port_info` has a stable `id`, `supported_dialects` and `preferred_dialect`. Note ports may only change while the plugin is deactivated. The host can report `supported_dialects`. — [clap `include/clap/ext/note-ports.h`](https://github.com/free-audio/clap/blob/main/include/clap/ext/note-ports.h)
- Transport flags [src]: `HAS_TEMPO`, `HAS_BEATS_TIMELINE`, `HAS_SECONDS_TIMELINE`, `HAS_TIME_SIGNATURE`, `IS_PLAYING`, `IS_RECORDING`, `IS_LOOP_ACTIVE`, `IS_WITHIN_PRE_ROLL`. `clap_event_transport` carries `song_pos_beats` and `song_pos_seconds`. Event flags are `CLAP_EVENT_IS_LIVE` and `CLAP_EVENT_DONT_RECORD`. Event types include `NOTE_CHOKE` (the source comment cites Bitwig's drum machine choke) and `NOTE_END`. — [clap `include/clap/events.h`](https://github.com/free-audio/clap/blob/main/include/clap/events.h)
- **oscairn/arpeggiator** — MIT, C++, created 2026-11-02, pushed 2026-12-06, 0 stars, "Status: early (version 0.1.8)", "CLAP note effect for macOS and Linux". It vendors CLAP headers with an `upstream.json` commit pin, keeps phrases in plugin state slots, and ships an offline deterministic renderer [readme][src]. — [github.com/oscairn/arpeggiator](https://github.com/oscairn/arpeggiator)
- **loowps/midi-bouncer** — "GUI-less CLAP note effect for MIDI channel-based choke groups". C++, pushed 2026-08-30, 1 star, **no license detected** (all rights reserved: reference only) [src: `gh search`]. — [github.com/loowps/midi-bouncer](https://github.com/loowps/midi-bouncer)
- **nih-plug** — ISC, pushed 2026-09-03, 3,057 stars. `plugins/examples/` contains `midi_inverter` and `sysex` (note-in/note-out examples) besides synth/gain examples [src]. — [github.com/robbert-vdh/nih-plug](https://github.com/robbert-vdh/nih-plug)
- Other CLAP-ecosystem repos with recent activity [src]:
  - [free-audio/clap-juce-extensions](https://github.com/free-audio/clap-juce-extensions) MIT, pushed 2026-12-09
  - [free-audio/clap-host](https://github.com/free-audio/clap-host) MIT, pushed 2026-06-18 (reference host, useful for running a CLAP build headlessly in CI)
  - [surge-synthesizer/clap-saw-demo](https://github.com/surge-synthesizer/clap-saw-demo) MIT, pushed 2025-02-22
  - [baconpaul/six-sines](https://github.com/baconpaul/six-sines) MIT, pushed 2026-12-05 (a production clap-first synth; reference for the build/CI layout)

### Inferences
- For GENESIS's CLAP fallback: declare features `"note-effect"` plus `"utility"`/`"sequencer"`, one note input and one note output port with `supported = CLAP | MIDI` and `preferred = CLAP`, and emit `clap_event_note` with explicit `channel` 0..3. Gate on `IS_PLAYING`. Treat `IS_LOOP_ACTIVE` together with a backwards `song_pos_beats` jump as the §3 loop-wrap discontinuity, and `IS_WITHIN_PRE_ROLL` as "do not emit".
- nih-plug (ISC) is a viable permissive alternative to clap-helpers if the native core is written in Rust (the Rust toolchain is already installed per host-matrix). It also exports VST3, but that would require GPL-compatible VST3 SDK handling — verify before use.

### Gaps
- No primary source opened confirms how Bitwig 6.1.7 routes CLAP-plugin-generated `clap_event_note.channel` to downstream devices. A search snippet cited a 6.1.x changelog entry ("Better handling of CLAP plug-ins that output note expressions, including wildcard channels and keys"), but that came from an aggregator (Softpedia) that I did not open, and the 6.1 release notes page I opened does not mention CLAP. [snippet, unverified]
- Note-expression semantics and the `clap_event_note` wildcard rules (`-1` for key/channel/note_id) were not re-read this session.

## 4. Bitwig controller API / Grid / release notes relevant to note FX

### Takeaway
Bitwig 6.0 (11 Mar 2026) and 6.1 (26 Aug 2026) added scale-aware note FX, Grid scale/pitch-class modules, phase-parameter wrap and more device remotes. Neither release note lists a Controller API version change, CLAP note changes or MIDI 2.0/Windows MIDI Services support. Most important for routing: **the HW Instrument has a "Same Ch." mode that preserves per-note channels.** That is directly relevant to Spike C and the four-lane design.

### Cited Findings
- Bitwig 6.0 release notes (released 11 March 2026) [doc] — [Release-Notes-6.0.html](https://downloads.bitwig.com/6.0/Release-Notes-6.0.html):
  - New Key Filter+. Arpeggiator, Echo, Multi-note, Note Transpose and Randomize can use the global key (shifts become scale degrees). Echo gains "Kill on Transport Stop".
  - New Grid modules: Pitch Class, by Scale, Scale Steps, Root Key. Phase-like parameters (Ø Shift, LFO phases) now **wrap instead of clip**.
  - Channel Filter, Channel Map, Echo, Latch, Micro-pitch, Note Delay, Note Length, **Note Receiver** and Velocity Curve gained device remotes. Root Key/Scale can go on project remote pages.
  - "Recording delay compensation … no longer being affected by latency of other tracks".
  - No Controller API version or CLAP note items found.
- Bitwig 6.1 release notes (26 August 2026) [doc] — [Release-Notes-6.1.html](https://downloads.bitwig.com/6.1/Release-Notes-6.1.html):
  - Note FX Layer and Note FX Selector support "Copy Value to All Layers".
  - Key Quantize / Semitone Quantize renamed. New controller scripts.
  - No CLAP, MIDI 2.0 or Controller API version items.
- Bitwig user guide, Hardware chapter [doc] — [bitwig.com/userguide/latest/hardware](https://bitwig.com/userguide/latest/hardware):
  - HW Instrument can send all messages on one channel or **preserve the per-note channel set in Bitwig ("Same Ch.")**.
  - It has a "Use MPE" option and a MIDI Clock send toggle.
  - Its latency control is an **audio-return** "latency offset amount that is set in samples" ("negative settings adjust the audio to be earlier"). **No MIDI-output timing offset is described.**
- Bitwig hardware-integration page says HW CV Instrument and HW Clock Out have built-in latency compensation [snippet, page not opened]. — [bitwig.com/hardware-integration](https://www.bitwig.com/hardware-integration/)
- [bitwig/bitwig-extensions](https://github.com/bitwig/bitwig-extensions) (MIT) pushed 2026-12-07 [src].

### Inferences
- **Routing:** "Same Ch." forwards whatever channel each note carries, so it does not filter by itself. To isolate lanes, the per-synth chain still needs a Channel Filter (which gained device remotes in 6.0). Alternatively, set the HW Instrument to the lane's single channel *after* a Channel Filter. Add a Spike C test case: GENESIS → Channel Filter(ch n) → HW Instrument(Same Ch.) → MIDI monitor.
- **Per-lane latency (F14/T30):** Bitwig's HW Instrument compensates only the audio return, so GENESIS must implement its per-lane MIDI output offsets itself. A positive offset delays output, which is easy. A **negative offset requires emitting events early**, i.e. the renderer must look ahead by `max(−offset)` (100 ms in T30 ≈ 4,800 samples at 48 kHz). The held-note registry must then track "already-sent early" note-ons, so that a commit, stop or Revert boundary scopes them correctly (T30: "no early-sent old event sounds after a commit/stop"). Design suggestion:
  - schedule in the tick domain;
  - convert to output sample time per lane as `t_out = t_tick_samples + offset_lane`;
  - render a lookahead window `[now, now + blockLen + maxNegOffset)`;
  - at a commit boundary B, suppress lane events whose *musical* tick ≥ B from the old snapshot even if their output time already passed `now`. This is why commit decisions must be made at least `maxNegOffset` before B.

  Because the spec already delays reveals by a full phrase, there is slack to decide commits early.
- Grid phase-wrap semantics (6.0) matter if the §7.4 Grid adapter exposes phrase phase: wrapping rather than clipping makes a 0..1 phase output safe to offset.

### Gaps
- I did not find Bitwig Controller API version or changelog details for 2025–2026 (API docs ship inside the installed app, under Help → Documentation, not online). Check the local install.
- A 6.1.x point-release changelog (beyond the 6.1 "What's New" page) was not opened. The Softpedia snippet suggests 6.1.x fixes mention CLAP note expressions [snippet].
- The Bitwig guide gives no evidence of an automatic MIDI-latency "ping"/measure button. One Steinberg forum post claims Bitwig can measure it automatically [snippet], which conflicts with the user guide's silence. Treat it as unverified.

## 5. MIDI latency measurement and compensation

### Takeaway
Modern USB-MIDI 1.0 interfaces looped through 5-pin DIN show a ~1.2–1.5 ms **round trip** with ~25–120 µs IQR jitter on Windows MIDI Services (Microsoft, unofficial). Older peer-reviewed work found USB worse than PCI because of USB polling. Hardware synth response is typically a stable 3–5 ms (2002 measurements). For T26/T30, measure per-lane latency with an audio loopback (MIDI out → synth → audio in, onset detection), not just MIDI loopback.

### Cited Findings
- Microsoft "USB MIDI 1.0 round-trip measurements" [doc, explicitly "not a benchmark" and "not an official Microsoft comparison"] — [microsoft.github.io/MIDI/kb/usb-midi-device-round-trip-measurements](https://microsoft.github.io/MIDI/kb/usb-midi-device-round-trip-measurements/):
  - **Method:** DIN OUT→IN cable per interface; app → service → driver → USB → cable and back; 100 messages per run at 20 ms spacing, alternating 3-byte/2-byte; median over 3–4 runs; script `measure-device-round-trip.ps1` (needs TAEF/WDK).
  - **Results (3-byte median):** WCH CH345 ~1,176–1,207 µs; Roland UM-ONE 1,226–1,263 µs; ESI M8U eX 1,236–1,273 µs; CME C2MIDI Pro 1,282–1,315 µs; Blokas MIDIhub 1,389–1,428 µs; iConnectivity mio 1x1 1,492 µs; an unnamed 8-in/9-out rack ~4,950 µs with ~1 ms jitter. IQR jitter is ~23–120 µs for most devices.
  - The new KS driver is 20–39 µs faster than KSA; the service → app hand-off is 20–40 µs.
  - **Caveats:** one Intel 285K PC on an Insider Canary build; round trip ≠ 2× one-way. Quirks: UM-ONE uses running status, ESI needs sustained traffic, CH345 drops simultaneous messages.
- Behavior Research Methods (2018) [peer]: MIDI–PCI outperformed MIDI–USB "primarily because MIDI–USB is subject to USB polling". — [doi:10.3758/s13428-018-1042-7](https://link.springer.com/article/10.3758/s13428-018-1042-7) (seen via search summary; the abstract-level claim was not read in full)
- Sound On Sound, "The Truth About Latency" (Martin Walker, 2002) [magazine]: typical hardware synth key → sound latency is 3–5 ms and nearly constant (Korg M1 3.2 ms). PC MIDI interfaces showed significant jitter, with USB the most uncertain. — [soundonsound.com part 2](https://www.soundonsound.com/techniques/truth-about-latency-part-2) [snippet; page not opened]
- NIME 2004 MIDI latency paper defines peak jitter as max − min latency [peer] — [kmjn.org MIDI_NIME04.pdf](https://www.kmjn.org/publications/MIDI_NIME04.pdf) [snippet; PDF not opened]

### Inferences
- **Measurement recipe for T26/T30** (reuses mido/python-rtmidi):
  - (1) MIDI loopback: Bitwig HW Instrument → interface OUT → DIN → interface IN → `tests/host/midi_monitor.py`, timestamped. This measures interface plus host jitter, but Bitwig's send time is unknown, so also
  - (2) put a click on a Bitwig audio track at the same tick as a GENESIS note and record both the click (direct audio loopback) and the synth audio on two input channels. The per-lane offset is the onset difference (synth onset − click onset). This captures MIDI transport plus synth response plus the synth's audio path, which is what F14 compensates.
  - Repeat ≥100 notes per lane and report median and IQR, mirroring Microsoft's method.
  - Note that synths with "voice allocation scan" or slow attacks need a percussive test patch.
- Jitter of ~50 µs on USB-DIN is far below musical significance at 960 PPQ (1 tick ≈ 520 µs at 120 BPM). Per-lane offsets should therefore be static values, with no adaptive jitter compensation. A sample-accurate offset is overkill relative to MIDI transport jitter, but it keeps T30 hash invariants simple.

### Gaps
- I found no 2023–2026 peer-reviewed study of hardware-synth MIDI-to-sound latency. The best synth-response numbers here are from 2002 (unopened) and should be re-measured per synth.
- Innerclock Systems' published sync/latency measurements were not reached within the tool budget.

## 6. Windows MIDI Services / MIDI 2.0 on Windows (status late 2026)

### Takeaway
Windows MIDI Services offers **scheduled outgoing messages with absolute 100 ns QPC-based timestamps (up to 5 min ahead)** and built-in loopback endpoints, but **only through the new Windows MIDI Services API**. WinMM apps get no outgoing scheduling. Bitwig's hardware MIDI output therefore cannot benefit unless Bitwig adopts the new API, and GENESIS could use scheduling only in a standalone bridge (§7.5 fallback 4). The API requires Windows 11 25H2 or later. The repo is still shipping "In-box Preview" prereleases (preview 16 on 2026-12-07).

### Cited Findings
- `MidiClock` [doc/src]: "Every timestamp in Windows MIDI Services comes from `MidiClock`", on the same counter as `QueryPerformanceCounter`, "Each tick is currently 100 nanoseconds", starting from boot.
  - `TimestampConstantSendImmediately` sends a message right away.
  - `TimestampConstantMessageQueueMaximumFutureTicks` is the scheduling horizon, "currently five minutes".
  - `OffsetTimestampByMilliseconds/Microseconds/Ticks` accept negative offsets, documented as how you "make up for a known output delay".
  - `BeginLowLatencySystemTimerPeriod`/`End…` wrap `timeBeginPeriod`.
  
  — [microsoft/MIDI `docs/sdk-reference/MidiClock.md`](https://github.com/microsoft/MIDI/blob/main/docs/sdk-reference/MidiClock.md)
- API compatibility matrix [doc]: "MIDI Timestamps (outgoing, scheduled)" are ✅ in the Windows MIDI Services API and **No** in Win32 WinMM and WinRT MIDI 1.0. WinMM gets MIDI 1.0 compatibility-level access. DirectMusic is not supported. There is a documented way to revert to legacy (no-service) mode. — [`docs/kb/api-back-compat.md`](https://github.com/microsoft/MIDI/blob/main/docs/kb/api-back-compat.md)
- Migration guide [doc] — [`docs/kb/moving-from-winmm-to-wms.md`](https://github.com/microsoft/MIDI/blob/main/docs/kb/moving-from-winmm-to-wms.md):
  - "Send a message at a future time": WinMM "Not available. You ran your own timer". WMS: "Pass a future timestamp to any send function". `SendMidiMessagesRaw` (COM extensions) allows scheduling "without per-message allocation". Samples: `samples/cpp-winrt/scheduled-send-messages`, `scheduled-messages-com-extensions`.
  - "Timestamps are absolute values on the `MidiClock.Now` timeline … not durations"; the WinMM habit of passing delays "will send everything immediately".
  - Availability: "Check that the PC is Windows 11 25H2 or later … Windows 11 24H2 never gets the API", then `MidiApi.EnsureServiceAvailable`. "Service startup typically takes several seconds".
  - Endpoint *device id*, not the (now user-editable) name, identifies devices.
- Releases [src: `gh api`]: `inbox-preview-16` (2026-12-07), `inbox-preview-15` (2026-12-04, "Latest tools, transports, and API"), 14/13/12 in Oct–Nov 2026, all flagged prerelease. Repo is MIT, pushed 2026-12-10. — [github.com/microsoft/MIDI/releases](https://github.com/microsoft/MIDI/releases)
- Loopback docs exist at `docs/kb/virtual-loopback.md`, `docs/kb/virtual-basic-midi1-loopback.md`, `docs/kb/loopback-feedback-protection.md` and `docs/sdk-reference/Transports/BasicLoopback/MidiBasicLoopbackCreationConfig.md` [src, file list only].
- Public rollout [snippet, not opened]: a Windows Experience blog post (2026-02-17) announced timestamps/scheduled messages as a core feature with phased enablement on retail Windows 11. A Microsoft known-issues post (updated 2026-04-30) lists a fix for "WinRT MIDI 1.0 timestamps are in the future", rolled out via Controlled Feature Rollout. — [blogs.windows.com 2026-02-17](https://blogs.windows.com/windowsexperience/2026/02/17/making-music-with-midi-just-got-a-real-boost-in-windows-11/), [devblogs known issues](https://devblogs.microsoft.com/windows-music-dev/windows-midi-services-rollout-known-issues-and-workarounds)

### Inferences
- **For GENESIS M4/M5:** Bitwig → HW Instrument output almost certainly goes through WinMM (or Bitwig's own driver layer) on Windows, so WMS scheduling does not help the main path. Per-lane offsets must be done in the GENESIS renderer (Section 4). WMS is valuable for:
  - (a) §7.5 fallback 4 (virtual MIDI bridge): a standalone C++/WinRT sender could precompute a bar of events and submit them with absolute timestamps, applying per-lane offsets through `OffsetTimestampByMilliseconds` (negative supported). This avoids Java/Python timer jitter, but it still needs a host transport clock mapping (MidiClock ↔ Bitwig song position), which is the hard part.
  - (b) built-in loopback endpoints for automated T13/T26 capture with service-side 100 ns incoming timestamps. That is better than WinMM receive timestamps for jitter measurement.
- The research machine is build 10.0.26300. Confirm that WMS is enabled (`MidiApi.EnsureServiceAvailable`, or the MIDI Settings app) before relying on it. Do not assume the user's performance PC has it.

### Gaps
- Whether Bitwig 6.1.7 on Windows uses WinMM, WinRT MIDI 1.0 or the new WMS API is unknown. No Bitwig doc found.
- Scheduling accuracy (actual send-time error vs requested timestamp) is not documented in the pages opened.
- Mapping of Windows build 26300 to the 25H2/26H1 servicing branch was not verified.

## 7. Reusable GitHub repos (new, not in third-party.md)

### Takeaway
The best new permissive picks are farbot (MIT) for C++ RT object sharing in the CLAP fallback, crill `seqlock_object` (BSL-1.0) for small RT → UI status blocks, ApprovalTests.Python/Java (Apache-2.0) for golden-file workflows, Hypothesis for property/differential fuzzing, clap-host (MIT) as a headless CI host, and nih-plug (ISC) if Rust is chosen. oscairn/arpeggiator (MIT) is the only permissively licensed open CLAP note-effect example found, but it is very young.

### Cited Findings
All metadata from `gh api repos/<r>` on 2026-12-10 [src]:

| Repo | License | Last push | What to reuse | Risk |
|---|---|---|---|---|
| [hogliux/farbot](https://github.com/hogliux/farbot) | MIT | 2026-11-05 | `RealtimeObject` (both modes), `fifo`, `AsyncCaller` (RT → non-RT deferred free/log) for the CLAP fallback | Writer spin-waits in `nonRealtimeMutatable`; single object, so Revert needs your own slot logic |
| [crill-dev/crill](https://github.com/crill-dev/crill) | BSL-1.0 | 2025-11-30 | `seqlock_object` (P3825 semantics), `progressive_backoff_wait`, `spin_mutex` | README: "work in progress"; no `reclaim_object` in current tree |
| [cameron314/readerwriterqueue](https://github.com/cameron314/readerwriterqueue) | SPDX NOASSERTION (simplified BSD per project, verify `LICENSE.md`) | 2026-11-28 | Alternative SPSC queue for snapshot-ready / ack messages | License file must be checked |
| [robbert-vdh/nih-plug](https://github.com/robbert-vdh/nih-plug) | ISC | 2026-09-03 | Rust CLAP framework; `plugins/examples/midi_inverter`, `sysex` note I/O examples | VST3 export path has separate licensing implications |
| [oscairn/arpeggiator](https://github.com/oscairn/arpeggiator) | MIT | 2026-12-06 (created 2026-11-02) | Structure of a CLAP note effect, vendored-header pinning (`upstream.json`), offline deterministic render CLI, docs-vs-code test | 0 stars, v0.1.8, no Windows build stated |
| [loowps/midi-bouncer](https://github.com/loowps/midi-bouncer) | none detected | 2026-08-30 | Reference only (channel-based CLAP note effect) | All rights reserved |
| [free-audio/clap-host](https://github.com/free-audio/clap-host) | MIT | 2026-06-18 | Headless/reference host for CI smoke tests of the fallback | Not Bitwig; routing behaviour differs |
| [free-audio/clap-juce-extensions](https://github.com/free-audio/clap-juce-extensions) | MIT | 2026-12-09 | Only if JUCE is used (JUCE itself is AGPL/commercial: avoid) | JUCE license |
| [surge-synthesizer/clap-saw-demo](https://github.com/surge-synthesizer/clap-saw-demo) | MIT | 2025-02-22 | Minimal clap-helpers-based plugin skeleton | Synth, not note effect |
| [baconpaul/six-sines](https://github.com/baconpaul/six-sines) | MIT | 2026-12-05 | Mature clap-first CMake/CI/installer layout | Synth, not note effect |
| [HypothesisWorks/hypothesis](https://github.com/HypothesisWorks/hypothesis) | SPDX NOASSERTION (MPL-2.0 per project, verify) | 2026-12-10 | Property-based + stateful fuzzing for T15/T19/T29 and differential parity | Dependency only; no vendoring needed |
| [approvals/ApprovalTests.Python](https://github.com/approvals/ApprovalTests.Python) / [.Java](https://github.com/approvals/ApprovalTests.Java) | Apache-2.0 | 2026-12-07 / 2026-12-10 | Golden-file approval workflow for event streams in Python and the Java mod | Low |
| [Tracktion/choc](https://github.com/Tracktion/choc) | SPDX NOASSERTION (ISC per project, verify) | 2026-12-08 | Header-only utils (MIDI sequence, FIFO, JSON) if a C++ offline renderer is written | Verify license file |
| [microsoft/MIDI](https://github.com/microsoft/MIDI) (already listed; new facts) | MIT | 2026-12-10 | Samples `scheduled-send-messages`, `scheduled-messages-com-extensions`, `detect-midi-services`; round-trip measurement script | Prerelease "In-box Preview" cadence |

### Inferences
- No GPL repo is recommended above. The only unlicensed find (midi-bouncer) is reference-only.
- For M4, the lowest-risk additions are Hypothesis plus ApprovalTests (test-only dependencies). Add farbot or crill only if the CLAP fallback is activated.

### Gaps
- License texts marked NOASSERTION (readerwriterqueue, Hypothesis, choc) were not opened. The project licenses stated in parentheses come from general knowledge and need verification before vendoring.
- GitHub searches for "clap note effect" and "clap midi plugin" returned only two hits. Other CLAP sequencers may exist under different keywords and were not exhaustively searched.
