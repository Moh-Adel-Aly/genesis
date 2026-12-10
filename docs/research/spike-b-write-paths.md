# Spike B — write paths into a running Nitro device (Bitwig 6.1.7)

Date 2026-12-10. Status: **offline evidence only, host result BLOCKED until the coordinator runs §5.**
Nothing here is a host result. Labels as in host-matrix: [src] source read, [jar] class
signature read with `javap` from the installed `bitwig.jar`
(`a5b303466cf66a80e0fd7df00e49fb14eb41c23e59d30b300c0554b6769b3367`), [doc] the Bitwig
API HTML shipped in `C:\Program Files\Bitwig Studio\resources\doc\control-surface\api\`,
[sim] offline simulation, [unk] unknown.

## 1. Question

Spec §7.3: an outside process (companion service) must hand a complete bank to the running
device. Slot B must be staged while slot A plays, and the swap must be atomic at a bar
boundary, with no partial data. The target is 1,536 cells (4 bars × 384, spec §4.1/§6.2,
one shared bank for the 4 lanes) plus a header and checksum. A bar lasts 2.0 s at 120 BPM
and 1.33 s at 180 BPM.

## 2. Candidates

| # | Path | Evidence | Feasible now? | Bandwidth for 1,536 cells | Atomicity |
|---|---|---|---|---|---|
| **M** | **Note stream into the device's own note input.** The device decodes note-ons (key + velocity = 14 bits per event) in its `event_inport NoteEvent note_thru` handler into the inactive slot. Transports: **M1** loopMIDI → Bitwig MIDI input → track input. **M2** TCP → our controller extension → `NoteInput.sendRawMidiEvent`. **M3** (variant) SysEx or OSC into the extension → same injection. | Note FX cores already read incoming notes: `bitwig-devices/devices/chord-arp/chord_arp.nitro:60-90` (`note_thru.type/key/v`), `devices/step-sequencer/step_sequencer.nitro:70` [src]. Our build: the note-thru route passes the upstream preflight (`ABI` checks, `scripts/device_preflight.py:1014`) [src]. `NoteInput.sendRawMidiEvent(int,int,int)`: "Sends MIDI data directly to the note input. This will bypass both the event filter and translation tables. The MIDI channel of the message will be ignored." (NoteInput.html) [doc][jar]. `ControllerHost.createRemoteConnection(String,int)` opens a TCP host socket. `RemoteConnection.setReceiveCallback` frames are "a 32-bit big-endian integer saying how big the rest of the message is" [doc][jar]. `MidiIn.setSysexCallback` and `com/bitwig/extension/api/opensoundcontrol/*` exist [jar]. | **Yes, built (§4).** | 1,543 symbols = 3,086 MIDI messages (9.3 KB raw MIDI, ≈3.1 KB TCP payload). A virtual port has no baud limit. Even at DIN speed (320 µs per message) it takes ≈1.0 s, under one bar at ≤240 BPM. The writer default is 25 bursts × 64 symbols with a 2 ms pause, about 50–100 ms in total. DSP decoding is O(1) per event. The host's per-block event capacity is **[unk]**. | Done **in DSP**: validate-then-flag-READY, swap at `step == 0`. Only the inactive slot is written; the active slot is read-only. One process owns all state (handler and `process` are sequential), so no lock is needed. |
| P | **Parameter atoms set by id** from a controller extension: `Device.createSpecificBitwigDevice(UUID)` → `SpecificBitwigDevice.createParameter(String id)` → `Parameter.value().set(double)`. | Signatures [jar]. "Since API version 12", "parameter id" is not defined further (SpecificBitwigDevice.html) [doc]. Whether the id equals a Nitro atom's `preset_identifier#701` (e.g. `rhythm.density`) is **[unk]**, and the bridge probes it (P1, §5.4). OpenWig writes parameters through internals (`openwig/.../OpenwigDocument.java:3273`, `:4327` `device.set_parameters`) [src]. | Probe built (P1). **Not for the bank.** | 1,536 × 7 bits = 10,752 bits. Packed 3 cells per f32 (21 bits, Step Sequencer packer) that is **512 parameters**, but a core takes ≤30 audio inports (`bitwig-devices-blueprint/docs/AUTHORING.md:78`) [doc]. Each `set` is a separate document edit with automation/undo semantics. Spec §7.3 forbids "update thousands of parameters during playback". | None across parameters: a partial set of values is observable. It is fine for a few scalar knobs, or for a recipe (B2) only with a DSP-side checksum. |
| D | **`data_array_component` pages** (Gesture Loop): `value_inport[60] f32[256] restore` (document → DSP) and `event_outport[60] f32[256] saved` (DSP → document). | `bitwig-devices/modulators/gesture-loop/gesture_loop.nitro:85,89,98-108`, `build.py:516` [src]. Recall is "confirmed for revision 3 on Windows Bitwig 6.1.7" (gesture-loop README) [doc]. No Controller API accesses it (no array or blob type in `com.bitwig.extension.controller.api`) [jar]. Writing from outside needs a Patchbay mod that edits document fields through obfuscated internals. OpenWig's pattern `device.set_model_fields` → `setModelFields` (`OpenwigDocument.java:3271,3608`) runs among its structural ("executeRebuild") methods [src]. Whether such an edit rebuilds or recompiles the engine graph is **[unk]**. | No (needs a Patchbay mod written against obfuscated 6.1.7 names; nothing exists upstream). | 6 pages × 256 f32 covers the bank unpacked, 2 pages packed. Bandwidth is not the issue. The issues are unknown edit cost and persistence of pending data (spec §8 forbids persisting pending candidates). | Page serial and checksum in DSP (the Gesture Loop pattern). |
| R | **Recipe only (ADR B2).** Send seed + weights and let the DSP regenerate the bank. | ADR 0001. | Deferred (needs Nitro PCG32 parity with `core/genesis_core/bank.py`). | Tens of bytes over M or P. | Same DSP flag. |
| X | Patchbay frameworks (Nitro Devices, Settings, Actions, …). | `Patchbay/frameworks/custom-device-registrar/README.md:29` only registers files. `Settings` is per install, not per project (host-matrix §3) [src][doc]. | No runtime data path. | — | — |
| S | Shared memory or a DSP pointer. | The audio engine is a separate process (`BitwigAudioEngine-X64-AVX2.exe` in `bin\`); spec §7.3 forbids it. | Rejected. | — | — |

## 3. Recommendation

**Use M: a note-stream bank protocol decoded inside the Nitro device.** Transport is **M2**
(official Controller API extension, TCP on localhost → `sendRawMidiEvent`) for the
companion service. **M1** (loopMIDI) is the dependency-free fallback and debug path. Both
feed the same note input, so the device is identical either way. Reasons: it is built
only from an official, documented API plus the proven Note FX note-thru route. It needs no
Patchbay mod. It gives atomicity in DSP. Bandwidth is about 20× under one bar.

Pair it with **D for persistence only**. The device should write its *active* bank to its
own `saved` array pages (the DSP → document direction that Gesture Loop proves upstream) and
restore it on load. Pending candidates arrive over M and are never persisted (spec §8). This
pairing is a design proposal and was not built in this spike.

Use **P** only for scalar controls if the P1 probe works, never for the bank.

Risks to check in the host test:
- The host's per-block note-event capacity.
- Whether Bitwig drops or reorders zero-length note-on/off pairs (`--no-note-off` diagnostic).
- Velocity curves on Generic-keyboard input (M1). Sequence tags and the checksum turn these into a refused frame, never into wrong notes.
- Protocol notes being *recorded* if the track is armed. Use monitoring "On" and leave the track unarmed.
- The interface `createRemoteConnection` binds to (not documented). Check `Get-NetTCPConnection -LocalPort 58017`.

## 4. What was built (offline)

| Item | Path | SHA-256 |
|---|---|---|
| Device source (Nitro) | `host/nitro/genesis-bank-spike/genesis_bank_spike.nitro` | `ce60f469…f32224a` |
| Protocol (single source for writer, bridge test, DSP test) | `host/nitro/genesis-bank-spike/bank_protocol.py` | `8e476d0b…941983` (full hashes below) |
| Device build | `host/nitro/build-bank-spike.ps1`: same pipeline as `build.ps1`, reusing its builder env. A separate script so that `build.ps1` and `genesis-spike/` stay untouched. | — |
| **Device artifact** | `C:\BML-devices\genesis\GENESIS Bank Spike.bwdevice` (UUID `a04bdace-5d4a-50ad-adb1-f37deca4904c`, Note FX, creator GENESIS) | `0412fbddbceb4157b97ea3046c94274d9882e30ec4bc80691be9c4998ecf19dd` |
| **Bridge extension** | `host/extension/build/GENESIS Bank Bridge.bwextension` (+ copy in `<scratchpad>\extension\`). Built by `host/extension/build.ps1` (`javac --release 21` against `bitwig.jar`, reproducible jar). UUID `fed6ba37-218f-59fa-bc9f-db509aeee22b`, API 18. | `6383408d1950ddbf529fc58bfa3f12b3cc2ecd1d4f5b15221ac14adf11122c4b` |
| Writer | `tests/host/bank_writer.py` (`--midi`, `--tcp`, `--dry-run`, `--seed`, `--corrupt`, `--truncate`, `--set-density`) | — |

Device behaviour:
- Slot A holds 1,536 × MIDI 60.
- On every Euclid pulse (density default 1.0 = all 16 sixteenths) it plays channel 1, key = `active[(sixteenth*24) mod len]`, velocity 100, gate 0.225 beat.
- Note-ons on the input are protocol symbols, decoded into the **inactive** slot. They are never forwarded.

Frame layout (`bank_protocol.py`):

```
BEGIN(v127,gen) LEN_HI(v126) LEN_LO(v125) DATA×n(v=1+(i&63), key=pitch)
CK_HI(v124) CK_MID(v123) CK_LO(v122) COMMIT(v121,gen)
```

The checksum is a 21-bit two-sum (`a=(a+p+1)%1021`, `b=(b+a)%2039`).
- COMMIT accepts the frame only if there was no error, gen matches, cursor == len and the checksum matches. The slot is then marked READY.
- A READY slot becomes active on the next due bar step 0, before that step's note.
- A new BEGIN cancels READY.
- The REV trigger (`action.revert`) swaps back at the next bar if the other slot is valid.

Status notes on **MIDI channel 16**: key 1 accept, 2 bad checksum, 3 bad length, 4 bad sequence, 5 bad frame, 10 swap, 11 revert, 12 revert refused. Velocity = 1 + gen % 126. The MIDI monitor log is therefore the evidence trail.

The bridge implements three paths:
- **M1:** its MIDI input port feeds the note input "GENESIS Bank".
- **M2:** TCP (default port 58017, length-prefixed). `H`+`GENESIS-BANK-1` hello, then `N`+(key, vel) pairs, injected as note-on/off pairs. `Q` returns counters, playing state and `playPosition`.
- **P1:** `D`+double sets `rhythm.density` through `createSpecificBitwigDevice(UUID).createParameter("rhythm.density")` on the selected device.

Finding: `RemoteConnection.send(byte[])` declares no checked exception in the 6.1.7 jar, although the HTML says `throws IOException` [jar vs doc].

## 5. Offline results (2026-12-10)

| Check | Result |
|---|---|
| Simulated DSP tests (`genesis-bank-spike/test_dsp.py`, exact 6.1.7 compiler IR via llvmlite, 44.1 kHz, block size 1, up to 32 input events/frame) | **12/12 pass** in 8.6 s. Covered: A plays 60 every 16th; mid-bar write swaps exactly at the next bar (last 60 at 3.75, first 67 at 4.00, ACCEPT before, SWAP at the bar); full 1,536-cell bank sampled at `(16th*24) mod 1536` over 6 bars; a write still in progress at the bar never leaks (swaps one bar later); corrupt cell → reject-checksum, A continues; dropped/missing/stray symbols refused; a new BEGIN cancels READY and the latest complete frame wins; revert swaps back and is refused with no valid slot; a commit while stopped waits for a bar; stop/jump release all notes; protocol notes never forwarded; Nitro decoder == Python reference decoder on 12 randomly damaged frames. |
| Upstream preflight (`bitwig-6.1.3-note-hybrid` profile with 6.1.7 inputs, via `genesis_preflight.py`) | 18/18 pass, `PASS (ready-for-controlled-host-test)`. 6.1.7 NitroFile reader: pass. Deterministic double build: `0412fbdd…19dd`. |
| Bridge offline check (`host/extension/offline_check.py`: real extension classes, Controller API replaced by `java.lang.reflect.Proxy` stubs) | 3/3 pass. The injected stream equals the encoder output (3,086 raw events) and the reference decoder accepts it. Velocity 0 is refused. A wrong hello disconnects and injects nothing. ServiceLoader finds 1 definition (API 18, 1 MIDI in / 0 out). |
| Unit tests `tests/unit/test_bank_protocol.py` | 9/9 pass. Full repo suite: 827 passed, 2 skipped. |

Not verified offline:
- Native JIT in the engine.
- Bitwig's MIDI-input → Note FX delivery and its per-block capacity.
- Velocity fidelity, `sendRawMidiEvent` behaviour, socket binding.
- Whether `createParameter("rhythm.density")` resolves for a Nitro atom.
- Panel paint.
- Engine log errors and dropouts.

## 6. Host test (coordinator)

The steps below change Bitwig settings, and the coordinator performs them. This agent installed nothing.

0. **Register:** restart Bitwig through Patchbay Load. `GENESIS Bank Spike.bwdevice` is already in `C:\BML-devices\genesis\`.
1. **Monitor:** `.venv\Scripts\python tests\host\midi_monitor.py --port "GENESIS Monitor" --out tests\host\evidence\2026-12-10_spikeB_<run>.jsonl --seconds 60`
2. **Chain:** use a new instrument track. Its first device is **GENESIS Bank Spike**, followed by HW Instrument → `GENESIS Monitor`, **Keep Ch.** Set monitoring **On** and do not arm the track (armed = protocol notes get recorded). Tempo 120.
3. **M1 (no extension):**
   - Settings → Controllers → add **Generic › MIDI Keyboard**, input `GENESIS Counter`. That port must not be any HW Instrument's output.
   - Set the track input to that keyboard. Play, then mid-bar run `.venv\Scripts\python tests\host\bank_writer.py --midi "GENESIS Counter" --pitch 67 --gen 1 --log tests\host\evidence\2026-12-10_spikeB_M1_writer.jsonl`
   - Expect on the monitor: ch16 key 1 vel 2 (accept), then ch16 key 10 vel 2 and ch1 60→67 at the next bar line, with no mixed bar.
   - Then run `--pitch 69 --gen 3 --corrupt 700`. Expect ch16 key 2, and 67 continues.
   - Then run `--seed 42 --gen 4`. Expect a swap to a varying C-minor line.
   - Press **REV**. Expect ch16 key 11 and a swap back at the next bar.
   - If no ch16 accept appears: retry with `--chunk 16 --pause-ms 10`, then with `--no-note-off`. Record which variant works.
4. **M2 (extension):**
   - Copy `host\extension\build\GENESIS Bank Bridge.bwextension` to `%USERPROFILE%\Documents\Bitwig Studio\Extensions\`.
   - Remove the Generic keyboard from step 3 (or give it another port). Settings → Controllers → add **GENESIS › Bank Bridge**, MIDI input `GENESIS Counter`.
   - In the Controller Script console, find the line `GENESIS Bank Bridge: TCP port N`.
   - Set the track input to note input **"GENESIS Bank"**.
   - Run `bank_writer.py --tcp 127.0.0.1:58017 --pitch 67 --gen 5` (use N if it differs). Expect the same monitor evidence. The writer log `bridge-reply` gives symbols and `beat=` at the end of the send.
   - M1 through the bridge input: `--midi "GENESIS Counter" --gen 6`.
   - Run `Get-NetTCPConnection -LocalPort 58017` and record the LocalAddress.
5. **P1:** select the GENESIS Bank Spike device and run `bank_writer.py --tcp 127.0.0.1:58017 --set-density 0.25`.
   - Expected reply `density-set` and 4 notes/bar on the monitor.
   - A reply of `density-missing` means the parameter-by-id path does not resolve for Nitro `preset_identifier`s.
6. **Spike B checklist** (tests/host/README.md):
   - Turn the knob while writing.
   - Write faster than once per bar (loop the writer).
   - Stop, seek and loop-wrap during a write.
   - Duplicate the device: a copy on the **same** track receives the same input by design. Test a copy on another track.
   - Offline bounce: the bank is not persisted in this spike, so slot A (60) is expected after reopen.
   - Kill the writer mid-frame: no swap.
   - Watch for dropouts and Bitwig/engine log errors at each write.

## 7. Blockers and open items

- All host behaviour (§5 "not verified").
- Persistence of the active bank: proposal D (DSP → `saved` pages) is not built.
- Four-lane output: this spike plays one lane. The bank is shared, so lanes only change sampling (Spike A/C cover channels).
- M2 needs the coordinator to install a user extension. M1 needs a Generic keyboard controller entry. Both are Bitwig settings changes.

Full hashes:
- `bank_protocol.py` 8e476d0bc0960d8893ea5eab2429d8a05ed1f4711caedc5936e127a48f7efc4e
- `genesis_bank_spike.nitro` ce60f4695307da5204633ef3fed9b6d116aa46936e96d974322954346f32224a
- `panel.sksl` 94b38fa45fd0dc4d60e99b499d4a7fecf46bbb3193ce6140c33121b009941983
- `bitwig-project.json` 218c2893d33c2fa9df2a08af941a82b97815bf3570ac972df9d40c3df2b19063
- `build.py` e4329cc698244e8f8d1fb23f576d3e5b939d327f3cd605edb963a8c234b1aab5
- `test_dsp.py` ed5f7e3594a453b1b737fb812cde1911713ec87bfb109685eb3be42c36511dd0
