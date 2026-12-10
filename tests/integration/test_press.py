"""Device presses -> jobs (press.py) through a fake GENESIS Bridge (simulated, NOT Bitwig)."""
import time
import uuid

import pytest

from fake_bridge import FakeBridge
from genesis_service import generation
from genesis_service.config import ServiceConfig
from genesis_service.delivery import COMMITTED, FINAL, BridgeTransport, HostDelivery, DEFAULT_SLOT_INSTANCES
from genesis_service.jobs import JobCoordinator
from genesis_service.press import (
    InstanceStore, PressWatcher, build_request, decode_values, starter_active,
)

from test_host_delivery import Gate, TOKEN

VALIDATE = generation.core_request_validator()


def test_decode_defaults_match_device_defaults():
    d = decode_values({}, [0, 2, 3, 5, 7, 8, 10])
    assert d["genre"] == "Melodic Techno" and d["root"] == 0 and d["phraseBars"] == 4
    assert d["scale"] == [0, 2, 3, 5, 7, 8, 10]
    assert d["controls"] == {"density": 0.4375, "steps": 16, "rotation": 0, "division": "1/16",
                             "bassActivity": 0.65, "padActivity": 0.35, "counterActivity": 0.25}


def test_decode_normalized_values():
    d = decode_values({"setup.genre": 7 / 13, "setup.key": 2 / 11, "setup.scale": 1 / 11,
                       "setup.phrase_bars": 1.0, "rhythm.steps": (12 - 4) / 28, "rhythm.rotation": 1.0,
                       "rhythm.division": 4 / 6, "setup.scale_unused": 3}, [0, 2, 3, 5, 7, 8, 10])
    assert d["genre"] == "Trance" and d["root"] == 2 and d["scale"] == [0, 2, 4, 5, 7, 9, 11]
    assert d["phraseBars"] == 16 and d["controls"]["steps"] == 12 and d["controls"]["rotation"] == 11
    assert d["controls"]["division"] == "1/8"
    assert decode_values({"setup.scale": 1.0}, [0, 3, 5, 7, 10])["scale"] == [0, 3, 5, 7, 10]  # Active scale


@pytest.mark.parametrize("kind", ["rhythm", "melody", "composition"])
@pytest.mark.parametrize("playing,beat", [(True, 13.5), (False, 0.0)])
def test_built_request_passes_core_validation(kind, playing, beat):
    req = build_request(kind, str(uuid.uuid4()), {}, starter_active(), revision=3, beat=beat, playing=playing)
    assert VALIDATE(req) == []
    assert req["armTick"] % 3840 == 0 and req["earliestRevealTick"] == req["armTick"] + 4 * 3840
    if playing:
        assert req["armTick"] == 4 * 3840          # pressed in bar 4 (0-based 3) -> arm at next bar


def test_structural_change_needs_new_composition():
    active = starter_active()
    v = {"setup.key": 5 / 11}
    assert build_request("melody", str(uuid.uuid4()), v, active, revision=1, beat=0, playing=False) is None
    req = build_request("composition", str(uuid.uuid4()), v, active, revision=1, beat=0, playing=False)
    assert req["settings"]["root"] == 5 and VALIDATE(req) == []


def test_store_commit_and_revert(tmp_path):
    st = InstanceStore(tmp_path)
    a, b = {"x": 1}, {"x": 2}
    st.committed("i", a)
    st.committed("i", b)
    assert st.get("i")["active"] == b and st.get("i")["previous"] == a
    st.reverted("i")
    assert st.get("i")["active"] == a
    assert InstanceStore(tmp_path).get("i")["active"] == a          # persisted
    assert st.next_revision("i") == 1 and st.next_revision("i") == 2


@pytest.fixture
def bridge():
    b = FakeBridge(TOKEN)
    yield b
    b.close()


def test_press_on_device_becomes_committed_delivery(bridge, tmp_path):
    co = JobCoordinator(Gate())
    config = ServiceConfig(delivery_mode="bridge", bridge_port=bridge.port, delivery_timing="immediate",
                           delivery_max_wait_s=5.0)
    tx = BridgeTransport("127.0.0.1", bridge.port, TOKEN, connect_wait=0.0, reply_timeout=2.0)
    hd = HostDelivery(config, co, tx, poll_s=0.005, verify_timeout_s=0.5)
    assert hd.slot_instances() == DEFAULT_SLOT_INSTANCES        # no mapping needed for presses
    store = InstanceStore(tmp_path)
    jobs = []

    def submit(req):
        assert VALIDATE(req) == []
        job, _ = co.submit(req)
        jobs.append((job.job_id, req["instanceId"]))
        return True, job.view()

    w = PressWatcher(hd, submit, store=store)
    assert w.poll_once() == []                                  # baseline: old presses never replay
    bridge.presses[2][2] += 1                                   # New Composition on slot 2
    bridge.presses[2][0] += 1                                   # ...and AI Rhythm in the same poll
    assert len(w.poll_once()) == 1                              # composition supersedes rhythm
    (jid, iid), = jobs
    assert iid == DEFAULT_SLOT_INSTANCES[2]
    end = time.monotonic() + 5
    while hd.get(jid, iid) is None:
        assert time.monotonic() < end
        time.sleep(0.005)
    assert hd.wait(jid, FINAL, 5.0) == COMMITTED
    assert store.get(iid)["active"] is not None and bridge.symbols[2] and not bridge.symbols[1]
    assert w.poll_once() == []                                  # no new press, nothing submitted
    bridge.revert_edges[2] += 1
    w.poll_once()
    assert store.get(iid)["active"] == starter_active()        # Revert: back to the device's starter bank
    hd.shutdown()
    co.shutdown()


def test_encode_settings_round_trips_through_decode():
    from genesis_service.press import encode_settings
    w = dict(encode_settings({"genre": "Deep House", "root": 9, "scale": "Dorian", "phraseBars": 8}))
    d = decode_values(w, [0])
    assert (d["genre"], d["root"], d["scale"], d["phraseBars"]) == ("Deep House", 9, [0, 2, 3, 5, 7, 9, 10], 8)
    with pytest.raises(ValueError):
        encode_settings({"scale": "Blues"})


def test_slot_settings_endpoint_writes_device_params(bridge):
    from fastapi.testclient import TestClient
    from genesis_service.app import create_app
    config = ServiceConfig(delivery_mode="bridge", bridge_port=bridge.port, press_watch=False)
    app = create_app(config, TOKEN)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        h = {"Authorization": "Bearer " + TOKEN}
        r = c.post("/v1/slots/1/settings", json={"genre": "Trance", "root": 2}, headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["written"] == ["setup.genre", "setup.key"]
        assert c.post("/v1/slots/1/settings", json={"scale": "Blues"}, headers=h).status_code == 422
    (slot, deferred, writes), = bridge.params
    assert slot == 1 and deferred is False and [x[0] for x in writes] == ["setup.genre", "setup.key"]
