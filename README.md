# GENESIS

AI-assisted modular performance sequencer for Bitwig Studio: one master Euclidean rhythm and one shared pitch bank drive four lanes (melody, pad, bass, counter) to external synths, with blind, phrase-synced AI reveals. Spec: [docs/spec.md](docs/spec.md). Agent rules: [AGENTS.md](AGENTS.md).

## Status
| Milestone | State |
|---|---|
| M0 host feasibility | Spikes A/B/C **PASS on host** (Bitwig 6.1.7 + Patchbay; [docs/host-matrix.md](docs/host-matrix.md) §5/§6, [ADR 0001](docs/adr/0001-integration-strategy.md)) |
| M1 reference engine | Done: PCG32, Euclid, bank, gate grammar, pitch rules, renderer, golden vectors, 10k fuzz |
| M2 playable native MVP | Reference model done (triggers, overrides, state machine, note registry, transport sim incl. Revert + latency offsets); native Bitwig device **in progress** |
| M3 AI | Local planner/reviewer, scoring, search, loopback service, Anthropic provider done; live-model test T24 not run |
| M4 hardening | Partial host evidence: offline bounce, save/reopen persistence, duplicate track, transport stress, Option B routing pass. Soak (T20), note audit (T15) and latency (T26/T30) tools in `tests/host/`, not yet run on the native device |
| M5 packaging | `GENESIS.exe` launcher (bundles the device, bridge and Grid module), install/verify/uninstall scripts, setup + troubleshooting docs. GUI flow not yet run on the host |

Host results are listed in docs/host-matrix.md. Everything else is simulated reference tests.

## Install (musician)
Double-click **`GENESIS.exe`**. If Windows SmartScreen appears, click *More info → Run anyway*. The window checks Bitwig (6.1.10 or 6.1.7; 6.1.10 also needs Patchbay's 6.1.10 map pack), Patchbay and the Nitro Devices framework (no loopMIDI or other virtual MIDI port is needed: AI banks reach the device through its own hidden parameters), installs the device and bridge (close Bitwig first), adds the firewall rule that blocks other computers from reaching port 58017 (click **Yes** on the Windows prompt; local use keeps working since the firewall does not filter loopback). Start the AI service with *Start AI service*; the device buttons need it. *Uninstall* removes the files and offers to remove that rule. Step-by-step guide: [docs/setup.md](docs/setup.md); problems: [docs/troubleshooting.md](docs/troubleshooting.md).

**API key:** on first start GENESIS asks for your Anthropic API key and saves it in Windows Credential Manager on this PC (entry `GENESIS/ANTHROPIC_API_KEY`), not in the GENESIS folder. Choose *Run offline (no AI)* to use the local generator without any key. Lookup order: environment variable → optional git-ignored `.env` in the repo root (see `.env.example`) → Credential Manager → prompt. The *Model* dropdown picks Opus / Sonnet / Haiku 5.5 or Offline. The *Models* tab compares them by cost, speed, approval rate and your 👍/👎 ratings.

## Install (advanced, PowerShell)
Scripts are in [`packaging/`](packaging/). Only `firewall.ps1 -Apply` needs admin; install/uninstall refuse to run while Bitwig is open.
```powershell
powershell -ExecutionPolicy Bypass -File packaging\verify.ps1              # read-only status
powershell -ExecutionPolicy Bypass -File packaging\pin.ps1 -Import device=<path>   # pin artifact hashes in manifest.json
powershell -ExecutionPolicy Bypass -File packaging\install.ps1 -DryRun     # then without -DryRun
powershell -ExecutionPolicy Bypass -File packaging\uninstall.ps1           # -RestoreBackup puts back what was replaced
powershell -ExecutionPolicy Bypass -File packaging\firewall.ps1            # prints the same TCP 58017 block rule GENESIS.exe adds; -Apply (admin) creates it
powershell -ExecutionPolicy Bypass -File packaging\build_exe.ps1           # builds packaging\dist\GENESIS.exe (needs the "packaging" extra)
```

## Setup and test (developers)
```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[service,dev,host]"     # extras: "soak" (psutil), "packaging" (PyInstaller)
.venv\Scripts\python -m pytest
```
Shorter fuzz: set `GENESIS_FUZZ_EXAMPLES=500`. Live AI test: provide a key (see above) and run `pytest -m live_ai`.

## Run the companion service
```powershell
.venv\Scripts\python -m genesis_service --provider local          # fully offline
.venv\Scripts\python -m genesis_service --provider anthropic      # uses the key; --set-key / --forget-key manage it
```
The service binds 127.0.0.1 only and keeps its token in `%LOCALAPPDATA%\GENESIS\service.token`. `--provider anthropic` opts into remote inference.

## Getting a new version

Every new build is published as a release of this private GitHub repo. The newest
`GENESIS.exe` is always at the same link (sign in to GitHub first):

https://github.com/Moh-Adel-Aly/genesis/releases/latest/download/GENESIS.exe

All versions and their notes: https://github.com/Moh-Adel-Aly/genesis/releases
To publish one: `packaging\\build_exe.ps1`, commit, then `packaging\\release.ps1 -Notes "..."`.
