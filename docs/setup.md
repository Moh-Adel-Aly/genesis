# GENESIS setup guide

GENESIS is a sequencer inside Bitwig Studio: one Euclidean rhythm and one shared pitch
bank play four parts (Melody, Pad, Bass, Counter) on your synths. AI ideas are optional
and arrive on the next bar line, never in the middle of a bar.

Takes about 30 minutes the first time. You need Windows 10/11 (64-bit) and a Bitwig
Studio licence. No administrator rights are needed. The firewall step asks Windows for
permission once: click **Yes** on the Windows prompt (step 5).

Problems? See [troubleshooting.md](troubleshooting.md).

---

## 1. Start GENESIS.exe

Double-click **GENESIS.exe**. It needs no Python and no other install.

Windows may warn the first time, because the file is not code-signed:
- "Windows protected your PC" (SmartScreen): click **More info**, then **Run anyway**.
- An antivirus may also ask; allow it only if you got GENESIS.exe from a person you trust.

The GENESIS window has three tabs:
- **Status** shows a checklist. Green = OK, amber = needs attention, red = must fix.
- **Song** analyzes a reference track and sets GENESIS to match it (step 8).
- **Models** compares the AI models (see step 10).

Work down the checklist with the steps below. Click **Refresh** after each step.

## 2. Bitwig Studio 6.1.10 (latest) or 6.1.7

Install **Bitwig Studio 6.1.10** (the newest stable release, from bitwig.com) to the default
folder `C:\Program Files\Bitwig Studio`. 6.1.7 also works. GENESIS checks for these two
exact versions; the checklist line *Bitwig Studio 6.1.10* (or *6.1.7*) turns green when the
version is right. Bitwig 6.2 is a beta and is not supported yet (Patchbay does not support it).

6.1.10 needs one extra Patchbay step: import its map pack (step 4).

## 3. No loopMIDI needed

GENESIS works entirely inside Bitwig: the GENESIS Bridge writes each new bank into hidden
parameters of the GENESIS device (its *mailbox*), and the device plays your synths through
the four HW Instrument devices (step 7) on your normal MIDI interface. You do **not** need
loopMIDI or any virtual MIDI port.

If loopMIDI is already installed you can leave it or uninstall it; the checklist only shows
*loopMIDI (not needed)* as information. The old test ports (`GENESIS Monitor`, `Melody`,
`Pad`, `Bass`, `Counter`) are only used by developer tests. The former `GENESIS Bridge In`
port is no longer used by anything.

## 4. Patchbay (loads GENESIS into Bitwig)

GENESIS is a native Bitwig device. Bitwig only loads it through **Patchbay**.

1. Get **Patchbay 0.36.0-dev.17** for Windows from its GitHub releases page
   (`shaboogen-dev/Patchbay`). Unzip it to `C:\BML\` so you get
   `C:\BML\BML-0.36.0-dev.17-windows\`.
2. In GENESIS.exe click **Open Patchbay** (or run `bml-ui.cmd` in that folder).
3. In Patchbay **Settings**, set the Bitwig path to
   `C:\Program Files\Bitwig Studio\Bitwig Studio.exe`.
   **Bitwig 6.1.10 only:** on Patchbay's GitHub releases page, open the release
   *Patchbay Maps: Bitwig 6.0 to 6.1.10* and download `patchbay-map-windows-6.1.10-....zip`
   (don't unzip it). On Patchbay's **Maps** page click **Import Map...** and choose the ZIP.
   The checklist line *Patchbay map for Bitwig 6.1.10* turns green.
   Check that the **Maps** page lists your Bitwig version as supported.
4. On the **Mods** page, tick **Framework: Nitro Devices**.
5. **Tools > Device Folders**: add `C:\BML-devices`.

**Always start Bitwig from Patchbay (Load button).** Started from the Start menu or a
desktop shortcut, Bitwig runs without GENESIS.

## 5. Install GENESIS

1. **Quit Bitwig completely.** GENESIS.exe refuses to install while Bitwig runs.
2. Click **Install / Update GENESIS** and confirm. It copies:
   - the GENESIS device to `C:\BML-devices\genesis\`,
   - the GENESIS Bridge extension to `Documents\Bitwig Studio\Extensions\`,
   - the Grid module (if included in this GENESIS.exe) to `C:\BML-devices\genesis\`.

   Each file is checked (SHA-256). A different file already there is backed up first to
   `%LOCALAPPDATA%\GENESIS\backup\`.
3. Last step, **Block outside access to GENESIS (port 58017)**: GENESIS explains it, you
   click **Continue**, and Windows asks for permission: click **Yes**. See step 9.
4. Start Bitwig **through Patchbay (Load)**. The checklist lines *... installed* turn green.

To update later: get the new GENESIS.exe, quit Bitwig, click Install / Update again.
Nothing updates on its own.

## 6. The GENESIS track

In a new Bitwig project:

1. Add an **instrument track**, name it `GENESIS`. Leave the instrument slot empty.
2. From the browser insert **GENESIS** (category Note FX, creator GENESIS).
3. **Track input = No input.** GENESIS needs no MIDI input: new banks arrive through its
   own parameters. Never leave it on "All ins" (your keyboard or other inputs would reach
   GENESIS).
4. **Monitor:** leave it at the default. (Earlier builds needed monitor **On** for the bridge's
   notes to arrive; parameter delivery does not depend on it. *Not yet verified in Bitwig:*
   if new banks never arrive, set monitor **On** and report it.)
5. The GENESIS track itself must not send to any hardware port. Only the four HW
   Instrument devices in step 7 talk to synths.

Save this project as your **template** (File > Save as, e.g. `GENESIS Template`) so the
setup is done once.

## 7. Route the four parts to your synths

GENESIS plays Melody on channel 1, Pad on 2, Bass on 3, Counter on 4. Pick one option.

### Option A: everything on the GENESIS track (recommended)

1. After GENESIS, insert an **Instrument Layer** with **4 layers**.
2. Select layer 1, in the Inspector set its **Channel** filter to **1**. Layer 2 -> 2,
   layer 3 -> 3, layer 4 -> 4. Set each filter **while that layer is selected**, then click
   the other layers to check (Bitwig can reset a filter to "All" otherwise).
3. In each layer insert **HW Instrument**: MIDI out = your synth's MIDI interface, channel =
   the channel your synth listens on. (Without synths, for testing: the optional ports
   `GENESIS Melody` / `Pad` / `Bass` / `Counter`.)

### Option B: one track per synth

1. Turn off any Instrument Layer on the GENESIS track.
2. Add four instrument tracks. On each: **Note Receiver** (source = the GENESIS device,
   Mutes: Input on) -> **Channel Filter** (only that part's channel) -> **HW Instrument**
   (your synth's port and channel).

Both options were checked on a real Bitwig 6.1.7: each port received only its own part,
no duplicates, no stuck notes.

**Avoid feedback:** set every unused track input to **No input**, and switch off "MIDI
thru/echo" on synths that send MIDI back on the same interface. Your drum machine keeps
its own track and clock; GENESIS does not send to it.

## 8. Controls and the GENESIS Bridge

### Remote Controls (knobs and buttons)

The GENESIS device has no ready-made Remote Controls page. Make one once and save it in
your template:

1. Select the GENESIS device, open the Remote Controls panel, click **+** to add a page.
2. Assign eight knobs, for example: Density, Steps, Rotation, Division, Bass Act,
   Pad Act, Ctr Act, Variation.
3. Buttons (AI Rhythm, New Melody, New Composition, Revert) are 0..1 parameters: a
   value going above half triggers once; holding it does nothing more. Map them like knobs.

Map a hardware controller: **Settings > Controllers**, add your controller (or "Generic
MIDI Keyboard"), set its Remote Controls CC numbers. Takeover mode **Catch** (default)
ignores a knob until it passes the current value; buttons must go 0 -> 127. Use
**Immediate** if you prefer jumps.

### GENESIS Bridge (needed for AI banks)

Once per PC:

1. Start Bitwig through Patchbay.
2. **Settings > Controllers > Add controller > GENESIS > Bridge**. It has **no MIDI ports**:
   there is nothing to choose. (If you used bridge 0.2 before, remove that controller entry
   and add it again after installing 0.3: the old entry still lists a MIDI input.)
3. In the controller's preferences set **GENESIS device UUID** to
   `834dbe83-ac35-5307-bd60-8201783f1f5f`, then restart the extension (or restart
   Bitwig) so the setting takes effect.
4. Leave **Enable test operations (transport, arm, monitor) - UNSAFE** **off**.

Per project (save it in your template):

5. Open the **GENESIS Bridge** panel (its icon in Bitwig's title bar) and set
   **Slot 1 track** to the exact name of the track holding GENESIS (`GENESIS`).
6. Nothing else: the track input stays **No input** (step 6).

The AI service (step 10) must run as your normal Windows user, not inside a sandbox or
as another account: the bridge reads the token from your real
`%LOCALAPPDATA%\GENESIS\service.token`. Otherwise the bridge refuses with
`bridge_refused:service_token_unavailable`.

How a bank travels: the bridge writes it 64 symbols at a time into the device's hidden
*Mailbox* parameters (about 30 ms per batch; a 4-bar bank takes about 1 s, a 16-bar bank
about 3 s). The service starts sending early enough for that, and the device takes a batch
only when its check value matches, so a half-written batch is never used. The mailbox
parameters are not automatable and do not appear on the panel; ignore them if Bitwig lists
them (for example under "Parameters" in the Inspector). *Not yet verified in Bitwig.*

### Using the buttons

With the AI service running (step 10) and the bridge set up as above, the device
buttons on GENESIS start a new bank:

* **AI RHYTHM**: new rhythm for the current key and scale.
* **NEW MELODY**: new melody.
* **NEW COMP**: a whole new composition. Use this after changing Genre, Key, Scale or
  Phrase. AI RHYTHM and NEW MELODY ignore those changes.
* **REVERT**: go back to the previous bank.

A new bank starts playing at the next phrase boundary while the transport runs. The
service log (`%LOCALAPPDATA%\GENESIS\logs\service.log`) shows each press. Without the service
the buttons do nothing, and the device keeps playing its built-in bank.

Limits (the button path has passed simulated tests but has not been tested in Bitwig yet):

* **Arranger loop:** works with any loop length. The new bank lands about one phrase of
  played time after the next bar, counted across loop wraps, always on a bar line.
* Ignored presses (key, scale or phrase changed: press NEW COMP) show only in the log.
* One saved bank per slot is shared across projects. Your first press in another project
  builds on the last bank of that slot.

### Song tab: match a reference track

GENESIS.exe > **Song** > *Choose song...* > **Analyze** reads an audio file on this PC;
the audio is never uploaded. By default it analyzes a 150-second section (tick
*Whole song* for all of it). It finds key, scale, phrase length, density, grid and lane
activity, plus a genre guess. Rows below their confidence threshold, and Genre, start
unticked: double-click a row to tick or untick it. **Apply ticked to GENESIS** writes the
ticked values onto the device in the chosen slot (1 = the "Slot 1 track"); the AI service
must be running. Then press **NEW COMP**. Set the tempo and meter in Bitwig yourself:
the tab shows what it found.

## 9. Firewall (part of Install)

The bridge uses Bitwig's remote socket on TCP port **58017**. Bitwig opens that port to
your whole network and it cannot be limited to this PC. If Windows asks whether Bitwig
may use the network, choose **Cancel / do not allow**.

Install / Update ends by adding one Windows Firewall rule, **GENESIS - block inbound TCP
58017** (inbound, block, TCP port 58017, all network profiles). Windows shows its
permission prompt (UAC): click **Yes**. No other firewall rule is touched, and running
Install again replaces the rule instead of adding a second one.

GENESIS on this PC keeps working with the rule in place: Windows Firewall does not filter
connections inside the same PC (loopback), which is how the AI service talks to Bitwig.

Clicked **Skip** or **No**? The checklist shows *Skipped: other computers on your network
can reach port 58017* (a warning, nothing breaks). Click **Add firewall rule** (or
double-click that line) to try again. Advanced/manual: `packaging\firewall.ps1`.

## 10. AI: API key, models, offline use

### API key

AI ideas use Anthropic's API (paid per use). Without a key everything else works: the
built-in local generator runs on your PC for free.

- **First start:** if no key is found, a small window opens. Paste your key and click
  **Save**, or click **Run offline (no AI)**.
- The key is saved in **Windows Credential Manager** for your Windows account on this PC
  only. It is **not** in the GENESIS folder, so copying GENESIS to another PC never copies the key.
- **Set API key** in GENESIS.exe changes it later.
- **Each person should use their own key**, with a monthly **spend limit** set in the
  Anthropic console. Never share or post a key.
- Optional alternative: a text file `.env` next to GENESIS.exe (or in the repo root) with
  `ANTHROPIC_API_KEY=...`. Anyone who copies that folder gets the key: don't share it,
  never commit it.

GENESIS.exe shows only where the key comes from (env / .env / saved on this PC /
missing), never the key.

### Start the AI service

Click **Start AI service**. The status line shows *running on 127.0.0.1:PORT*. It runs
hidden; closing the GENESIS window stops it. If it stops, playback continues unchanged;
you only lose new AI ideas.

### Model choice

The **Model** list on the Status tab:

| Model | Price per million tokens (in / out) |
|---|---|
| Opus 5.5 (default) | $4 / $20 |
| Sonnet 5.5 | $2 / $10 |
| Haiku 5.5 | $0.10 / $0.50 |
| Offline (no AI) | free |

A change applies to the next generation, never to one already running.

### Comparing models

The **Models** tab shows per model: calls, success rate, failures (invalid output /
refusal / timeout / API error), typical and slow response time (p50 / p95), tokens,
cost, cost per approved bank, fitness score, approval rate and your ratings. Choose
"This session", "Today" or "All". It refreshes every 5 seconds.

Rate by ear: while a bank plays, click a thumb up/down (with a short note if you like).
The rating goes to the bank playing now. Over a few sessions this shows which model you
like for which style. **Export CSV** saves the table.

### Fully offline

Choose **Offline (no AI)** in the Model list (or never enter a key). Advanced:
`.venv\Scripts\python -m genesis_service --provider local`. Nothing leaves your PC.

## 11. Every session

1. Patchbay > **Load** (starts Bitwig with GENESIS).
3. Open your GENESIS template or project.
4. GENESIS.exe > **Start AI service** (needed for the device buttons and the Song tab).

## Uninstall

Quit Bitwig, click **Uninstall** in GENESIS.exe. It moves the GENESIS files to
`%LOCALAPPDATA%\GENESIS\backup\` and offers to remove the firewall rule (Windows asks
for permission again; only the GENESIS rule is removed). Advanced path: `packaging\uninstall.ps1` (moves the GENESIS files to
`%LOCALAPPDATA%\GENESIS\backup\`, nothing is deleted outright). By hand: delete
`C:\BML-devices\genesis\GENESIS*.bwdevice`/`.bwmodule` and
`Documents\Bitwig Studio\Extensions\GENESIS Bridge.bwextension`. Remove a saved key in
Windows **Credential Manager** > Windows Credentials (entry `GENESIS/ANTHROPIC_API_KEY`),
or from a source checkout with `python -m genesis_service --forget-key`.

---

## Advanced: PowerShell scripts (developers, from the repository)

The same install with scripts, from the repo root (Windows PowerShell 5.1, no admin):

```powershell
# 1. build the artifacts (see host/nitro and host/extension), then record their hashes
powershell -ExecutionPolicy Bypass -File packaging\pin.ps1
#    a builder wrote elsewhere?  -Import "device=C:\path\GENESIS.bwdevice"
# 2. check, plan, install
powershell -ExecutionPolicy Bypass -File packaging\verify.ps1
powershell -ExecutionPolicy Bypass -File packaging\install.ps1 -DryRun
powershell -ExecutionPolicy Bypass -File packaging\install.ps1
# 3. remove again (files are moved to %LOCALAPPDATA%\GENESIS\backup\...-uninstall)
powershell -ExecutionPolicy Bypass -File packaging\uninstall.ps1 [-RestoreBackup]
# firewall: prints the same rule GENESIS.exe adds; -Apply only from an administrator PowerShell
# (-Remove to delete it, -BitwigOnly to limit it to BitwigStudioApp.exe)
powershell -ExecutionPolicy Bypass -File packaging\firewall.ps1
```

`packaging\manifest.json` lists every component with source, destination and pinned
SHA-256. `install.ps1` refuses while Bitwig runs, refuses unpinned or changed files, backs
up replaced files and writes `%LOCALAPPDATA%\GENESIS\install-record.json` (GENESIS.exe
writes the same record). Build GENESIS.exe: `packaging\build_exe.ps1 -InstallPyInstaller`.

Companion service from source:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[service,host]"
.venv\Scripts\python -m genesis_service --provider anthropic   # key prompt if none saved
.venv\Scripts\python -m genesis_service --provider local       # offline
.venv\Scripts\python -m genesis_service --set-key | --forget-key
```
