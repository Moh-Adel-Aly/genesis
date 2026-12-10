"""Service + real core engine, simulated (no host). T06/T10/T23/T24/T27.

Skipped automatically when the core generation modules are missing. The
``live_ai`` test performs a real Anthropic API call and only runs when
ANTHROPIC_API_KEY is set (T24); everything else uses a fake client.
"""
import json
import os
import time
import uuid
from types import SimpleNamespace

import pytest

search = pytest.importorskip("genesis_core.search")
serialize = pytest.importorskip("genesis_core.serialize")
starter = pytest.importorskip("genesis_core.starter")
validate = pytest.importorskip("genesis_core.validate")
pytest.importorskip("genesis_core.local_provider")

from fastapi.testclient import TestClient  # noqa: E402

from genesis_core.types import EffectiveControls, Lane  # noqa: E402
from genesis_service.app import create_app  # noqa: E402
from genesis_service.config import ServiceConfig  # noqa: E402
from genesis_service.generation import make_core_generator  # noqa: E402
from genesis_service.providers import fields as pfields  # noqa: E402

TOKEN = "k" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def wire_request(kind="composition", instance=None, seed=123456789, a=1, c=1, g=1):
    active = starter.starter_snapshot(seed=7)
    bars = active.settings.phrase_bars
    req = serialize.GenerationRequest(
        request_id=str(uuid.uuid4()), instance_id=instance or str(uuid.uuid4()),
        kind=kind, active_revision=a, control_revision=c, config_revision=g,
        arm_tick=0, earliest_reveal_tick=bars * 3840, settings=active.settings,
        pitch_mask=(True,) * len(active.settings.scale),
        rest_masks={l: (True,) * bars for l in Lane},
        controls=EffectiveControls(variation=0.5), seed=seed, active_snapshot=active)
    return serialize.request_to_dict(req)


def make(provider_mode="local", client_factory=None):
    cfg = ServiceConfig(allowed_hosts=("testserver",), provider_mode=provider_mode)
    gen = make_core_generator(cfg, client_factory=client_factory)
    return TestClient(create_app(cfg, TOKEN, generator=gen))


def wait_terminal(client, job, instance, timeout=60.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r = client.get(f"/v1/jobs/{job}", params={"instanceId": instance}, headers=AUTH).json()
        if r["status"] in ("ready", "failed", "canceled"):
            return r
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_request_fixture_passes_core_validation():
    assert validate.validate_request(wire_request()) == []


def test_local_end_to_end_ready_snapshot_is_valid():
    client = make()
    b = wire_request("composition")
    r = client.post("/v1/jobs", json=b, headers=AUTH)
    assert r.status_code == 202, r.text
    res = wait_terminal(client, r.json()["jobId"], b["instanceId"])
    assert validate.schema_violations("job_status", res) == []
    assert res["status"] == "ready", res
    assert res["isAi"] is False and res["provider"] == "local"
    snap = serialize.snapshot_from_dict(res["result"])
    assert validate.validate_snapshot(snap) == []
    assert snap.request_id == b["requestId"]


def test_core_validator_rejects_bad_request_at_http_layer():
    client = make()
    b = wire_request()
    b["settings"]["pitchMask"] = [True, False]          # wrong length
    r = client.post("/v1/jobs", json=b, headers=AUTH)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_request"


# --- AI provider through the real search, with a fake Anthropic client ----------------
def _resp(obj):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(obj))],
                           stop_reason="end_turn", model="claude-opus-5-5")


class ScriptedClient:
    """Answers planner/reviewer calls by reading the structured-output schema it is sent."""

    def __init__(self, broken=False):
        self.broken = broken
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def with_options(self, **_):
        return self

    def _create(self, **kw):
        self.calls.append(kw)
        if self.broken:
            return SimpleNamespace(content=[SimpleNamespace(type="text", text="I think steps=999")],
                                   stop_reason="end_turn", model="m")
        props = kw["output_config"]["format"]["schema"]["properties"]
        if "fields" in props:
            allowed = props["fields"]["items"]["properties"]["fieldId"]["enum"]
            fields = []
            if "rhythm.pulses" in allowed:
                fields.append({"fieldId": "rhythm.pulses", "mode": "range", "valueJson": '{"min": 5, "max": 9}'})
            if "pitch.octaveUpProbability" in allowed:
                fields.append({"fieldId": "pitch.octaveUpProbability", "mode": "fixed", "valueJson": "0.25"})
            return _resp({"fields": fields, "rationale": "test plan"})
        ids = props["rankedCandidateIds"]["items"]["enum"]
        return _resp({"rankedCandidateIds": list(reversed(ids)), "issues": [], "patches": [],
                      "rationale": "prefer the last"})


@pytest.mark.parametrize("kind", ["rhythm", "melody", "composition"])
def test_ai_mode_with_fake_client_produces_ai_labelled_result(kind):
    fake = ScriptedClient()
    client = make("anthropic", client_factory=lambda: fake)
    b = wire_request(kind)
    r = client.post("/v1/jobs", json=b, headers=AUTH)
    res = wait_terminal(client, r.json()["jobId"], b["instanceId"])
    assert res["status"] in ("ready", "failed"), res
    if res["status"] == "failed":
        assert res["error"]["code"] == "no_match"
    assert res["isAi"] is True and res["provider"] == "anthropic:claude-opus-5-5"
    assert len(fake.calls) >= 1
    sent = json.dumps(fake.calls)
    assert "activeSnapshot" not in sent and '"bank"' not in sent      # data minimisation


def test_ai_invalid_output_keeps_active_bank_t10():
    fake = ScriptedClient(broken=True)
    client = make("anthropic", client_factory=lambda: fake)
    b = wire_request("composition")
    r = client.post("/v1/jobs", json=b, headers=AUTH)
    res = wait_terminal(client, r.json()["jobId"], b["instanceId"])
    assert res["status"] == "failed" and res["error"]["code"] == "provider_error"
    assert "result" not in res
    assert len(fake.calls) == 2           # one bounded retry, no second retry layer in search


def test_provider_field_rules_never_stricter_than_core_allows():
    """Every value the provider accepts must also pass the core's check_value."""
    ctx = pfields.FieldContext(phrase_bars=4, scale_len=7, pad_voice_limit=3)
    core_ctx = search._Ctx(k=7, phrase_bars=4)
    samples = {
        "rhythm.steps": 16, "rhythm.pulses": 7, "rhythm.rotation": 3, "rhythm.divisionTicks": 240,
        "rhythm.lane.bass.template": "M&Q8", "rhythm.lane.counter.windowTicks": 480,
        "rhythm.lane.pad.chance": 0.5, "rhythm.lane.pad.chanceQ16": 0.2,
        "rhythm.lane.melody.durationTicks": 240, "rhythm.lane.melody.velocity": 100,
        "rhythm.lane.counter.suggestedBarMask": [False, True, False, True],
        "pitch.degreeWeights": [0.8, 0.2, 0.6, 0.3, 0.7, 0.3, 0.4], "pitch.octaveUpProbability": 0.3,
        "pitch.transitionBias": 0.4, "pitch.harmonicAnchor": [0, 3, 4, 0], "pitch.regenerateBars": [1, 3],
        "pitch.lane.counter.transformProbs": {"third": 0.5, "-12": 0.2},
        "pitch.lane.bass.preferRootFifth": 0.7, "pitch.lane.pad.padVoices": 2,
    }
    all_fields = set(pfields.expand_fields(search.MUTABLE_FIELDS[search.RequestKind.COMPOSITION]))
    assert {f.split(".lane.")[0] + ".lane.{lane}." + f.split(".")[-1] if ".lane." in f else f
            for f in samples} <= set(search.MUTABLE_FIELDS[search.RequestKind.COMPOSITION])
    for fid, v in samples.items():
        assert fid in all_fields
        ok = pfields.validate_point(fid, v, ctx)
        search.check_value(fid, ok, core_ctx)


# --- T24: real model call (never run by default) ------------------------------------
@pytest.mark.live_ai
@pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="T24 live AI test needs ANTHROPIC_API_KEY")
def test_t24_live_anthropic_model_call():
    client = make("anthropic")
    b = wire_request("composition")
    r = client.post("/v1/jobs", json=b, headers=AUTH)
    assert r.status_code == 202
    res = wait_terminal(client, r.json()["jobId"], b["instanceId"], timeout=45)
    assert res["isAi"] is True and res["provider"].startswith("anthropic:")
    assert res["status"] == "ready" or res["error"]["code"] == "no_match", res
