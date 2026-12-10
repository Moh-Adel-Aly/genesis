# GENESIS — agent guide

Read `docs/spec.md` first. It is the authority; this file only says how the repo is organized.

## Rules
- Priority: uninterrupted deterministic output > hardware-first performance > blind surprise > coherent 4-part music > Grid extensibility.
- Never fabricate SDK symbols, build commands, host test outcomes or screenshots. Host-dependent work without a real Bitwig run is marked **BLOCKED**, not passed.
- Do not modify the user's Bitwig installation, Patchbay install, or any repository outside this one.
- Third-party code: check its license before copying. GPL (e.g. OpenWig) is reference-only. Record every reused repo + commit + license in `docs/third-party.md`.
- Shared data model: `core/genesis_core/types.py`. Do not rename fields there without updating schemas, hashing and golden vectors together.
- Tests distinguish `simulated` (reference engine) from `host` (real Bitwig). Test files name the spec test ID (T01…T28) they cover.

## Layout and ownership
| Path | Contents |
|---|---|
| `core/genesis_core/` | prng, euclid, bank, gates, pitch, render, starter (engine) · canonical, hashing, serialize, validate (contracts) · transport, triggers, controls, notes, statemachine (transport sim) · scoring, search (generation) |
| `contracts/` | JSON Schemas (`schemas/`), fixtures, migrations |
| `service/genesis_service/` | loopback API, job coordinator, planner/reviewer providers, prompts |
| `host/` | Patchbay/Nitro adapters — only from verified upstream sources |
| `tests/unit`, `tests/golden`, `tests/integration`, `tests/host` | see spec §9 |

## Commands
```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[service,dev]"
.venv\Scripts\python -m pytest
```
