"""Job coordinator (spec §5.1 step 7, §6.3). Covers T10, T14, T23, T27 (simulated)."""
import threading
import time
import uuid

import pytest

from genesis_service.jobs import (
    CANCELED, FAILED, READY, GenerationOutcome, IdempotencyConflict, JobCoordinator,
    QueueFull, StaleRevision, UnknownInstance, UnknownJob,
)


def req(instance=None, a=1, c=1, g=1, kind="rhythm", rid=None):
    return {"schemaVersion": 1, "requestId": rid or str(uuid.uuid4()),
            "instanceId": instance or str(uuid.uuid4()), "kind": kind,
            "activeRevision": a, "controlRevision": c, "configRevision": g, "settings": {}}


def wait_for(fn, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.005)
    return False


class Gate:
    """Generator that blocks until released (or canceled), then returns a fixed outcome."""

    def __init__(self, outcome=None):
        self.release = threading.Event()
        self.started = threading.Event()
        self.saw_cancel = []
        self.outcome = outcome or GenerationOutcome(status="ready", snapshot={"bank": [60] * 4})

    def __call__(self, request, cancel, deadline):
        self.started.set()
        while not self.release.wait(0.005):
            if cancel.is_set():
                self.saw_cancel.append(request["requestId"])
                return GenerationOutcome(status="canceled")
        return self.outcome


def instant(outcome):
    return lambda request, cancel, deadline: outcome


def test_ready_result_published():
    co = JobCoordinator(instant(GenerationOutcome(status="ready", snapshot={"x": 1},
                                                  provider="local", is_ai=False)))
    job, created = co.submit(req())
    assert created
    assert wait_for(lambda: co.get(job.job_id)["status"] == READY)
    v = co.get(job.job_id)
    assert v["result"] == {"x": 1} and v["provider"] == "local" and v["isAi"] is False
    assert "error" not in v
    co.shutdown()


def test_no_match_and_error_have_no_result():
    co = JobCoordinator(instant(GenerationOutcome(status="no_match")))
    job, _ = co.submit(req())
    assert wait_for(lambda: co.get(job.job_id)["status"] == FAILED)
    v = co.get(job.job_id)
    assert "result" not in v and v["error"]["code"] == "no_match"

    def boom(*_):
        raise RuntimeError("secret note content 60 62 63")
    co2 = JobCoordinator(boom)
    job2, _ = co2.submit(req())
    assert wait_for(lambda: co2.get(job2.job_id)["status"] == FAILED)
    v = co2.get(job2.job_id)
    assert v["error"]["code"] == "internal" and "result" not in v
    assert "60 62" not in str(v) and "RuntimeError" not in str(v)   # no exception text leaks
    co.shutdown(); co2.shutdown()


def test_idempotent_by_request_id_and_conflict():
    co = JobCoordinator(Gate())
    r = req()
    j1, c1 = co.submit(r)
    j2, c2 = co.submit(dict(r))
    assert c1 and not c2 and j1.job_id == j2.job_id
    bad = dict(r, kind="melody")
    with pytest.raises(IdempotencyConflict):
        co.submit(bad)
    co.shutdown()


def test_supersede_cancels_previous_job_of_same_instance():
    gate = Gate()
    co = JobCoordinator(gate)
    inst = str(uuid.uuid4())
    j1, _ = co.submit(req(inst))
    assert gate.started.wait(2)
    j2, _ = co.submit(req(inst, kind="melody"))
    assert co.get(j1.job_id)["status"] == CANCELED
    assert co.get(j1.job_id)["error"] == {"code": "canceled", "message": "superseded"}
    gate.release.set()
    assert wait_for(lambda: co.get(j2.job_id)["status"] == READY)
    assert co.get(j1.job_id)["status"] == CANCELED          # late result discarded
    co.shutdown()


def test_instances_are_independent_and_isolated():
    gate = Gate()
    co = JobCoordinator(gate, max_workers=4)
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    ja, _ = co.submit(req(a))
    jb, _ = co.submit(req(b))
    assert co.get(ja.job_id)["status"] != CANCELED and co.get(jb.job_id)["status"] != CANCELED
    with pytest.raises(UnknownJob):
        co.get(ja.job_id, b)                 # other instance cannot see the job
    with pytest.raises(UnknownJob):
        co.cancel(ja.job_id, b)
    with pytest.raises(UnknownInstance):
        co.get(ja.job_id, str(uuid.uuid4()))
    gate.release.set()
    assert wait_for(lambda: co.get(ja.job_id, a)["status"] == READY and co.get(jb.job_id, b)["status"] == READY)
    co.shutdown()


def test_stale_revision_rejected_per_instance():
    co = JobCoordinator(instant(GenerationOutcome(status="no_match")))
    inst = str(uuid.uuid4())
    co.submit(req(inst, a=5, c=3, g=2))
    for stale in (dict(a=4, c=3, g=2), dict(a=5, c=2, g=2), dict(a=5, c=3, g=1)):
        with pytest.raises(StaleRevision):
            co.submit(req(inst, **stale))
    co.submit(req(inst, a=5, c=3, g=2))      # equal revisions are fine
    co.submit(req(str(uuid.uuid4()), a=0, c=0, g=0))   # other instance unaffected
    co.shutdown()


def test_cancel_is_idempotent_and_late_result_discarded():
    gate = Gate()
    co = JobCoordinator(gate)
    inst = str(uuid.uuid4())
    job, _ = co.submit(req(inst))
    assert gate.started.wait(2)
    assert co.cancel(job.job_id, inst)["status"] == CANCELED
    assert co.cancel(job.job_id, inst)["status"] == CANCELED
    gate.release.set()
    time.sleep(0.05)
    v = co.get(job.job_id, inst)
    assert v["status"] == CANCELED and "result" not in v
    co.shutdown()


def test_cancel_after_ready_keeps_ready():
    co = JobCoordinator(instant(GenerationOutcome(status="ready", snapshot={"x": 1})))
    inst = str(uuid.uuid4())
    job, _ = co.submit(req(inst))
    assert wait_for(lambda: co.get(job.job_id)["status"] == READY)
    assert co.cancel(job.job_id, inst)["status"] == READY
    co.shutdown()


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            return self.t

    def advance(self, dt):
        with self.lock:
            self.t += dt


def test_deadline_exceeded_discards_late_result():
    clock = FakeClock()
    gate = Gate()
    co = JobCoordinator(gate, clock=clock, job_deadline_s=30.0)
    job, _ = co.submit(req())
    assert gate.started.wait(2)
    clock.advance(31)
    v = co.get(job.job_id)
    assert v["status"] == FAILED and v["error"]["code"] == "timeout"
    gate.release.set()
    time.sleep(0.05)
    assert co.get(job.job_id)["status"] == FAILED
    co.shutdown()


def test_expired_jobs_are_cleaned_up():
    clock = FakeClock()
    co = JobCoordinator(instant(GenerationOutcome(status="no_match")), clock=clock, job_ttl_s=60)
    r = req()
    job, _ = co.submit(r)
    assert wait_for(lambda: co.get(job.job_id)["status"] == FAILED)
    clock.advance(61)
    with pytest.raises(UnknownJob):
        co.get(job.job_id)
    assert co.stats()["jobs"] == 0


@pytest.mark.parametrize("code", ["provider_error", "timeout", "invalid_request", "weird-code"])
def test_error_codes_are_from_contract_vocabulary(code):
    co = JobCoordinator(instant(GenerationOutcome(status="error", error=code)))
    job, _ = co.submit(req())
    assert wait_for(lambda: co.get(job.job_id)["status"] == FAILED)
    assert co.get(job.job_id)["error"]["code"] == (code if code != "weird-code" else "internal")
    co.shutdown()


def test_views_match_job_status_schema():
    validate = pytest.importorskip("genesis_core.validate")
    gate = Gate()
    co = JobCoordinator(gate)
    inst = str(uuid.uuid4())
    j1, _ = co.submit(req(inst))
    assert validate.schema_violations("job_status", co.get(j1.job_id)) == []
    co.submit(req(inst))                           # supersede -> canceled with error
    assert validate.schema_violations("job_status", co.get(j1.job_id)) == []
    co2 = JobCoordinator(instant(GenerationOutcome(status="no_match", provider="local", is_ai=False)))
    j2, _ = co2.submit(req())
    assert wait_for(lambda: co2.get(j2.job_id)["status"] == FAILED)
    assert validate.schema_violations("job_status", co2.get(j2.job_id)) == []
    gate.release.set()
    co.shutdown(); co2.shutdown()


def test_queue_full():
    gate = Gate()
    co = JobCoordinator(gate, max_jobs=2)
    co.submit(req()); co.submit(req())
    with pytest.raises(QueueFull):
        co.submit(req())
    gate.release.set()
    co.shutdown()


def test_shutdown_leaves_nothing_half_delivered():
    gate = Gate()
    co = JobCoordinator(gate)
    inst = str(uuid.uuid4())
    job, _ = co.submit(req(inst))
    assert gate.started.wait(2)
    co.shutdown(wait=False)
    gate.release.set()
    time.sleep(0.05)
    v = co.get(job.job_id, inst)
    assert v["status"] == CANCELED and "result" not in v
    # a fresh coordinator (restart) knows nothing about the old job
    co2 = JobCoordinator(gate)
    with pytest.raises(UnknownJob):
        co2.get(job.job_id)
    co2.shutdown()
