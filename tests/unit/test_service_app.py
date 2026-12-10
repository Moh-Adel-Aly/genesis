"""HTTP job API (spec §6.3, §8). Covers T10, T14, T23, T27 (simulated, fake generator)."""
import json
import logging
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from genesis_service.app import create_app
from genesis_service.config import ServiceConfig
from genesis_service.jobs import GenerationOutcome

TOKEN = "t" * 43
HOSTS = ("127.0.0.1", "localhost", "testserver")
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ENVELOPE_KEYS = {"schemaVersion", "requestId", "activeRevision", "controlRevision", "configRevision", "status"}


class Gate:
    def __init__(self, snapshot=None):
        self.release = threading.Event()
        self.started = threading.Event()
        self.snapshot = snapshot if snapshot is not None else {"bank": [60, 62, 63]}

    def __call__(self, request, cancel, deadline):
        self.started.set()
        while not self.release.wait(0.005):
            if cancel.is_set():
                return GenerationOutcome(status="canceled")
        return GenerationOutcome(status="ready", snapshot=self.snapshot, provider="fake", is_ai=False)


def make_client(gen=None, validator=None, **cfg):
    gen = gen or Gate()
    config = ServiceConfig(allowed_hosts=HOSTS, **cfg)
    app = create_app(config, TOKEN, generator=gen, request_validator=validator)
    return TestClient(app), gen, app


def body(instance=None, rid=None, a=1, c=1, g=1, kind="composition", **extra):
    b = {"schemaVersion": 1, "requestId": rid or str(uuid.uuid4()),
         "instanceId": instance or str(uuid.uuid4()), "kind": kind,
         "activeRevision": a, "controlRevision": c, "configRevision": g,
         "settings": {"genre": "Melodic Techno", "customGenre": "", "root": 0,
                      "scale": [0, 2, 3, 5, 7, 8, 10], "phraseBars": 4, "variation": 0.5}}
    b.update(extra)
    return b


def poll(client, job_id, instance, want, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r = client.get(f"/v1/jobs/{job_id}", params={"instanceId": instance}, headers=AUTH)
        if r.json()["status"] == want:
            return r
        time.sleep(0.01)
    raise AssertionError(f"job never reached {want}: {r.json()}")


# --- auth / transport ---------------------------------------------------------
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"},
                                     {"Authorization": f"Basic {TOKEN}"},
                                     {"Authorization": f"Bearer {TOKEN}x"}])
def test_auth_failures(headers):
    client, _, _ = make_client()
    for method, path in (("get", "/v1/health"), ("post", "/v1/jobs"), ("get", "/v1/jobs/x"),
                         ("delete", "/v1/jobs/x")):
        r = getattr(client, method)(path, headers=headers)
        assert r.status_code == 401
        assert ENVELOPE_KEYS <= set(r.json()) and r.json()["error"]["code"] == "unauthorized"


def test_token_required_at_construction():
    with pytest.raises(ValueError):
        create_app(ServiceConfig(), "", generator=Gate())


def test_foreign_host_header_rejected():
    client, _, _ = make_client()
    r = client.get("/v1/health", headers={**AUTH, "Host": "evil.example:8765"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_host"


def test_health():
    client, _, _ = make_client()
    r = client.get("/v1/health", headers=AUTH)
    assert r.status_code == 200
    j = r.json()
    assert ENVELOPE_KEYS <= set(j)
    assert j["service"]["version"] and j["capabilities"]["maxBodyBytes"] == 256 * 1024
    assert j["provider"]["mode"] == "local" and j["provider"]["isAi"] is False
    assert j["capabilities"]["maxConcurrentJobsPerInstance"] == 1


def test_health_anthropic_mode_never_reveals_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-SECRET-should-not-appear")
    client, _, _ = make_client(provider_mode="anthropic")
    r = client.get("/v1/health", headers=AUTH)
    assert "SECRET" not in r.text
    assert r.json()["provider"]["name"] == "anthropic:claude-opus-5-5"
    assert r.json()["provider"]["credentials"] == "env:ANTHROPIC_API_KEY"


def test_oversize_payload_rejected():
    client, _, _ = make_client()
    big = body(padding="x" * (256 * 1024))
    r = client.post("/v1/jobs", content=json.dumps(big), headers={**AUTH, "Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"


def test_oversize_chunked_payload_rejected():
    client, _, _ = make_client()
    def gen():
        for _ in range(300):
            yield b"x" * 1024
    r = client.post("/v1/jobs", content=gen(), headers=AUTH)
    assert r.status_code == 413


def test_invalid_json_and_unsupported_version():
    client, _, _ = make_client()
    r = client.post("/v1/jobs", content=b"{not json", headers=AUTH)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
    r = client.post("/v1/jobs", json=[1, 2], headers=AUTH)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
    b = body(schemaVersion=2)
    r = client.post("/v1/jobs", json=b, headers=AUTH)
    assert r.status_code == 400 and r.json()["error"]["code"] == "unsupported_version"
    assert r.json()["requestId"] == b["requestId"] and r.json()["activeRevision"] == 1
    r = client.post("/v1/jobs", json=body(schemaVersion=True), headers=AUTH)
    assert r.json()["error"]["code"] == "unsupported_version"


@pytest.mark.parametrize("patch", [{"requestId": "nope"}, {"instanceId": 5}, {"kind": "drums"},
                                   {"activeRevision": -1}, {"controlRevision": 1.5},
                                   {"configRevision": True}, {"settings": None}])
def test_structural_validation(patch):
    client, _, _ = make_client()
    r = client.post("/v1/jobs", json=body(**patch), headers=AUTH)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_request"


def test_core_validator_hook_used():
    client, _, _ = make_client(validator=lambda req: ["scale must contain 0"])
    r = client.post("/v1/jobs", json=body(), headers=AUTH)
    assert r.status_code == 422 and "scale must contain 0" in r.json()["error"]["details"]


# --- job lifecycle ---------------------------------------------------------------
def test_submit_poll_ready_envelope():
    client, gate, _ = make_client()
    b = body(a=12, c=4, g=2)
    r = client.post("/v1/jobs", json=b, headers=AUTH)
    assert r.status_code == 202
    j = r.json()
    assert ENVELOPE_KEYS <= set(j) and j["jobId"] and j["requestId"] == b["requestId"]
    assert (j["activeRevision"], j["controlRevision"], j["configRevision"]) == (12, 4, 2)
    assert j["status"] in ("queued", "running") and "result" not in j
    gate.release.set()
    r = poll(client, j["jobId"], b["instanceId"], "ready")
    res = r.json()
    assert res["result"] == {"bank": [60, 62, 63]}
    assert res["isAi"] is False and res["provider"] == "fake" and ENVELOPE_KEYS <= set(res)
    assert res["jobId"] == j["jobId"] and res["instanceId"] == b["instanceId"] and res["kind"] == "composition"


def test_idempotent_post():
    client, gate, _ = make_client()
    b = body()
    r1 = client.post("/v1/jobs", json=b, headers=AUTH)
    r2 = client.post("/v1/jobs", json=b, headers=AUTH)
    assert r1.status_code == r2.status_code == 202
    assert r1.json()["jobId"] == r2.json()["jobId"]
    assert r1.headers["X-Genesis-Idempotent-Replay"] == "false"
    assert r2.headers["X-Genesis-Idempotent-Replay"] == "true"
    r3 = client.post("/v1/jobs", json=dict(b, kind="rhythm"), headers=AUTH)
    assert r3.status_code == 409 and r3.json()["error"]["code"] == "idempotency_conflict"
    gate.release.set()


def test_supersede_same_instance():
    client, gate, _ = make_client()
    inst = str(uuid.uuid4())
    j1 = client.post("/v1/jobs", json=body(inst), headers=AUTH).json()
    assert gate.started.wait(2)
    j2 = client.post("/v1/jobs", json=body(inst, kind="rhythm"), headers=AUTH).json()
    r = client.get(f"/v1/jobs/{j1['jobId']}", params={"instanceId": inst}, headers=AUTH).json()
    assert r["status"] == "canceled" and r["error"]["message"] == "superseded"
    gate.release.set()
    poll(client, j2["jobId"], inst, "ready")
    r = client.get(f"/v1/jobs/{j1['jobId']}", params={"instanceId": inst}, headers=AUTH).json()
    assert r["status"] == "canceled" and "result" not in r


def test_job_responses_match_contract_schema():
    validate = pytest.importorskip("genesis_core.validate")
    client, gate, _ = make_client()
    b = body()
    r = client.post("/v1/jobs", json=b, headers=AUTH)
    assert validate.schema_violations("job_status", r.json()) == []
    r = client.delete(f"/v1/jobs/{r.json()['jobId']}", params={"instanceId": b["instanceId"]}, headers=AUTH)
    assert validate.schema_violations("job_status", r.json()) == []
    gate.release.set()


def test_cancel_idempotent():
    client, gate, _ = make_client()
    b = body()
    j = client.post("/v1/jobs", json=b, headers=AUTH).json()
    for _ in range(3):
        r = client.delete(f"/v1/jobs/{j['jobId']}", params={"instanceId": b["instanceId"]}, headers=AUTH)
        assert r.status_code == 200 and r.json()["status"] == "canceled"
    gate.release.set()
    time.sleep(0.05)
    r = client.get(f"/v1/jobs/{j['jobId']}", params={"instanceId": b["instanceId"]}, headers=AUTH).json()
    assert r["status"] == "canceled" and "result" not in r


def test_two_instances_isolated():
    client, gate, _ = make_client()
    a, b_ = str(uuid.uuid4()), str(uuid.uuid4())
    ja = client.post("/v1/jobs", json=body(a), headers=AUTH).json()
    jb = client.post("/v1/jobs", json=body(b_), headers=AUTH).json()
    # B's job did not supersede A's
    assert client.get(f"/v1/jobs/{ja['jobId']}", params={"instanceId": a}, headers=AUTH).json()["status"] != "canceled"
    # cross-instance read / cancel is impossible
    r = client.get(f"/v1/jobs/{ja['jobId']}", params={"instanceId": b_}, headers=AUTH)
    assert r.status_code == 404 and r.json()["error"]["code"] == "unknown_job"
    r = client.delete(f"/v1/jobs/{ja['jobId']}", params={"instanceId": b_}, headers=AUTH)
    assert r.status_code == 404
    gate.release.set()
    poll(client, ja["jobId"], a, "ready")
    poll(client, jb["jobId"], b_, "ready")


def test_unknown_instance_and_missing_instance_param():
    client, gate, _ = make_client()
    b = body()
    j = client.post("/v1/jobs", json=b, headers=AUTH).json()
    r = client.get(f"/v1/jobs/{j['jobId']}", params={"instanceId": str(uuid.uuid4())}, headers=AUTH)
    assert r.status_code == 404 and r.json()["error"]["code"] == "unknown_instance"
    r = client.get(f"/v1/jobs/{j['jobId']}", headers=AUTH)
    assert r.status_code == 400
    r = client.get("/v1/jobs/does-not-exist", params={"instanceId": b["instanceId"]}, headers=AUTH)
    assert r.status_code == 404 and r.json()["error"]["code"] == "unknown_job"
    gate.release.set()


def test_stale_revision_rejected():
    client, gate, _ = make_client()
    inst = str(uuid.uuid4())
    assert client.post("/v1/jobs", json=body(inst, a=12, c=4, g=2), headers=AUTH).status_code == 202
    r = client.post("/v1/jobs", json=body(inst, a=12, c=3, g=2), headers=AUTH)
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale_revision"
    assert r.json()["error"]["stale"] == ["controlRevision"]
    assert client.post("/v1/jobs", json=body(inst, a=13, c=4, g=2), headers=AUTH).status_code == 202
    gate.release.set()


def test_unknown_route_uses_envelope():
    client, _, _ = make_client()
    r = client.get("/v1/nope", headers=AUTH)
    assert r.status_code == 404 and ENVELOPE_KEYS <= set(r.json())


def test_kill_restart_leaves_nothing_half_delivered():
    client, gate, app = make_client()
    b = body()
    j = client.post("/v1/jobs", json=b, headers=AUTH).json()
    assert gate.started.wait(2)
    app.state.coordinator.shutdown(wait=False)      # simulated kill
    gate.release.set()
    time.sleep(0.05)
    r = client.get(f"/v1/jobs/{j['jobId']}", params={"instanceId": b["instanceId"]}, headers=AUTH).json()
    assert r["status"] == "canceled" and "result" not in r
    # restarted service: fresh state, old job unknown, old instance unknown
    client2, gate2, _ = make_client()
    r = client2.get(f"/v1/jobs/{j['jobId']}", params={"instanceId": b["instanceId"]}, headers=AUTH)
    assert r.status_code == 404
    # the adapter resubmits with the same requestId and gets a complete result
    j2 = client2.post("/v1/jobs", json=b, headers=AUTH).json()
    gate2.release.set()
    assert poll(client2, j2["jobId"], b["instanceId"], "ready").json()["result"] == gate2.snapshot


def test_logs_contain_no_musical_content_or_token(caplog):
    client, gate, _ = make_client(gen=None)
    gate.snapshot = {"bank": [61, 62, 63]}
    caplog.set_level(logging.DEBUG, logger="genesis_service")
    b = body()
    b["settings"]["customGenre"] = "UNIQUE-CUSTOM-GENRE-TEXT"
    j = client.post("/v1/jobs", json=b, headers=AUTH).json()
    gate.release.set()
    poll(client, j["jobId"], b["instanceId"], "ready")
    client.get("/v1/health", headers={"Authorization": "Bearer nope"})
    text = "\n".join(repr(getattr(r, "genesis", r.getMessage())) for r in caplog.records)
    assert "job_accepted" in text and "job_finished" in text
    for forbidden in ("UNIQUE-CUSTOM-GENRE-TEXT", "bank", "snapshot", TOKEN, "nope", "Melodic"):
        assert forbidden not in text
