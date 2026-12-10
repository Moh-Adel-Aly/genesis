# GENESIS data contracts (v1)

Application-owned wire and persistence formats (spec §6, §8). These are not
claims about any Patchbay/Bitwig API.

| Schema (`schemas/`) | Purpose | Python |
|---|---|---|
| `request.v1.json` | `POST /v1/jobs` body (§6.1) | `serialize.request_from_dict / request_to_dict`, `validate.validate_request` |
| `snapshot.v1.json` | Active/candidate snapshot (§6.2) | `serialize.snapshot_to_dict / snapshot_from_dict / snapshot_document / parse_snapshot_document`, `validate.validate_snapshot(_document)` |
| `note_event.v1.json` | One rendered note | `serialize.note_event_to_dict / note_event_from_dict` |
| `recipe.v1.json` | Planner output (§6.4, `providers.Recipe`) | `validate.validate_recipe` |
| `review.v1.json` | Reviewer output (§6.4, `providers.Review`) | `validate.validate_review(doc, candidate_ids=, kind=)` |
| `job_status.v1.json` | `/v1/jobs` responses (§6.3) | schema only |
| `device_state.v1.json` | Persisted host state: active + previous snapshot (Revert, F13), manual overlay, pending settings (§8) | `serialize.DeviceState`, `device_state_to_dict / from_dict`, `validate.validate_device_state` |

All schemas are JSON Schema 2020-12, strict (`additionalProperties: false`),
camelCase, and cross-reference each other by `$id`
(`https://genesis.invalid/contracts/schemas/<name>.v1.json`; `.invalid` is a
reserved, never-resolvable TLD, the ids are names only). Rules that JSON Schema
cannot express (bank cells in key/scale, `degreeWeights` length = scale length,
`pulses <= steps`, unique routing channels, uint64 upper bound of seeds, arm /
reveal ticks, ...) live in `genesis_core.validate`.

## Wire naming

Wire names are the mechanical camelCase of `core/genesis_core/types.py`. The
spec's prose names map as follows:

| Spec §6.2 | Wire | Python |
|---|---|---|
| `pitchDomain` | `pitch` | `Snapshot.pitch` |
| `perLanePitchRules` | `pitch.laneRules.<lane>` | `PitchDomain.lane_rules` |
| `rhythmDomain` | `rhythm` | `Snapshot.rhythm` |
| `perLaneGateRules` | `rhythm.laneGates.<lane>` | `RhythmDomain.lane_gates` |
| `effectiveForceSteps` | `rhythm.forceSteps` | `RhythmDomain.force_steps` |
| routing | `constraints.channels`, `constraints.latencyOffsetMs` | `Constraints.channels`, `.latency_offsets_ms` |

Specifics:

* `pitchSeed`, `rhythmSeed`, request `seed`: uint64 as decimal string, no sign,
  no leading zeros, `<= 18446744073709551615`.
* `transformProbs` is an ordered array of `{transform, probability}` (order is
  preserved for exact round trips); `transform` is `"third"` or a semitone
  count `"0".."24"`.
* `durationTicks: 0` = lane default (engine), else 10..3840.
* Bar masks (`restMasks`, `suggestedBarMask`) are per bar or a repeating group
  whose length divides `phraseBars` (bar index mod length, like
  `gates.bar_allowed`). A missing `restMasks` lane / empty mask = all bars allowed.
  Request `restMasks` must be per bar (length = `phraseBars`).
* `transitionFactors` is omitted when absent (never `null`).
* `eventSchedule`, `hashes`, `review`, `checksum` are optional derived members
  of a snapshot *document*; `snapshot_from_dict` ignores them,
  `parse_snapshot_document` verifies `checksum` and `hashes` when present.
* Payload limit: 256 KiB of canonical JSON per request / snapshot document
  (`serialize.MAX_PAYLOAD_BYTES`); a device state may hold two snapshots and is
  limited to 640 KiB with each embedded snapshot still <= 256 KiB.
  A 16-bar snapshot document with hashes and checksum fits (tested).

## Canonical JSON (`genesis_core.canonical.canonical_json(obj) -> bytes`)

RFC 8785 (JCS) compatible:

1. Objects: members sorted by key comparing **UTF-16 code units** (not code
   points); duplicate keys rejected.
2. No insignificant whitespace; output encoded as UTF-8.
3. Strings: escape `"` and `\`, control characters U+0000..U+001F as `\b \t \n
   \f \r` or `\u00xx` (lowercase hex). Everything else (including `/`, DEL,
   U+2028, non-ASCII) is literal. Lone surrogates are rejected.
4. Numbers: ECMAScript `Number.prototype.toString`: shortest round-trip
   digits; plain notation for 1e-6 <= |x| < 1e21, otherwise `d.ddde±n`; `-0`
   prints as `0`; NaN / ±Infinity are rejected.
   Python `int` within ±(2^53−1) prints as plain decimal. Larger ints are
   accepted only when they denote a double exactly or are its ECMAScript
   rendering (so canonical output parsed by Python re-canonicalizes to the
   same bytes); others are rejected. That is why uint64 values are strings.
5. `true`/`false`/`null`; Python tuples are arrays; `str` Enums emit their value.

## Hashes

Format: `"sha256:" + 64 lowercase hex`, SHA-256 over the canonical JSON of a
tagged preimage (`genesis_core.hashing`):

| Hash | Preimage | Covers | Excludes |
|---|---|---|---|
| `pitchSha256` | `{"hash":"genesis.pitch/1","root","scale","pitch":<pitch wire dict>}` | bank, bankResolutionTicks, degreeWeights, transitionFactors, octaveUpProbability, anchor, laneRules (range, offset, transforms, pad voices, root/fifth bias, harmonic anchor), pitchSeed, key/scale | rhythm, constraints, identity, derived data |
| `rhythmSha256` | `{"hash":"genesis.rhythm/1","phraseBars","rhythm":<effective rhythm wire dict>}` | steps, pulses, rotation, divisionTicks, laneGates (template, window, delay, chances, duration, velocities, suggestedBarMask, activity), rhythmSeed, forceSteps; optional knob overlay applied first (`rhythm_sha256(s, controls)`) | pitch, constraints, identity, derived data |
| `fullSha256` | `{"hash":"genesis.snapshot/1","snapshot":<snapshot_to_dict(s)>}` minus `constraints.latencyOffsetMs` | identity (generationId, requestId, parentRevision, versions), settings, both domains, constraints (masks, locks, ranges, routing channels, pad limit, chromatic flag) | `eventSchedule` (derived cache), `review`, `hashes`, `checksum`, latency offsets |
| `checksum` | the whole document without its `checksum` member | everything else in the document, including cache, review, hashes and latency offsets | itself |

Frozen-domain rules (§2.2, §5.2): AI Rhythm candidates must keep
`pitchSha256`; New Melody candidates must keep `rhythmSha256` (without
overlay); New Composition may change both but not locked fields.
`activeSnapshotRef` in a request is the active snapshot's `fullSha256`.

**Latency offsets (F14)** are output-stage only (spec §1: they never change
hashes): excluded from all three hashes so recalibrating a synth does not
invalidate snapshot references or frozen-domain checks, and not treated as a
constraint mutation of a candidate. They are covered by `checksum`.

Golden hashes for `fixtures/snapshot.valid.starter.json` are locked in
`tests/unit/test_hashing.py`; changing a preimage requires a new hash tag
(`/2`) and updating golden vectors together.

## Fixtures

`fixtures/manifest.json` lists every fixture with `schemaValid` and expected
`semanticCodes`. Naming: `<schema>.valid.*` (passes everything),
`<schema>.invalid.*` (fails the schema), `<schema>.semantic.*` (passes the
schema, fails `genesis_core.validate` with the listed codes). Snapshot fixtures
are frozen data from `starter_snapshot`; their `eventSchedule` is not
asserted against the live engine (render parity is tested in
`tests/unit/test_validate.py`).

## Versioning

See `migrations/README.md`.
