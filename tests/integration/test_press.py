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


def _watcher(bridge, tmp_path, submitted):
    config = ServiceConfig(delivery_mode="bridge", bridge_port=bridge.port)
    tx = BridgeTransport("127.0.0.1", bridge.port, TOKEN, connect_wait=0.0, reply_timeout=2.0)
    hd = HostDelivery(config, JobCoordinator(Gate()), tx, poll_s=0.005)

    def submit(req):
        submitted.append(req)
        return True, {}
    return hd, PressWatcher(hd, submit, store=InstanceStore(tmp_path))


def test_rebound_slot_and_moved_track_only_rebaseline(bridge, tmp_path):
    got = []
    hd, w = _watcher(bridge, tmp_path, got)
    iid = DEFAULT_SLOT_INSTANCES[1]
    w.poll_once()
    w._store.committed(iid, starter_active())
    before = w._store.get(iid)
    bridge.ready.discard(1)
    w.poll_once()                                   # slot unbound
    bridge.ready.add(1)
    bridge.revert_edges[1] += 5                     # another track's counters
    bridge.presses[1][0] += 3
    w.poll_once()
    assert got == [] and w._store.get(iid) == before
    bridge.track_index[1] = 7                        # track moved in the bank
    bridge.presses[1][1] += 2
    w.poll_once()
    assert got == []
    bridge.presses[1][1] += 1                        # a real press afterwards still counts
    w.poll_once()
    assert [r["kind"] for r in got] == ["melody"]
    hd.shutdown()


def test_counter_reset_after_extension_restart(bridge, tmp_path):
    got = []
    hd, w = _watcher(bridge, tmp_path, got)
    bridge.presses[1] = [5, 0, 0]
    w.poll_once()
    bridge.presses[1] = [0, 0, 0]                    # extension restarted
    w.poll_once()
    assert got == []
    bridge.presses[1] = [1, 0, 0]
    w.poll_once()
    assert [r["kind"] for r in got] == ["rhythm"]
    hd.shutdown()


def test_damaged_store_falls_back_and_other_slots_continue(bridge, tmp_path):
    got = []
    hd, w = _watcher(bridge, tmp_path, got)
    bridge.ready.add(2)
    w.poll_once()
    w._store.get(DEFAULT_SLOT_INSTANCES[1])["active"] = {"schemaVersion": 999}
    bridge.presses[1][0] += 1
    bridge.presses[2][0] += 1
    w.poll_once()
    assert sorted(r["instanceId"] for r in got) == sorted([DEFAULT_SLOT_INSTANCES[1], DEFAULT_SLOT_INSTANCES[2]])
    hd.shutdown()


def test_stop_ends_the_thread_promptly(bridge, tmp_path):
    hd, w = _watcher(bridge, tmp_path, [])
    bridge.close()                                   # bridge gone: loop backs off for seconds
    w.start()
    time.sleep(0.4)
    t0 = time.monotonic()
    w.stop(timeout=2.0)
    assert not w._thread.is_alive() and time.monotonic() - t0 < 2.5   # bounded by the reply timeout
    hd.shutdown()
