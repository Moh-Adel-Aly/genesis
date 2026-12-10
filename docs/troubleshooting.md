# GENESIS troubleshooting

First open **GENESIS.exe** and read the Status checklist (or run
`packaging\verify.ps1`). Most problems show up there. Setup steps: [setup.md](setup.md).
Real-host facts behind these tips: [host-matrix.md §6](host-matrix.md).

## GENESIS.exe

| Symptom | Fix |
|---|---|
| "Windows protected your PC" | Unsigned program. **More info > Run anyway** (only for a GENESIS.exe from someone you trust). |
| Antivirus quarantines GENESIS.exe | Single-file Python apps sometimes trigger false alarms. Restore it / add an exception, or use the PowerShell path in setup.md. |
| "Bitwig is running" when installing | Quit Bitwig completely (check the tray and Task Manager for `BitwigStudioApp`, `BitwigAudioEngine`). Then Install / Update again. |
| "not included in this GENESIS.exe" | That part was not built when this GENESIS.exe was made. Ask for a newer GENESIS.exe. |
| Install says a file is damaged | The copy inside GENESIS.exe does not match its checksum. Get GENESIS.exe again. |
| *... installed* shows "different version installed" | An older or other build is there. Install / Update replaces it (the old one is backed up in `%LOCALAPPDATA%\GENESIS\backup\`). |
| Service says "stopped (exit code ...)" | Read `%LOCALAPPDATA%\GENESIS\logs\service.log`. Common: another program uses the port; restart GENESIS.exe. |
| Logs | `%LOCALAPPDATA%\GENESIS\logs\` (launcher.log, service.log). They never contain your API key. |

## GENESIS does not appear in Bitwig's browser

1. Bitwig must be started **through Patchbay (Load)**. A normal Bitwig start does not load GENESIS.
2. Bitwig must be **exactly 6.1.10 or 6.1.7** (checklist: Bitwig Studio ...). Patchbay's Maps page must list that version as supported; for 6.1.10, import the 6.1.10 map pack (setup step 4).
3. Patchbay **Mods** page: **Framework: Nitro Devices** ticked.
4. Patchbay **Tools > Device Folders** contains `C:\BML-devices` (or `C:\BML-devices\genesis`).
5. New or changed device files are picked up only when Bitwig starts: quit Bitwig, Load again.
6. Only one build of each device in the scanned folders. Old test builds (`GENESIS Spike`, `GENESIS Bank Spike`) are separate devices and may stay, but never keep two copies of `GENESIS.bwdevice` in different scanned folders.

## No notes reach my synths

- Transport playing? GENESIS follows Bitwig's transport.
- **Routing (Option A):** each Instrument Layer layer needs its own **Channel** filter (1, 2, 3, 4). Set it **with that layer selected**; Bitwig can reset it to "All" when set while another layer is selected. Click through the layers to check.
- **Routing (Option B):** Note Receiver source = the GENESIS device, Channel Filter = that part's channel only.
- **HW Instrument** port and channel match the synth. "Keep Ch." passes GENESIS's channel 1-4; "Ch 1" sends everything on channel 1 (fine after the split).
- Monitor with the optional loopMIDI test ports: point a HW Instrument at `GENESIS Monitor` and check with a MIDI monitor (developers: `tests\host\midi_monitor.py`).

## New AI banks never arrive / nothing changes on New

- **Track monitor mode must be ON** on the GENESIS track (or the track armed). With monitor off and the track disarmed, nothing reaches the device, not even while playing. Arm is **not restored** when a project is reopened; monitor **On** is saved with the project. Prefer monitor On.
- Track input = **Bridge** > `Bridge - GENESIS 1` and the bridge's **Slot 1 track** (GENESIS Bridge panel, title-bar icon) = the exact track name.
- AI service running (GENESIS.exe status line), and a key present (or Offline chosen on purpose).
- Changes always land on the **next bar line** (or later if the idea is still being prepared). That is by design.
- With the transport stopped, a new bank is accepted and starts on the first bar after you press play.

## Doubled notes, hanging notes, notes from nowhere (feedback)

- Bitwig adds **every loopMIDI port as a controller input** automatically. A track input on **All ins** then hears GENESIS's own output. Set the GENESIS track input to **Bridge** > `Bridge - GENESIS 1` or **No input**, and every other unused track input to **No input**.
- The bridge's MIDI input must be the loopMIDI port `GENESIS Bridge In`, never a lane port (`GENESIS Monitor`/`Melody`/`Pad`/`Bass`/`Counter`): those carry GENESIS's output and would feed it back.
- Synths that echo MIDI (MIDI thru / soft thru) on the same interface: switch the echo off.
- The drum machine keeps its own track; don't route GENESIS to its port.
- If a note hangs: press stop (GENESIS releases all its notes on stop and on jumps). Developers: `tests\host\note_audit.py capture.jsonl` lists hanging, orphan and duplicate notes.

## Knobs and buttons

- **Remote Controls page is empty:** the device ships none; create the page once (setup step 8) and save your template.
- **Knob does nothing:** takeover mode **Catch** ignores the knob until it passes the current value. Sweep past it, or set takeover to Immediate in Settings > Controllers.
- **Button does nothing:** buttons fire when the value goes from below half to above half. A controller that sends only 127 needs a 0 first (it rests at 0 after release on most controllers).
- **Holding a button** fires once. Press again for another request.
- **Density changes at once, New/Revert at the bar line:** by design.

## Bridge and network

- **Windows asks whether Bitwig may use the network:** choose **Cancel / do not allow**. The bridge is used from this PC only.
- Port **58017** is opened by Bitwig on all network connections and cannot be restricted to this PC. GENESIS.exe adds the block rule during Install / Update; if the checklist says *Skipped*, click **Add firewall rule** and answer **Yes** on the Windows prompt. GENESIS on the same PC keeps working (Windows Firewall does not filter loopback).
- *Could not start the firewall step* / rule not created: your account may not be allowed to approve admin prompts (work PC). Ask an administrator to run `packaging\firewall.ps1 -Apply` in an administrator PowerShell, or to add the rule `GENESIS - block inbound TCP 58017` (inbound, block, TCP 58017, all profiles).
- The bridge only accepts a connection that first proves it knows the token in `%LOCALAPPDATA%\GENESIS\service.token`.
- **Bridge controller inactive, or its MIDI input shows "None":** Bitwig keeps a controller without a MIDI input inactive. Create the loopMIDI port `GENESIS Bridge In` (close Bitwig first), then in Settings > Controllers set the GENESIS Bridge input to it. Not a lane port (feedback). Also check its **GENESIS device UUID** preference is `834dbe83-ac35-5307-bd60-8201783f1f5f` and restart the extension after changing it.
- **`bridge_refused:service_token_unavailable`:** the bridge found no token in your real `%LOCALAPPDATA%\GENESIS\service.token`. Start the AI service from GENESIS.exe as your normal Windows user (not in a sandbox, container or as another account, which write the token somewhere else), and keep it running.
- **"MIDI Output Error ... no driver installed"** in Bitwig: loopMIDI ports were added, removed or renamed while Bitwig was running. Restart Bitwig (through Patchbay). Change loopMIDI ports only while Bitwig is closed.
- Two bridge extensions (old `GENESIS Bank Bridge` test build and `GENESIS Bridge`) both use port 58017. Keep only the one you use in Settings > Controllers.
- Bridge not listed in Settings > Controllers: the `.bwextension` must be in `Documents\Bitwig Studio\Extensions` (your real Documents folder; with OneDrive it can be `OneDrive\Documents`). Bitwig reloads changed extensions on its own.

## API key

- GENESIS.exe shows where the key comes from: **env** (Windows environment variable), **.env** (file next to GENESIS.exe or in the repo), **saved on this PC** (Windows Credential Manager), or **missing (will prompt on first start)**.
- Wrong or revoked key: the service marks it invalid and asks again next start. Or click **Set API key**.
- An environment variable `ANTHROPIC_API_KEY` wins over everything else. Remove it if a stale key keeps coming back.
- Bills too high? Set a spend limit in the Anthropic console; choose Haiku or Offline in the Model list.

## Offline use

Everything except AI ideas works offline: playback, knobs, buttons, Revert, saving.
Choose **Offline (no AI)** in the Model list. If the service stops or the internet drops,
playback continues unchanged; only new AI ideas stop.

## Save / reopen

- Active bank and the previous one (for Revert) are saved in the project and come back on reopen (checked on Bitwig 6.1.7 with the GENESIS test device).
- After reopening: check track **monitor mode** is still On (arm is not restored).
- Duplicating the GENESIS track copies its current bank. Copies that share the same track input also receive the same new banks; give each copy its own bridge slot if they should differ.

## Still stuck

Collect: GENESIS.exe checklist (or `packaging\verify.ps1` output), `%LOCALAPPDATA%\GENESIS\logs\`,
Bitwig version (Help > About), Patchbay version. Never send your API key.

- **The step strip on the GENESIS panel is blank after opening a saved project:** projects saved with a GENESIS build from before 2026-12-10 kept an empty panel drawing. Delete GENESIS from the track and insert it again from the browser, then save. Note your knob settings first. Newer builds use a fixed drawing key, so this does not happen again.
- **Device buttons do nothing:** start the AI service in GENESIS.exe. Check that the GENESIS Bridge controller is active and its "Slot 1 track" names the GENESIS track (setup step 8). The service log shows `press_submitted` for each press. If it shows `press_ignored` with `structural_change`, you changed Genre/Key/Scale/Phrase: press NEW COMP.
- **Song tab: "Analysis failed":** the file must be a local audio file (wav/mp3/flac/ogg/aiff; not m4a). "service is not running": start it on the Status tab.
