"""Model selection, per-model request policy, cost/metrics, ratings (T24 offline, T25 support).

Fake Anthropic client only; never calls the real API. Data dir redirected to tmp_path.
"""
import json
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from genesis_service import metrics, settings
from genesis_service.app import create_app
from genesis_service.config import ServiceConfig
from genesis_service.jobs import GenerationOutcome, JobCoordinator
from genesis_service.models import ALLOWED_MODELS, MODELS, UnknownModel, check_model, cost_usd
from genesis_service.providers.anthropic_provider import FALLBACK_BETA, AnthropicPlanner
from genesis_service.providers.fields import allowed_field_ids

from test_llm_provider import GOOD_PLAN, FakeClient, request, text_response

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
FORBIDDEN = ("thinking", "budget_tokens", "temperature", "top_p", "top_k", "tool_choice", "tools")


@pytest.fixture(autouse=True)
def data_dir(tmp_path):
    settings.set_data_dir(tmp_path)
    metrics.enable(True)
    yield tmp_path
    metrics.enable(False)
    metrics.clear_context()
    settings.set_data_dir(None)


def resp(payload, model, usage=None, stop="end_turn"):
    r = text_response(payload, stop=stop, model=model)
    r.usage = SimpleNamespace(**(usage or {"input_tokens": 1000, "output_tokens": 200,
                                           "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}))
    return r


def test_only_three_models_allowed():
    assert ALLOWED_MODELS == ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
    for bad in ("claude-opus-5-5-20261101", "claude-opus-4-7", "gpt-5", "", None):
        with pytest.raises(UnknownModel):
            check_model(bad)
    with pytest.raises(ValueError):
        ServiceConfig(anthropic_model="claude-opus-5-5-20261101")


@pytest.mark.parametrize("model", ALLOWED_MODELS)
def test_request_kwargs_policy_per_model(model):
    fc = FakeClient(resp(GOOD_PLAN, model))
    AnthropicPlanner(fc, model=model).plan(request(), allowed_field_ids("rhythm"), {})
    kw = fc.calls[0]
    assert kw["model"] == model
    assert not any(k in kw for k in FORBIDDEN)
    assert kw["output_config"]["effort"] in ("low", "medium", "high")      # explicit effort
    assert kw["output_config"]["format"]["type"] == "json_schema"           # structured outputs
    if MODELS[model].server_fallback:
        assert kw["betas"] == [FALLBACK_BETA] and kw["fallbacks"] == "default"
    else:
        assert "fallbacks" not in kw and "betas" not in kw                 # Haiku: no server fallback


def test_haiku_refusal_fails_the_job():
    from genesis_core.providers import ProviderError
    fc = FakeClient(resp("{}", "claude-haiku-5-5", stop="refusal"))
    with pytest.raises(ProviderError):
        AnthropicPlanner(fc, model="claude-haiku-5-5").plan(request(), allowed_field_ids("rhythm"), {})
    row = metrics.recent(1)[0]
    assert row["outcome"] == "refusal" and row["validation"] == "fail"


def test_cost_math():
    assert cost_usd("claude-opus-5-5", 1_000_000, 1_000_000)["usd"] == pytest.approx(24.0)
    assert cost_usd("claude-sonnet-5-5", 500_000, 100_000, cache_read=1_000_000)["usd"] == pytest.approx(
        1.0 + 1.0 + 0.10)
    small = cost_usd("claude-haiku-5-5", 100_000, 10_000)
    assert small["usd"] == pytest.approx(0.01 + 0.005) and small["estimated"] == []
    big = cost_usd("claude-haiku-5-5", 100_001, 10_000)
    assert big["usd"] == pytest.approx(100_001 * 0.5 / 1e6 + 0.025) and "long_prompt_price" in big["estimated"]
    unknown_cache = cost_usd("claude-haiku-5-5", 0, 0, cache_read=1000)
    assert "cache_read_price_unknown" in unknown_cache["estimated"]


def test_call_rows_never_contain_prompt_or_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-SECRET-should-never-appear")
    metrics.set_context("job-1", "req-1", "rhythm")
    fc = FakeClient(resp(GOOD_PLAN, "claude-sonnet-5-5"))
    AnthropicPlanner(fc, model="claude-sonnet-5-5").plan(request(), allowed_field_ids("rhythm"), {})
    raw = (settings.data_dir() / "metrics" / "calls.jsonl").read_text(encoding="utf-8")
    assert "SECRET" not in raw and "Melodic" not in raw and "secret.bwproject" not in raw
    row = json.loads(raw.splitlines()[-1])
    assert row["jobId"] == "job-1" and row["action"] == "rhythm" and row["role"] == "planner"
    assert row["model"] == row["servedModel"] == "claude-sonnet-5-5"
    assert row["inputTokens"] == 1000 and row["outputTokens"] == 200
    assert row["costUsd"] == pytest.approx(1000 * 2 / 1e6 + 200 * 10 / 1e6)
    assert len(row["promptSha256"]) == 64 and row["promptChars"] > 0
    assert row["outcome"] == "ok" and row["validation"] == "pass"


def test_summary_aggregation_and_ratings():
    for i, (model, ok, lat) in enumerate([("claude-opus-5-5", True, 100), ("claude-opus-5-5", False, 300),
                                          ("claude-haiku-5-5", True, 50)]):
        metrics.set_context(f"j{i}", f"r{i}", "composition", model)
        metrics.record_call(role="planner", model=model, resp=resp({}, model), latency_ms=lat,
                            outcome="ok" if ok else "timeout", error_class="" if ok else "APITimeoutError",
                            validation="pass" if ok else None)
        metrics.record_job(job_id=f"j{i}", action="composition", model=model, status="ready" if ok else "error",
                           fitness=0.7 if ok else None, approved=ok)
    metrics.record_commit(job_id="j0", model="claude-opus-5-5", snap_hash="sha256:aa")
    metrics.rate("sha256:aa", 1, "nice groove")
    with pytest.raises(ValueError):
        metrics.rate("sha256:unknown", 1)
    with pytest.raises(ValueError):
        metrics.rate("sha256:aa", 2)
    with pytest.raises(ValueError):
        metrics.rate("sha256:aa", -1, "x" * 201)
    s = metrics.summary()["models"]
    o, h = s["claude-opus-5-5"], s["claude-haiku-5-5"]
    assert o["calls"] == 2 and o["successRate"] == 0.5
    assert o["failures"] == {"timeout:APITimeoutError": 1}
    assert o["latencyMsP50"] == 100 and o["latencyMsP95"] == 300
    assert o["approvalRate"] == 0.5 and o["avgFitnessScore"] == 0.7 and o["committed"] == 1
    assert o["avgRating"] == 1 and o["ratings"] == 1
    assert h["calls"] == 1 and h["totalCostUsd"] == pytest.approx(1000 * 0.1 / 1e6 + 200 * 0.5 / 1e6)
    assert metrics.summary(since="2999-01-01T00:00:00Z")["models"] == {}
    rows = metrics.recent(10)
    assert rows[0]["jobId"] == "j2" and rows[-1]["committed"] is True and rows[-1]["fitnessScore"] == 0.7


def test_rotation(monkeypatch):
    monkeypatch.setattr(metrics, "ROTATE_BYTES", 400)
    for i in range(30):
        metrics.record_job(job_id=f"j{i}", action="rhythm", model="claude-opus-5-5", status="ready",
                           fitness=0.5, approved=True)
    d = settings.data_dir() / "metrics"
    assert (d / "calls.1.jsonl").exists() and (d / "calls.jsonl").stat().st_size < 800
    assert not (d / f"calls.{metrics.KEEP_ROTATED + 1}.jsonl").exists()
    assert metrics.summary()["models"]["claude-opus-5-5"]["jobs"] >= 6   # rotated files still read


def test_disabled_metrics_write_nothing(tmp_path):
    metrics.enable(False)
    metrics.record_job(job_id="x", action="rhythm", model="m", status="ready", fitness=None, approved=False)
    assert not (settings.data_dir() / "metrics" / "calls.jsonl").exists()


def test_settings_persist_and_reject_unknown():
    assert settings.get_model() == "claude-opus-5-5"
    settings.set_model("claude-sonnet-5-5")
    assert json.loads(settings.settings_path().read_text())["model"] == "claude-sonnet-5-5"
    assert settings.get_model() == "claude-sonnet-5-5"
    with pytest.raises(UnknownModel):
        settings.set_model("claude-sonnet-5-5-latest")
    assert "key" not in settings.settings_path().read_text().lower()


def test_model_switch_never_affects_in_flight_job():
    """The model is read once when a job starts; a switch applies to the next job."""
    from genesis_service import generation
    sel = settings.ModelSelector("claude-opus-5-5", persist=False)
    seen, gate = [], threading.Event()
    cfg = ServiceConfig(provider_mode="anthropic")

    def fake_make_providers(config, deadline, cancel, client, model=None):
        seen.append(("start", model))
        gate.wait(5)
        seen.append(("end", model))
        raise RuntimeError("stop here")

    orig = generation.make_providers
    generation.make_providers = fake_make_providers
    try:
        gen = generation.make_core_generator(cfg, client_factory=lambda: object(), model_selector=sel)
        fixture = Path(__file__).resolve().parents[2] / "contracts" / "fixtures" / "snapshot.valid.starter.json"
        req = {"activeSnapshot": json.loads(fixture.read_text(encoding="utf-8")),
               "kind": "rhythm"}
        t = threading.Thread(target=lambda: pytest.raises(RuntimeError, gen, req, None, time.monotonic() + 5))
        t.start()
        while not seen:
            time.sleep(0.005)
        sel.set("claude-haiku-5-5")                # switch while the job is in flight
        gate.set()
        t.join(5)
        gate.set()
        with pytest.raises(RuntimeError):
            gen(req, None, time.monotonic() + 5)
    finally:
        generation.make_providers = orig
    assert seen == [("start", "claude-opus-5-5"), ("end", "claude-opus-5-5"),
                    ("start", "claude-haiku-5-5"), ("end", "claude-haiku-5-5")]


def make_client():
    co = JobCoordinator(lambda r, c, d: GenerationOutcome(status="ready", snapshot={"x": 1}))
    cfg = ServiceConfig(allowed_hosts=("testserver",))
    app = create_app(cfg, TOKEN, coordinator=co, request_validator=None,
                     model_selector=settings.ModelSelector("claude-opus-5-5", persist=True))
    return TestClient(app)


def test_model_and_metrics_api():
    c = make_client()
    assert c.get("/v1/model").status_code == 401                      # authenticated like the rest
    r = c.get("/v1/model", headers=AUTH).json()
    assert r["model"] == "claude-opus-5-5" and r["allowed"] == list(ALLOWED_MODELS)
    r = c.put("/v1/model", headers=AUTH, json={"model": "claude-haiku-5-5"})
    assert r.status_code == 200 and r.json()["model"] == "claude-haiku-5-5"
    assert settings.get_model() == "claude-haiku-5-5"
    r = c.put("/v1/model", headers=AUTH, json={"model": "claude-3-opus"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_model"
    metrics.record_commit(job_id="j", model="claude-haiku-5-5", snap_hash="sha256:bb")
    r = c.post("/v1/metrics/ratings", headers=AUTH, json={"snapshotHash": "sha256:bb", "value": -1, "note": "flat"})
    assert r.status_code == 200
    r = c.post("/v1/metrics/ratings", headers=AUTH, json={"snapshotHash": "sha256:bb", "value": 5})
    assert r.status_code == 422
    s = c.get("/v1/metrics/summary", headers=AUTH).json()
    assert s["models"]["claude-haiku-5-5"]["avgRating"] == -1
    assert c.get("/v1/metrics/summary?since=notatime", headers=AUTH).status_code == 400
    assert c.get("/v1/metrics/calls?limit=5", headers=AUTH).json()["calls"] == []
    assert c.get("/v1/metrics/calls?limit=-1", headers=AUTH).status_code == 400
