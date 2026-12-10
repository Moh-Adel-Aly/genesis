# GENESIS

AI-assisted modular performance sequencer for Bitwig Studio: one master Euclidean rhythm and one shared pitch bank drive four lanes (melody, pad, bass, counter) to external synths, with blind, phrase-synced AI reveals. Spec: [docs/spec.md](docs/spec.md). Agent rules: [AGENTS.md](AGENTS.md).

## Status
| Milestone | State |
|---|---|
| M0 host feasibility | Toolchain installed; spikes A/B/C **BLOCKED** pending Bitwig licence activation and first host run ([docs/host-matrix.md](docs/host-matrix.md), [ADR 0001](docs/adr/0001-integration-strategy.md)) |
| M1 reference engine | Done (simulated): PCG32, Euclid, bank, gate grammar, pitch rules, renderer, golden vectors, 10k fuzz |
| M2 playable native MVP | Reference model done (triggers, overrides, state machine, note registry, transport sim incl. Revert + latency offsets); native host port not started |
| M3 AI | Local planner/reviewer, scoring, search, loopback service, Anthropic provider done; live-model test T24 not run |
| M4/M5 | Not started |

All results so far are **simulated reference tests**, not real-Bitwig tests.

## Setup and test
```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[service,dev,host]"
.venv\Scripts\python -m pytest
```
Shorter fuzz: set `GENESIS_FUZZ_EXAMPLES=500`. Live AI test: set `ANTHROPIC_API_KEY` and run `pytest -m live_ai`.

## Run the companion service
```powershell
.venv\Scripts\python -m genesis_service --provider local
```
Binds 127.0.0.1 only; token in `%LOCALAPPDATA%\GENESIS\service.token`. `--provider anthropic` opts into remote inference.
