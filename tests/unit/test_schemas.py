"""JSON Schemas + fixtures (spec §5.2 schema/version, §6.1-§6.4, §8). Covers T19/T24/T27 contract parts (simulated)."""
import json
from collections import Counter
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st
from jsonschema import Draft202012Validator

from genesis_core.serialize import request_from_dict, request_to_dict, snapshot_from_dict, snapshot_to_dict
from genesis_core.validate import (
    SCHEMA_NAMES, load_schema, schema_violations, validate_device_state, validate_request,
    validate_snapshot_document,
)

FIX = Path(__file__).resolve().parents[2] / "contracts" / "fixtures"
MANIFEST = json.loads((FIX / "manifest.json").read_text(encoding="utf-8"))["fixtures"]


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def semantic(schema, doc):
    if schema == "request":
        return validate_request(doc)
    if schema == "snapshot":
        # cache parity against the live engine is tested in test_validate; fixtures are frozen data
        return validate_snapshot_document(doc, render_events=False, check_cache=False)
    if schema == "device_state":
        return validate_device_state(doc)
    return schema_violations(schema, doc)


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_schema_is_valid_2020_12_and_strict(name):
    sch = load_schema(name)
    Draft202012Validator.check_schema(sch)
    assert sch["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert sch["additionalProperties"] is False
    assert sch["$id"].endswith(f"/{name}.v1.json")


def test_manifest_covers_every_fixture_file():
    files = {p.name for p in FIX.glob("*.json")} - {"manifest.json"}
    assert files == {f["file"] for f in MANIFEST}


def test_each_schema_has_valid_and_invalid_examples():
    valid = Counter(f["schema"] for f in MANIFEST if f["schemaValid"] and not f["semanticCodes"])
    invalid = Counter(f["schema"] for f in MANIFEST if not f["schemaValid"] or f["semanticCodes"])
    for name in SCHEMA_NAMES:
        assert valid[name] >= 1 and invalid[name] >= 3, name


@pytest.mark.parametrize("entry", MANIFEST, ids=[f["file"] for f in MANIFEST])
def test_fixture(entry):
    doc = load(entry["file"])
    schema_ok = not schema_violations(entry["schema"], doc)
    assert schema_ok == entry["schemaValid"]
    if not schema_ok:
        return
    got = {v.code for v in semantic(entry["schema"], doc)}
    if entry["semanticCodes"]:
        assert set(entry["semanticCodes"]) <= got, got
    else:
        assert got == set()


def test_ai_recipe_cannot_reach_outside_whitelist():
    from genesis_core.providers import MUTABLE_FIELDS
    from genesis_core.types import Lane, RequestKind
    for kind, fields in MUTABLE_FIELDS.items():
        for fid in fields:
            for lane in Lane:
                doc = {"schemaVersion": 1, "kind": kind.value, "provider": "local", "isAi": False,
                       "fields": {fid.format(lane=lane.value): 1}}
                assert schema_violations("recipe", doc) == [], (kind, fid)
    rhythm_with_pitch = {"schemaVersion": 1, "kind": RequestKind.RHYTHM.value, "provider": "local",
                         "isAi": False, "fields": {"pitch.degreeWeights": [0.5]}}
    assert schema_violations("recipe", rhythm_with_pitch)


@settings(max_examples=40, deadline=None)
@given(st.sampled_from(["request.valid.composition_ref.json", "request.valid.rhythm_with_snapshot.json"]),
       st.integers(0, 2**64 - 1), st.floats(0, 1, allow_nan=False), st.integers(0, 2**53 - 1))
def test_property_request_round_trip_stays_schema_valid(name, seed, variation, rev):
    d = load(name)
    d["seed"], d["settings"]["variation"], d["activeRevision"] = str(seed), variation, rev
    assert schema_violations("request", d) == []
    d2 = request_to_dict(request_from_dict(d))
    assert d2 == d and schema_violations("request", d2) == []


def test_serialized_snapshots_are_schema_valid():
    for f in MANIFEST:
        if f["schema"] == "snapshot" and f["schemaValid"] and not f["semanticCodes"]:
            d = snapshot_to_dict(snapshot_from_dict(load(f["file"])))
            assert schema_violations("snapshot", d) == []
