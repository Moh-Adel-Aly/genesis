"""Host delivery through a fake GENESIS Bridge (simulated, NOT Bitwig).

Covers T06/T07/T08 (one synchronized commit, reveal window, late -> next phrase),
T09/T10/T27 (stale, canceled, disconnect, auth failure never corrupt the device
state), T23 (instance -> slot isolation), T29 (device Revert revokes a pending
delivery; retract before the swap) and the payload limit. The fake bridge uses
the reference decoder of the device protocol (bank_protocol.Decoder).
"""
import copy
import json
import threading
import math
import time
import uuid
from pathlib import Path

import pytest

from fake_bridge import FakeBridge
from genesis_service.config import ServiceConfig
from genesis_service.delivery import (
    ABORTED, COMMITTED, FAILED, FINAL, RETRACTED, SENT, BridgeConnection, BridgeRefused, BridgeTransport,
    HostDelivery, MidiTransport, StatusMonitor, bank_protocol as bp,
)
from genesis_service.jobs import GenerationOutcome, JobCoordinator

REPO = Path(__file__).resolve().parents[2]
SNAP = json.loads((REPO / "contracts" / "fixtures" / "snapshot.valid.starter.json").read_text(encoding="utf-8"))
TOKEN = "k" * 43
IID_A, IID_B = str(uuid.uuid4()), str(uuid.uuid4())


class Gate:
    """Generator that returns the starter snapshot when released."""

    def __init__(self, snapshot=None, auto=True):
        self.snapshot = snapshot or SNAP
        self.release = threading.Event()
        if auto:
            self.release.set()

    def __call__(self, request, cancel, deadline):
        while not self.release.wait(0.005):
            if cancel.is_set():
                return GenerationOutcome(status="canceled")
        return GenerationOutcome(status="ready", snapshot=self.snapshot, provider="fake", is_ai=False)


def request(instance, kind="composition", reveal=None, revs=(1, 1, 1)):
    r = {"schemaVersion": 1, "requestId": str(uuid.uuid4()), "instanceId": instance, "kind": kind,
         "activeRevision": revs[0], "controlRevision": revs[1], "configRevision": revs[2], "settings": {}}
    if reveal is not None:
        r["earliestRevealTick"] = reveal
    return r


@pytest.fixture
def bridge():
    b = FakeBridge(TOKEN)
    yield b
    b.close()


def make(bridge, gen=None, token=TOKEN, timing="immediate", monitor=None, slots=((IID_A, 1), (IID_B, 2)), **cfg):
    co = JobCoordinator(gen or Gate())
    config = ServiceConfig(delivery_mode="bridge", bridge_port=bridge.port, instance_slots=slots,
                           delivery_timing=timing, delivery_max_wait_s=cfg.pop("wait", 5.0), **cfg)
    tx = BridgeTransport("127.0.0.1", bridge.port, token, connect_wait=0.0, reply_timeout=2.0)
    hd = HostDelivery(config, co, tx, monitor=monitor, poll_s=0.005, verify_timeout_s=0.5)
    return co, hd


def submit(co, hd, req, states=FINAL, timeout=5.0):
    job, _ = co.submit(req)
    end = time.monotonic() + timeout
    while hd.get(job.job_id, req["instanceId"]) is None:
        assert time.monotonic() < end, "delivery never started"
        time.sleep(0.005)
    return job, hd.wait(job.job_id, states, timeout)


def test_full_snapshot_delivered_to_own_slot_only(bridge):
    """T06/T23: one frame + rhythm params, slot 1 only; the device model accepts it."""
    co, hd = make(bridge)
    job, state = submit(co, hd, request(IID_A))
    assert state == COMMITTED, hd.get(job.job_id, IID_A)
    view = hd.get(job.job_id, IID_A)
    assert view["slot"] == 1 and view["transport"] == "bridge" and view["verified"] is False
    gen = bridge.results(1)[0][1]
    assert bridge.results(1) == [(bp.ST_ACCEPT, gen)]
    assert bridge.symbols[1] == bp.encode(SNAP["pitch"]["bank"], gen)
    assert bridge.symbols[2] == [] and bridge.symbols[3] == []
    (slot, deferred, writes), = bridge.params
    assert slot == 1 and deferred is True                     # applied at the bar line, with the swap
    assert [w[0] for w in writes] == ["rhythm.density", "rhythm.steps", "rhythm.rotation", "rhythm.division",
                                      "lane.bass.activity", "lane.pad.activity", "lane.counter.activity"]
    hd.shutdown()
    co.shutdown()


def test_melody_job_writes_no_parameters(bridge):
    co, hd = make(bridge)
    job, state = submit(co, hd, request(IID_A, kind="melody"))
    assert state == COMMITTED and bridge.params == []          # New Melody keeps knob overrides
    hd.shutdown(); co.shutdown()


def test_unmapped_instance_is_never_delivered(bridge):
    """T23: no slot mapping -> nothing is sent anywhere (never to another instance)."""
    co, hd = make(bridge)
    other = str(uuid.uuid4())
    job, state = submit(co, hd, request(other))
    assert state == FAILED and hd.get(job.job_id, other)["reason"] == "unknown_instance"
    assert bridge.connections == 0 and all(not s for s in bridge.symbols.values())
    assert hd.get(job.job_id, IID_A) is None                    # not visible to another instance
    hd.shutdown(); co.shutdown()


def test_wrong_token_sends_nothing_and_does_not_loop(bridge):
    """Never send during an unauthenticated session; no hello retry loop."""
    co, hd = make(bridge, token="x" * 43)
    job, state = submit(co, hd, request(IID_A))
    assert state == FAILED and "bridge_refused" in hd.get(job.job_id, IID_A)["reason"]
    assert bridge.op_names() == ["H"] and bridge.connections == 1
    job2, state2 = submit(co, hd, request(IID_A, revs=(2, 2, 2)))
    assert state2 == FAILED and bridge.connections == 1         # auth failure is sticky
    assert hd.health()["authFailed"] is True
    hd.shutdown(); co.shutdown()


def test_unauthenticated_connection_refuses_to_send():
    conn = BridgeConnection("127.0.0.1", 9, TOKEN)
    with pytest.raises(BridgeRefused):
        conn.request("Q", lambda seq: b"Q\x00\x01")
    with pytest.raises(ValueError):
        BridgeConnection("192.168.1.5", 58017, TOKEN)           # loopback only


def test_cancel_while_waiting_for_window_sends_nothing(bridge):
    """T09/T10: canceled before the reveal window -> no bank, no params."""
    bridge.beat_step = 0.0
    co, hd = make(bridge, timing="reveal_bar")
    job, _ = submit(co, hd, request(IID_A, reveal=960 * 64), states={"waiting"})
    hd.revoke(job.job_id, IID_A, "canceled_by_client")
    assert hd.wait(job.job_id) == ABORTED
    assert bridge.symbols[1] == [] and bridge.params == []
    hd.shutdown(); co.shutdown()


def test_cancel_mid_frame_closes_frame_and_device_keeps_bank(bridge):
    """T27: abort during the burst -> the frame never commits; decoder left idle (Revert OK)."""
    co, hd = make(bridge)
    holder = {}

    def on_note(slot):
        if len(bridge.symbols[slot]) >= 200 and "done" not in holder:
            holder["done"] = True
            hd.revoke(holder["job"], IID_A, "canceled_by_client")

    bridge.on_note_message = on_note
    job, _ = co.submit(request(IID_A))
    holder["job"] = job.job_id
    while hd.get(job.job_id, IID_A) is None:
        time.sleep(0.005)
    assert hd.wait(job.job_id) == ABORTED
    res = bridge.results(1)
    assert all(code != bp.ST_ACCEPT for code, _ in res) and res[-1][0] == bp.ST_BAD_FRAME
    assert bridge.decoders[1].writing is False and bridge.params == []
    hd.shutdown(); co.shutdown()


def test_superseded_job_is_retracted_before_swap(bridge):
    """A newer job for the same instance revokes the older one; its staged bank is retracted."""
    bridge.playing = False                                       # no bar swap observed yet
    co, hd = make(bridge)
    job1, st1 = submit(co, hd, request(IID_A), states={SENT})
    assert st1 == SENT
    job2, st2 = submit(co, hd, request(IID_A, revs=(2, 2, 2)), states={SENT})
    assert hd.wait(job1.job_id) == RETRACTED
    gen2 = hd._records[job2.job_id].gen
    res = bridge.results(1)
    # job1 is never left staged: either it was retracted (BEGIN + bad COMMIT) or job2's
    # BEGIN cancelled it. The frame staged last on the device is job2's.
    assert res[-1] == (bp.ST_ACCEPT, gen2) and bridge.decoders[1].writing is False
    assert [p for p in bridge.params if p[1]][-1][0] == 1        # latest deferred params = job2's
    hd.shutdown(); co.shutdown()


def test_device_revert_revokes_pending_delivery(bridge):
    """T29: Revert pressed on the device while a delivery waits -> never committed later."""
    bridge.beat_step = 0.0
    co, hd = make(bridge, timing="reveal_bar")
    job, _ = submit(co, hd, request(IID_A, reveal=960 * 64), states={"waiting"})
    time.sleep(0.05)
    bridge.revert_edges[1] += 1
    assert hd.wait(job.job_id) == ABORTED
    assert hd.get(job.job_id, IID_A)["reason"] == "device_revert"
    assert bridge.symbols[1] == []
    hd.shutdown(); co.shutdown()


def test_device_revert_after_send_retracts(bridge):
    bridge.playing = False
    co, hd = make(bridge)
    job, st = submit(co, hd, request(IID_A), states={SENT})
    bridge.revert_edges[1] += 1
    assert hd.wait(job.job_id) == RETRACTED
    assert bridge.results(1)[-1][0] == bp.ST_BAD_FRAME and bridge.decoders[1].writing is False
    hd.shutdown(); co.shutdown()


def test_disconnect_mid_frame_retries_whole_frame(bridge):
    """T27: connection lost after 5 messages -> reconnect, resend from BEGIN; partial never commits."""
    bridge.drop_after_notes = 5
    co, hd = make(bridge)
    job, state = submit(co, hd, request(IID_A))
    assert state == COMMITTED
    assert bridge.connections == 2 and hd.get(job.job_id, IID_A)["attempts"] == 2
    assert [c for c, _ in bridge.results(1)] == [bp.ST_ACCEPT]   # one accept, the full frame
    hd.shutdown(); co.shutdown()


def test_reveal_window_and_late_next_phrase(bridge):
    """T07/T08: sent inside the bar before the reveal; if missed, one phrase later."""
    bridge.beat = 0.0
    bridge.beat_step = 0.5
    co, hd = make(bridge, timing="reveal_bar", mailbox_max_beats_per_s=0.0)   # no mailbox lead
    job, state = submit(co, hd, request(IID_A, reveal=960 * 8))       # reveal at beat 8
    assert state == COMMITTED
    first_n = next(i for i, (_, op, _) in enumerate(bridge.ops) if op == "N")
    q_before = sum(1 for _, op, _ in bridge.ops[:first_n] if op == "Q")
    assert 4.0 <= q_before * 0.5 < 8.0 - 0.5 + 0.5                    # window [4, 7.5]
    assert hd._records[job.job_id].target_beat == 8.0

    bridge2 = FakeBridge(TOKEN)
    bridge2.beat, bridge2.beat_step = 9.0, 0.5                        # already past beat 8: late
    co2, hd2 = make(bridge2, timing="reveal_bar", mailbox_max_beats_per_s=0.0)
    job2, state2 = submit(co2, hd2, request(IID_A, reveal=960 * 8))
    assert state2 == COMMITTED and hd2._records[job2.job_id].target_beat == 8.0 + 16.0
    for x in (hd, co, hd2, co2):
        x.shutdown()
    bridge2.close()


def test_mailbox_transfer_opens_the_window_earlier(bridge):
    """Bridge 0.3 writes the bank into the device mailbox, 64 symbols per 30 ms: the frame is
    sent early enough to land before the reveal bar even at a fast tempo."""
    bridge.beat, bridge.beat_step = 0.0, 0.5
    co, hd = make(bridge, timing="reveal_bar")
    job, state = submit(co, hd, request(IID_A, reveal=960 * 32))      # reveal at beat 32
    assert state == COMMITTED and hd._records[job.job_id].target_beat == 32.0
    symbols = len(bridge.symbols[1])
    cfg = hd._cfg
    transfer = math.ceil(((math.ceil(symbols / 64) + 1) * cfg.mailbox_pace_s + 0.25)
                         * cfg.mailbox_max_beats_per_s)
    assert transfer >= 4                                              # a full frame: > one beat
    first_n = next(i for i, (_, op, _) in enumerate(bridge.ops) if op == "N")
    sent_at = sum(1 for _, op, _ in bridge.ops[:first_n] if op == "Q") * 0.5
    assert 32.0 - 4.0 - transfer <= sent_at <= 32.0 - 0.5 - transfer
    hd.shutdown(); co.shutdown()


def test_loop_wrap_keeps_counting_played_time(bridge):
    """Arranger loop shorter than the wait: a wrap no longer aborts (device keeps direct loads)."""
    bridge.beat, bridge.beat_step = 0.0, 0.5
    co, hd = make(bridge, timing="reveal_bar")
    job, _ = submit(co, hd, request(IID_A, reveal=960 * 24), states={"waiting"})
    for _ in range(4):                                                # a 4-beat loop, wrapping
        end = time.monotonic() + 2
        while bridge.beat < 3.5 and time.monotonic() < end:
            time.sleep(0.001)
        with bridge.lock:
            bridge.beat = 0.0
    assert hd.wait(job.job_id) == COMMITTED
    assert bridge.symbols[1]                                          # the bank was sent
    hd.shutdown(); co.shutdown()


def test_slot_not_bound_waits_then_times_out(bridge):
    bridge.ready = set()
    co, hd = make(bridge, wait=0.2)
    job, state = submit(co, hd, request(IID_A))
    assert state == FAILED and hd.get(job.job_id, IID_A)["reason"] == "timeout_waiting_for_window"
    assert bridge.symbols[1] == []
    hd.shutdown(); co.shutdown()


def test_payload_limit_rejected_before_sending(bridge):
    big = copy.deepcopy(SNAP)
    big["pitch"]["bank"] = SNAP["pitch"]["bank"] * 2                  # 3,072 cells > device protocol
    co, hd = make(bridge, gen=Gate(big))
    job, state = submit(co, hd, request(IID_A))
    assert state == FAILED and hd.get(job.job_id, IID_A)["reason"] == "bank_too_large_for_device_protocol"
    assert bridge.connections == 0
    hd.shutdown(); co.shutdown()


class EmulatedDevice:
    """Feeds the StatusMonitor like the device's ch16 notes would (accept, then swap)."""

    def __init__(self, bridge, monitor, reject_first=False):
        self.bridge, self.monitor, self.reject_first = bridge, monitor, reject_first
        self.seen = 0
        bridge.on_note_message = self

    def __call__(self, slot):
        res = self.bridge.results(slot)
        while self.seen < len(res):
            code, gen = res[self.seen]
            self.seen += 1
            if self.reject_first:
                self.reject_first = False
                self.monitor.feed(bp.ST_BAD_CHECKSUM, bp.status_velocity(gen))
                continue
            self.monitor.feed(code, bp.status_velocity(gen))
            if code == bp.ST_ACCEPT:
                threading.Timer(0.05, self.monitor.feed, (bp.ST_SWAP, bp.status_velocity(gen))).start()


def test_monitor_verifies_accept_and_swap(bridge):
    mon = StatusMonitor()
    EmulatedDevice(bridge, mon)
    co, hd = make(bridge, monitor=mon)
    job, state = submit(co, hd, request(IID_A))
    v = hd.get(job.job_id, IID_A)
    assert state == COMMITTED and v["verified"] is True and v["reason"] == "device_swap"
    hd.shutdown(); co.shutdown()


def test_monitor_reject_triggers_resend(bridge):
    mon = StatusMonitor()
    EmulatedDevice(bridge, mon, reject_first=True)
    co, hd = make(bridge, monitor=mon)
    job, state = submit(co, hd, request(IID_A))
    assert state == COMMITTED and hd.get(job.job_id, IID_A)["attempts"] == 2, hd.get(job.job_id, IID_A)
    hd.shutdown(); co.shutdown()


def test_stale_job_never_delivered(bridge):
    """A job that is no longer current at READY time (superseded) is never sent."""
    gate = Gate(auto=False)
    co, hd = make(bridge, gen=gate)
    j1, _ = co.submit(request(IID_A))
    j2, _ = co.submit(request(IID_A, revs=(2, 2, 2)))                 # supersedes j1
    gate.release.set()
    assert hd.wait(j2.job_id) == COMMITTED
    assert hd.get(j1.job_id, IID_A) is None                           # canceled job never queued
    assert [c for c, _ in bridge.results(1)] == [bp.ST_ACCEPT]
    hd.shutdown(); co.shutdown()


class FakeMidiOut:
    def __init__(self):
        self.sent = []

    def send(self, msg):
        self.sent.append(tuple(msg.bytes()) if hasattr(msg, "bytes") else tuple(msg))

    def close(self):
        pass


def test_midi_m1_refuses_rhythm_without_params_and_sends_melody():
    out = FakeMidiOut()
    co = JobCoordinator(Gate())
    cfg = ServiceConfig(delivery_mode="midi", midi_out_port="GENESIS Monitor", instance_slots=((IID_A, 1),))
    hd = HostDelivery(cfg, co, MidiTransport("GENESIS Monitor", opener=lambda name: out), poll_s=0.005)
    job, state = submit(co, hd, request(IID_A, kind="composition"))
    assert state == FAILED and hd.get(job.job_id, IID_A)["reason"] == "params_unsupported_by_transport"
    assert out.sent == []                                             # F06: no partial reveal
    job, state = submit(co, hd, request(IID_A, kind="melody", revs=(2, 2, 2)))
    assert state == COMMITTED and hd.get(job.job_id, IID_A)["reason"] == "sent_unverified"
    gen = hd._records[job.job_id].gen
    assert out.sent == bp.raw_midi(bp.encode(SNAP["pitch"]["bank"], gen))
    hd.shutdown(); co.shutdown()


def test_midi_mode_single_instance_only():
    co = JobCoordinator(Gate())
    cfg = ServiceConfig(delivery_mode="midi", midi_out_port="x", instance_slots=((IID_A, 1), (IID_B, 2)))
    with pytest.raises(ValueError):
        HostDelivery(cfg, co, MidiTransport("x", opener=lambda n: FakeMidiOut()))
    co.shutdown()


# -- contract + HTTP API -------------------------------------------------------------------
def _delivery_validator():
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    schemas = REPO / "contracts" / "schemas"
    snap = json.loads((schemas / "snapshot.v1.json").read_text(encoding="utf-8"))
    dele = json.loads((schemas / "delivery_status.v1.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(dele)
    reg = Registry().with_resources([(s["$id"], Resource.from_contents(s)) for s in (snap, dele)])
    return Draft202012Validator(dele, registry=reg)


def test_delivery_views_match_contract_and_api(bridge):
    """GET /v1/jobs/{id}/delivery (owner only) and DELETE revoking a pending delivery."""
    from fastapi.testclient import TestClient
    from genesis_service.app import create_app
    bridge.beat_step = 0.0
    co, hd = make(bridge, timing="reveal_bar")
    app = create_app(ServiceConfig(allowed_hosts=("testserver",)), TOKEN, coordinator=co,
                     request_validator=None, delivery=hd)
    c = TestClient(app)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    req = request(IID_A, reveal=960 * 64)
    req["settings"] = {"genre": "x"}
    r = c.post("/v1/jobs", json=req, headers=auth)
    jid = r.json()["jobId"]
    assert hd.wait(jid, {"waiting"}) == "waiting"
    v = c.get(f"/v1/jobs/{jid}/delivery", params={"instanceId": IID_A}, headers=auth)
    assert v.status_code == 200 and v.json()["state"] == "waiting"
    validator = _delivery_validator()
    assert not list(validator.iter_errors(v.json()))
    other = c.get(f"/v1/jobs/{jid}/delivery", params={"instanceId": IID_B}, headers=auth)
    assert other.status_code == 404                                   # no cross-instance view
    assert c.get(f"/v1/jobs/{jid}/delivery", params={"instanceId": IID_A}).status_code == 401
    d = c.delete(f"/v1/jobs/{jid}", params={"instanceId": IID_A}, headers=auth)
    assert d.json()["status"] == "ready"                              # job view unchanged ...
    assert hd.wait(jid) == ABORTED                                     # ... but never delivered
    final = c.get(f"/v1/jobs/{jid}/delivery", params={"instanceId": IID_A}, headers=auth).json()
    assert final["reason"] == "canceled_by_client" and not list(validator.iter_errors(final))
    assert bridge.symbols[1] == []
    health = c.get("/v1/health", headers=auth).json()
    assert health["delivery"]["mode"] == "bridge"
    hd.shutdown(); co.shutdown()


def test_committed_view_carries_snapshot_hash(bridge):
    co, hd = make(bridge)
    job, state = submit(co, hd, request(IID_A))
    v = hd.get(job.job_id, IID_A)
    assert state == COMMITTED and v["snapshotHash"].startswith("sha256:")
    assert not list(_delivery_validator().iter_errors(v))
    hd.shutdown(); co.shutdown()
