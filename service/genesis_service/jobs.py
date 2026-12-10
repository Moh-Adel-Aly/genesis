"""Job coordinator (spec §5.1 step 7, §6.3).

* One concurrent job per instance: a new request for the same instance
  supersedes (cooperatively cancels) the previous unfinished job.
* Instances are independent; jobs are only ever visible to their own instance.
* Work runs on a bounded worker thread pool, never on the HTTP thread.
* Per-job deadline (30 s default). Jobs past deadline fail with
  ``deadline_exceeded``; terminal jobs expire after ``job_ttl_s``.
* Cancellation is cooperative (``CancelToken``). A generator result that
  arrives after cancel / supersede / deadline is discarded, never published.
* Results are swapped in atomically under the lock: a job is either fully
  ``ready`` with its whole snapshot or has no result at all. All state is
  in-memory, so a killed/restarted service has no jobs (GET -> 404) and can
  never deliver half a result.

The actual generation is injected as a ``Generator`` callable so the
coordinator can be tested without the core search package.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from . import metrics
from .logs import log_event, dev_content_enabled

# Status / error vocabulary of contracts/schemas/job_status.v1.json.
QUEUED, RUNNING, READY, FAILED, CANCELED = "queued", "running", "ready", "failed", "canceled"
TERMINAL = frozenset({READY, FAILED, CANCELED})
JOB_ERROR_CODES = frozenset({"invalid_request", "no_match", "timeout", "provider_error", "canceled",
                             "internal"})
REVISION_KEYS = ("activeRevision", "controlRevision", "configRevision")


class CancelToken:
    """Cooperative cancel flag. Usable as ``token.is_set()``, ``token()`` or ``bool(token.cancelled)``."""

    def __init__(self) -> None:
        self._ev = threading.Event()

    def set(self) -> None:
        self._ev.set()

    def is_set(self) -> bool:
        return self._ev.is_set()

    @property
    def cancelled(self) -> bool:
        return self._ev.is_set()

    def __call__(self) -> bool:
        return self._ev.is_set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        return self._ev.wait(timeout)


@dataclass(frozen=True)
class GenerationOutcome:
    status: str                                   # ready | no_match | canceled | error
    snapshot: Optional[Mapping[str, Any]] = None  # wire-form snapshot dict (ready only)
    diagnostics: Mapping[str, Any] = field(default_factory=dict)   # private: logs only
    provider: str = ""                            # public label, e.g. "local" / "anthropic:<model>"
    is_ai: Optional[bool] = None
    error: str = ""                               # one of JOB_ERROR_CODES for status "error"


# Generator(request_dict, cancel_token, deadline_monotonic) -> GenerationOutcome
Generator = Callable[[Mapping[str, Any], CancelToken, float], GenerationOutcome]


class CoordinatorError(Exception):
    code = "error"
    http_status = 400

    def __init__(self, message: str = "", **extra: Any):
        super().__init__(message or self.code)
        self.extra = extra


class StaleRevision(CoordinatorError):
    code, http_status = "stale_revision", 409


class IdempotencyConflict(CoordinatorError):
    code, http_status = "idempotency_conflict", 409


class QueueFull(CoordinatorError):
    code, http_status = "queue_full", 503


class TooManyInstances(CoordinatorError):
    code, http_status = "too_many_instances", 503


class UnknownJob(CoordinatorError):
    code, http_status = "unknown_job", 404


class UnknownInstance(CoordinatorError):
    code, http_status = "unknown_instance", 404


class ShuttingDown(CoordinatorError):
    code, http_status = "shutting_down", 503


ERROR_MESSAGES = {
    "invalid_request": "request rejected by core validation",
    "timeout": "job deadline exceeded",
    "provider_error": "planner/reviewer provider failed",
    "internal": "generation failed",
}


def fingerprint(request: Mapping[str, Any]) -> str:
    raw = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class Job:
    job_id: str
    request_id: str
    instance_id: str
    kind: str
    revisions: Tuple[int, int, int]
    request: Mapping[str, Any]
    fingerprint: str
    created_at: float
    deadline: float
    cancel: CancelToken = field(default_factory=CancelToken)
    status: str = QUEUED
    error_code: str = ""
    error_message: str = ""
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    snapshot: Optional[Mapping[str, Any]] = None
    provider: str = ""
    is_ai: Optional[bool] = None

    def view(self) -> Dict[str, Any]:
        """job_status.v1 document. Snapshot (``result``) only when ready."""
        d: Dict[str, Any] = {
            "schemaVersion": 1, "jobId": self.job_id, "requestId": self.request_id,
            "instanceId": self.instance_id, "kind": self.kind, "status": self.status,
            "activeRevision": self.revisions[0], "controlRevision": self.revisions[1],
            "configRevision": self.revisions[2],
        }
        if self.provider:
            d["provider"] = self.provider[:128]
        if self.is_ai is not None:
            d["isAi"] = bool(self.is_ai)
        if self.status == READY and self.snapshot is not None:
            d["result"] = self.snapshot
        elif self.status in (FAILED, CANCELED) and self.error_code:
            d["error"] = {"code": self.error_code, "message": self.error_message[:500]}
        return d


@dataclass
class InstanceState:
    max_revisions: Tuple[int, int, int] = (0, 0, 0)
    current_job_id: Optional[str] = None
    last_seen: float = 0.0


class JobCoordinator:
    def __init__(self, generator: Generator, *, max_workers: int = 4, job_deadline_s: float = 30.0,
                 job_ttl_s: float = 300.0, instance_ttl_s: float = 3600.0, max_instances: int = 64,
                 max_jobs: int = 256, clock: Callable[[], float] = time.monotonic):
        self._generator = generator
        self._clock = clock
        self._deadline_s = job_deadline_s
        self._ttl_s = job_ttl_s
        self._instance_ttl_s = instance_ttl_s
        self._max_instances = max_instances
        self._max_jobs = max_jobs
        self._lock = threading.RLock()
        self._jobs: Dict[str, Job] = {}
        self._by_request: Dict[str, str] = {}
        self._instances: Dict[str, InstanceState] = {}
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="genesis-job")
        self._closed = False
        # Job listeners (host delivery): called with (event, job_id, instance_id) on a
        # separate single thread, never under the coordinator lock. Events: "ready",
        # "canceled", "failed".
        self._listeners: list = []
        self._notify = ThreadPoolExecutor(max_workers=1, thread_name_prefix="genesis-job-events")

    # -- public API ---------------------------------------------------------
    def submit(self, request: Mapping[str, Any]) -> Tuple[Job, bool]:
        """Returns (job, created). Raises CoordinatorError subclasses."""
        now = self._clock()
        request_id = str(request["requestId"])
        instance_id = str(request["instanceId"])
        revs = tuple(int(request[k]) for k in REVISION_KEYS)
        fp = fingerprint(request)
        with self._lock:
            if self._closed:
                raise ShuttingDown("service is shutting down")
            self._sweep_locked(now)
            existing_id = self._by_request.get(request_id)
            if existing_id is not None:
                job = self._jobs[existing_id]
                if job.fingerprint != fp or job.instance_id != instance_id:
                    raise IdempotencyConflict("requestId reused with a different payload")
                return job, False
            inst = self._instances.get(instance_id)
            if inst is None:
                if len(self._instances) >= self._max_instances:
                    raise TooManyInstances("instance limit reached")
            else:
                stale = [k for k, new, seen in zip(REVISION_KEYS, revs, inst.max_revisions) if new < seen]
                if stale:
                    log_event("job_rejected", requestId=request_id, instanceId=instance_id,
                              reason="stale_revision", code=",".join(stale))
                    raise StaleRevision("newer revision already seen: " + ",".join(stale),
                                        stale=stale, seen=dict(zip(REVISION_KEYS, inst.max_revisions)))
            if len(self._jobs) >= self._max_jobs:
                raise QueueFull("job table full")
            if inst is None:
                inst = self._instances[instance_id] = InstanceState()
                log_event("instance_registered", instanceId=instance_id)
            inst.max_revisions = tuple(max(a, b) for a, b in zip(inst.max_revisions, revs))  # type: ignore
            inst.last_seen = now
            if inst.current_job_id:
                prev = self._jobs.get(inst.current_job_id)
                if prev is not None and prev.status not in TERMINAL:
                    self._finish_locked(prev, CANCELED, "canceled", "superseded", now)
            job = Job(job_id=str(uuid.uuid4()), request_id=request_id, instance_id=instance_id,
                      kind=str(request.get("kind", "")), revisions=revs, request=request,
                      fingerprint=fp, created_at=now, deadline=now + self._deadline_s)
            self._jobs[job.job_id] = job
            self._by_request[request_id] = job.job_id
            inst.current_job_id = job.job_id
            log_event("job_accepted", jobId=job.job_id, requestId=request_id, instanceId=instance_id,
                      kind=job.kind, activeRevision=revs[0], controlRevision=revs[1],
                      configRevision=revs[2])
            self._pool.submit(self._run, job)
            return job, True

    def get(self, job_id: str, instance_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            self._sweep_locked(self._clock())
            job = self._lookup_locked(job_id, instance_id)
            return job.view()

    def cancel(self, job_id: str, instance_id: Optional[str] = None) -> Dict[str, Any]:
        """Idempotent: canceling a terminal job just returns its state."""
        now = self._clock()
        with self._lock:
            self._sweep_locked(now)
            job = self._lookup_locked(job_id, instance_id)
            if job.status not in TERMINAL:
                self._finish_locked(job, CANCELED, "canceled", "canceled by client", now)
            return job.view()

    def add_listener(self, fn: Callable[[str, str, str], None]) -> None:
        with self._lock:
            self._listeners.append(fn)

    def is_deliverable(self, job_id: str, instance_id: str) -> bool:
        """True iff the job is READY, owned by ``instance_id`` and still that instance's
        current job (not superseded, canceled, expired or stale)."""
        with self._lock:
            self._sweep_locked(self._clock())
            job = self._jobs.get(job_id)
            inst = self._instances.get(instance_id)
            return (job is not None and inst is not None and job.instance_id == instance_id
                    and job.status == READY and job.snapshot is not None
                    and inst.current_job_id == job_id
                    and all(j >= m for j, m in zip(job.revisions, inst.max_revisions)))

    def ready_payload(self, job_id: str, instance_id: str) -> Optional[Tuple[str, Mapping[str, Any], Mapping[str, Any]]]:
        """(kind, snapshot, request) of a deliverable job, else None. Private to host delivery."""
        with self._lock:
            if not self.is_deliverable(job_id, instance_id):
                return None
            job = self._jobs[job_id]
            return job.kind, job.snapshot, job.request   # type: ignore[return-value]

    def known_instance(self, instance_id: str) -> bool:
        with self._lock:
            return instance_id in self._instances

    def stats(self) -> Dict[str, int]:
        with self._lock:
            active = sum(1 for j in self._jobs.values() if j.status not in TERMINAL)
            return {"jobs": len(self._jobs), "activeJobs": active, "instances": len(self._instances)}

    def sweep(self) -> None:
        with self._lock:
            self._sweep_locked(self._clock())

    def shutdown(self, wait: bool = False) -> None:
        """Cancel everything; late results from still-running workers are discarded."""
        now = self._clock()
        with self._lock:
            self._closed = True
            for job in self._jobs.values():
                if job.status not in TERMINAL:
                    self._finish_locked(job, CANCELED, "canceled", "service shutdown", now)
        self._pool.shutdown(wait=wait, cancel_futures=True)
        self._notify.shutdown(wait=wait, cancel_futures=True)

    # -- internals ------------------------------------------------------------
    def _lookup_locked(self, job_id: str, instance_id: Optional[str]) -> Job:
        if instance_id is not None and instance_id not in self._instances:
            raise UnknownInstance("unknown instance")
        job = self._jobs.get(job_id)
        # A job of another instance is reported as unknown: no cross-instance delivery.
        if job is None or (instance_id is not None and job.instance_id != instance_id):
            raise UnknownJob("unknown job")
        return job

    def _finish_locked(self, job: Job, status: str, code: str, message: str, now: float) -> None:
        job.status = status
        job.error_code = code if code in JOB_ERROR_CODES else ("internal" if code else "")
        job.error_message = message
        job.finished_at = now
        if status != READY:
            job.snapshot = None
        if status in (CANCELED, FAILED):
            job.cancel.set()
        if self._listeners and status in (READY, CANCELED, FAILED) and not self._closed:
            for fn in list(self._listeners):
                try:
                    self._notify.submit(fn, status, job.job_id, job.instance_id)
                except RuntimeError:      # notifier already shut down
                    pass
        dur = int(((job.finished_at or now) - job.created_at) * 1000)
        log_event("job_finished", jobId=job.job_id, requestId=job.request_id,
                  instanceId=job.instance_id, kind=job.kind, status=status, code=code, reason=message,
                  durationMs=dur)

    def _sweep_locked(self, now: float) -> None:
        for job in list(self._jobs.values()):
            if job.status not in TERMINAL and now > job.deadline:
                self._finish_locked(job, FAILED, "timeout", "job deadline exceeded", now)
            if job.status in TERMINAL and job.finished_at is not None and now - job.finished_at > self._ttl_s:
                del self._jobs[job.job_id]
                if self._by_request.get(job.request_id) == job.job_id:
                    del self._by_request[job.request_id]
                inst = self._instances.get(job.instance_id)
                if inst is not None and inst.current_job_id == job.job_id:
                    inst.current_job_id = None
                log_event("job_expired", jobId=job.job_id, instanceId=job.instance_id)
        for iid, inst in list(self._instances.items()):
            if inst.current_job_id is None and now - inst.last_seen > self._instance_ttl_s:
                del self._instances[iid]

    def _run(self, job: Job) -> None:
        with self._lock:
            if job.status != QUEUED:
                return
            now = self._clock()
            if now > job.deadline:
                self._finish_locked(job, FAILED, "timeout", "job deadline exceeded", now)
                return
            job.status = RUNNING
            job.started_at = now
        metrics.set_context(job.job_id, job.request_id, job.kind)   # per worker thread
        try:
            outcome = self._generator(job.request, job.cancel, job.deadline)
            if not isinstance(outcome, GenerationOutcome):
                raise TypeError("generator returned an unexpected type")
        except Exception as exc:  # worker failure must be recoverable
            log_event("generator_exception", logging.WARNING, jobId=job.job_id,
                      errorType=type(exc).__name__)
            outcome = GenerationOutcome(status="error", error="internal")
        finally:
            metrics.clear_context()
        now = self._clock()
        with self._lock:
            if job.status != RUNNING:
                log_event("late_result_discarded", jobId=job.job_id, instanceId=job.instance_id,
                          status=job.status, code=job.error_code)
                return
            if job.cancel.is_set():
                self._finish_locked(job, CANCELED, "canceled", job.error_message or "canceled", now)
                return
            if now > job.deadline:
                log_event("late_result_discarded", jobId=job.job_id, instanceId=job.instance_id,
                          reason="deadline_exceeded")
                self._finish_locked(job, FAILED, "timeout", "job deadline exceeded", now)
                return
            if outcome.diagnostics:
                log_event("job_diagnostics", logging.DEBUG, jobId=job.job_id,
                          detail=dict(outcome.diagnostics) if dev_content_enabled() else None)
            job.provider = str(outcome.provider or "")
            job.is_ai = outcome.is_ai
            if outcome.status == "ready" and outcome.snapshot is not None:
                job.snapshot = outcome.snapshot      # whole result swapped in atomically
                self._finish_locked(job, READY, "", "", now)
            elif outcome.status == "no_match":
                # NO MATCH is private: the active bank simply continues.
                self._finish_locked(job, FAILED, "no_match", "no candidate passed validation", now)
            elif outcome.status == "canceled":
                self._finish_locked(job, CANCELED, "canceled", "canceled", now)
            else:
                code = outcome.error if outcome.error in JOB_ERROR_CODES else "internal"
                self._finish_locked(job, FAILED, code, ERROR_MESSAGES.get(code, "generation failed"), now)
