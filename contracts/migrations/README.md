# Contract versioning and migrations

Current: **schemaVersion 1** for every document (`types.SCHEMA_VERSION`).
There are no migrations yet.

## Policy

* Every persisted or wire document carries an integer `schemaVersion`.
  Schemas are immutable once released: `schemas/<name>.v1.json` is never edited
  incompatibly; a breaking change adds `<name>.v2.json`.
* Breaking = anything an old reader would reject or misread: renamed/removed
  fields, new required fields, narrower ranges, changed units or semantics,
  changed canonicalization or hash preimages. Because schemas are strict
  (`additionalProperties: false`), adding an optional field is also breaking
  for readers and needs a version bump.
* `algorithmVersion` (`genesis-core/N`) versions the musical engine separately.
  A snapshot whose algorithm version differs from the running engine fails
  `validate_snapshot` (`ALGORITHM_VERSION`) instead of silently rendering
  different notes; algorithm upgrades ship a snapshot migration that pins or
  re-derives what changed.
* Hash preimages carry their own tag (`genesis.pitch/1`, `genesis.rhythm/1`,
  `genesis.snapshot/1`). Changing a preimage bumps the tag and the golden
  vectors in the same change.
* Readers accept versions `1..current`; newer versions are rejected
  (`UnsupportedVersion`) and, for persisted state, the host loads the
  deterministic starter bank with a warning (spec §8). Migrations run offline
  (load time, worker thread), never on the realtime thread.
* Migrations are mandatory-tested: each step gets a fixture pair
  `fixtures/migrations/<name>.v<n>.json` -> `<name>.v<n+1>.json` and a test
  that the migrated document validates against the new schema and
  re-serializes byte-identically (canonical JSON).

## Registry design

`genesis_core.serialize`:

```python
MIGRATIONS: Dict[int, Callable[[dict], dict]] = {}   # n -> upgrade from v n to v n+1

def migrate(doc) -> doc:   # called by snapshot_from_dict, request_from_dict, device_state_from_dict
    v = doc["schemaVersion"]
    reject v < 1 or v > SCHEMA_VERSION
    while v < SCHEMA_VERSION: doc = MIGRATIONS[v](dict(doc)); v = doc["schemaVersion"]
```

Rules for a migration step:

1. Pure function of the input document; deterministic; no I/O, no randomness
   (if a new field needs a value, derive it from existing content or use the
   documented default).
2. Sets `schemaVersion` to `n+1` and returns a document valid against
   `<name>.v<n+1>.json`.
3. Never changes musical content silently: if the bank or rules cannot be
   represented exactly, the step raises and the caller falls back per §8.
4. Recomputes `hashes`/`checksum` only after migrating (old checksums are
   verified first against the old canonical form).
5. One registry per document kind if kinds diverge; today all documents share
   the single version line, so one registry suffices.
