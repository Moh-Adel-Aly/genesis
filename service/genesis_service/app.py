"""Loopback HTTP JSON job API (spec §6.3).

Endpoints (all require ``Authorization: Bearer <token>``):
  GET    /v1/health                         version, capabilities, provider readiness
  POST   /v1/jobs                           validate request -> 202 + jobId (idempotent by requestId)
  GET    /v1/jobs/{jobId}?instanceId=...    queued/running/ready/failed/canceled
  DELETE /v1/jobs/{jobId}?instanceId=...    cancel (safe to repeat)

Job responses (POST 202, GET, DELETE) are ``contracts/schemas/job_status.v1.json``
documents: schemaVersion, jobId, requestId, instanceId, kind, status, revision
ids, optional provider/isAi, ``result`` (the snapshot, only when ready) and
``error {code, message}`` for failed/canceled jobs (NO MATCH is ``failed`` with
code ``no_match``). Rejections and other responses use the same envelope keys
(schemaVersion, requestId, activeRevision/controlRevision/configRevision -
null when unknown - and status, ``"rejected"`` for errors) plus
``error: {code, message}``. A repeated POST with the same requestId and payload
returns the same job (header ``X-Genesis-Idempotent-Replay: true``).

Instances: an instance is registered implicitly by its first accepted POST
/v1/jobs. GET/DELETE must name the owning ``instanceId``; an instance that never
submitted a job is rejected as ``unknown_instance`` and a job owned by another
instance is reported as ``unknown_job`` (no cross-instance delivery).
Stale revisions (any of active/control/config revision lower than the highest
already seen for that instance) are rejected with 409 ``stale_revision``.

Host delivery (optional, ``ServiceConfig.delivery_mode`` != "off", docs/bridge.md):
  GET    /v1/jobs/{jobId}/delivery?instanceId=...   delivery_status.v1 of a READY job
  DELETE /v1/jobs/{jobId}  additionally revokes a pending delivery: a READY job stays
         READY in the job view, but its snapshot is never committed to the device
         (retracted if the device already staged it).
"""
from __future__ import annotations

import hmac
import json
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Callable, Dict, List, Mapping, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from genesis_core.types import ALGORITHM_VERSION, SCHEMA_VERSION, RequestKind

from . import SERVICE_NAME, __version__
from . import metrics as metrics_mod
from .models import ALLOWED_MODELS, UnknownModel
from .settings import ModelSelector
from .config import ServiceConfig, anthropic_credentials_hint
from .jobs import REVISION_KEYS, CoordinatorError, Generator, JobCoordinator
from .logs import log_event

SUPPORTED_SCHEMA_VERSIONS = (SCHEMA_VERSION,)
MAX_REVISION = 2 ** 63 - 1
POLL_INTERVAL_MS = 150
_DEFAULT = object()


def envelope(status: str, *, request_id: Optional[str] = None,
             revisions: Optional[Mapping[str, Any]] = None, **extra: Any) -> Dict[str, Any]:
    revisions = revisions or {}
    body: Dict[str, Any] = {"schemaVersion": SCHEMA_VERSION, "requestId": request_id}
    for k in REVISION_KEYS:
        body[k] = revisions.get(k)
    body["status"] = status
    body.update(extra)
    return body


def error_response(http: int, code: str, message: str, *, request_id: Optional[str] = None,
                   revisions: Optional[Mapping[str, Any]] = None, **extra: Any) -> JSONResponse:
    err: Dict[str, Any] = {"code": code, "message": message}
    err.update(extra)
    return JSONResponse(envelope("rejected", request_id=request_id, revisions=revisions, error=err),
                        status_code=http)


def _is_uuid(v: Any) -> bool:
    if not isinstance(v, str) or len(v) != 36:
        return False
    try:
        uuid.UUID(v)
        return True
    except ValueError:
        return False


def _host_only(host_header: str) -> str:
    h = host_header.strip().lower()
    if h.startswith("["):
        return h[: h.find("]") + 1] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def structural_errors(req: Mapping[str, Any]) -> List[str]:
    errs: List[str] = []
    if not _is_uuid(req.get("requestId")):
        errs.append("requestId must be a UUID string")
    if not _is_uuid(req.get("instanceId")):
        errs.append("instanceId must be a UUID string")
    if req.get("kind") not in [k.value for k in RequestKind]:
        errs.append("kind must be one of rhythm|melody|composition")
    for k in REVISION_KEYS:
        v = req.get(k)
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= MAX_REVISION:
            errs.append(f"{k} must be a non-negative integer")
    if not isinstance(req.get("settings"), dict):
        errs.append("settings must be an object")
    return errs


def create_app(config: Optional[ServiceConfig] = None, token: str = "", *,
               generator: Optional[Generator] = None, coordinator: Optional[JobCoordinator] = None,
               request_validator: Any = _DEFAULT, clock: Callable[[], float] = time.monotonic,
               delivery: Any = _DEFAULT, model_selector: Optional[ModelSelector] = None) -> FastAPI:
    config = config or ServiceConfig()
    if not token or len(token) < 16:
        raise ValueError("a random token of at least 16 characters is required")
    token_bytes = token.encode("utf-8")
    from . import generation
    if model_selector is None:
        model_selector = ModelSelector(config.anthropic_model, persist=config.persist_settings)
    if request_validator is _DEFAULT:
        request_validator = generation.core_request_validator()
    if coordinator is None:
        if generator is None:
            generator = generation.make_core_generator(config, model_selector=model_selector)
        coordinator = JobCoordinator(
            generator, max_workers=config.max_workers, job_deadline_s=config.job_deadline_s,
            job_ttl_s=config.job_ttl_s, instance_ttl_s=config.instance_ttl_s,
            max_instances=config.max_instances, max_jobs=config.max_jobs, clock=clock)
    allowed_hosts = {h.lower() for h in config.allowed_hosts}
    if delivery is _DEFAULT:
        from .delivery import create_delivery
        delivery = create_delivery(config, coordinator, token)

    def submit_internal(req: Dict[str, Any]):
        """Validation + submit for requests built inside the service (device presses)."""
        errs = structural_errors(req)
        if not errs and request_validator is not None:
            errs = list(request_validator(req))
        if errs:
            log_event("job_rejected", requestId=req.get("requestId"), reason="invalid_request")
            return False, "invalid_request: " + "; ".join(str(e) for e in errs[:3])
        try:
            job, _ = coordinator.submit(req)
        except CoordinatorError as exc:
            return False, exc.code
        return True, job.view()

    watcher = None
    if (delivery is not None and config.press_watch
            and getattr(getattr(delivery, "transport", None), "name", "") == "bridge"):
        from .press import PressWatcher
        watcher = PressWatcher(delivery, submit_internal)

    @asynccontextmanager
    async def lifespan(_app):
        if watcher is not None:
            watcher.start()
        yield
        if watcher is not None:
            watcher.stop()
        if delivery is not None:
            delivery.shutdown()
        coordinator.shutdown(wait=False)   # cancel in-flight jobs; late results are discarded

    app = FastAPI(title=SERVICE_NAME, version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)
    app.state.coordinator = coordinator
    app.state.config = config
    app.state.delivery = delivery
    app.state.press_watcher = watcher
    app.state.model_selector = model_selector

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if _host_only(request.headers.get("host", "")) not in allowed_hosts:
            return error_response(400, "invalid_host", "host header not allowed")
        auth = request.headers.get("authorization", "")
        presented = auth[7:].encode("utf-8") if auth[:7].lower() == "bearer " else b""
        if not hmac.compare_digest(presented, token_bytes):
            log_event("auth_rejected", code="unauthorized")
            resp = error_response(401, "unauthorized", "missing or invalid bearer token")
            resp.headers["WWW-Authenticate"] = "Bearer"
            return resp
        cl = request.headers.get("content-length")
        if cl is not None:
            try:
                if int(cl) > config.max_body_bytes:
                    return error_response(413, "payload_too_large",
                                          f"body exceeds {config.max_body_bytes} bytes")
            except ValueError:
                return error_response(400, "invalid_request", "bad content-length")
        return await call_next(request)

    @app.exception_handler(StarletteHTTPException)
    async def http_exc(request: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return error_response(exc.status_code, code, str(exc.detail))

    @app.get("/v1/health")
    def health():
        from .generation import core_status
        core = core_status()
        if config.provider_mode == "anthropic":
            try:
                import anthropic
                sdk = getattr(anthropic, "__version__", "unknown")
            except ImportError:
                sdk = None
            provider = {"mode": "anthropic", "name": f"anthropic:{model_selector.get()}",
                        "isAi": True, "ready": sdk is not None, "sdkVersion": sdk,
                        "credentials": anthropic_credentials_hint()}
        else:
            provider = {"mode": "local", "name": "local", "isAi": False,
                        "ready": core.get("local_provider", False)}
        ready = provider["ready"] and core.get("search", False) and core.get("serialize", False)
        return envelope(
            "ok" if ready else "degraded",
            service={"name": SERVICE_NAME, "version": __version__, "algorithmVersion": ALGORITHM_VERSION},
            capabilities={"schemaVersions": list(SUPPORTED_SCHEMA_VERSIONS),
                          "kinds": [k.value for k in RequestKind], "maxBodyBytes": config.max_body_bytes,
                          "jobDeadlineMs": int(config.job_deadline_s * 1000),
                          "maxConcurrentJobsPerInstance": 1, "pollIntervalMs": POLL_INTERVAL_MS,
                          "idempotentBy": "requestId"},
            provider=provider, core=core, stats=coordinator.stats(),
            delivery=delivery.health() if delivery is not None else {"mode": "off"})

    @app.post("/v1/jobs")
    async def create_job(request: Request):
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > config.max_body_bytes:
                return error_response(413, "payload_too_large", f"body exceeds {config.max_body_bytes} bytes")
            chunks.append(chunk)
        try:
            req = json.loads(b"".join(chunks).decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return error_response(400, "invalid_request", "body is not valid UTF-8 JSON")
        if not isinstance(req, dict):
            return error_response(400, "invalid_request", "body must be a JSON object")
        rid = req.get("requestId") if _is_uuid(req.get("requestId")) else None
        revs = {k: req.get(k) for k in REVISION_KEYS if isinstance(req.get(k), int)}
        sv = req.get("schemaVersion")
        if isinstance(sv, bool) or sv not in SUPPORTED_SCHEMA_VERSIONS:
            return error_response(400, "unsupported_version",
                                  f"supported schemaVersion: {list(SUPPORTED_SCHEMA_VERSIONS)}",
                                  request_id=rid, revisions=revs)
        errs = structural_errors(req)
        if not errs and request_validator is not None:
            errs = list(request_validator(req))
        if errs:
            log_event("job_rejected", requestId=rid, reason="invalid_request")
            return error_response(422, "invalid_request", "request failed validation",
                                  request_id=rid, revisions=revs, details=errs[:10])
        try:
            job, created = coordinator.submit(req)
        except CoordinatorError as exc:
            return error_response(exc.http_status, exc.code, str(exc), request_id=rid, revisions=revs,
                                  **{k: v for k, v in exc.extra.items() if k in ("stale", "seen")})
        headers = {"X-Genesis-Idempotent-Replay": "true" if not created else "false"}
        return JSONResponse(job.view(), status_code=202, headers=headers)

    def _instance_param(request: Request):
        iid = request.query_params.get("instanceId")
        if not _is_uuid(iid):
            return None, error_response(400, "invalid_request", "instanceId query parameter (UUID) required")
        return iid, None

    @app.get("/v1/jobs/{job_id}")
    def get_job(job_id: str, request: Request):
        iid, err = _instance_param(request)
        if err:
            return err
        try:
            view = coordinator.get(job_id, iid)
        except CoordinatorError as exc:
            return error_response(exc.http_status, exc.code, str(exc))
        return view

    @app.delete("/v1/jobs/{job_id}")
    def cancel_job(job_id: str, request: Request):
        iid, err = _instance_param(request)
        if err:
            return err
        try:
            view = coordinator.cancel(job_id, iid)
        except CoordinatorError as exc:
            return error_response(exc.http_status, exc.code, str(exc))
        if delivery is not None:
            delivery.revoke(job_id, iid, reason="canceled_by_client")
        return view

    @app.get("/v1/jobs/{job_id}/delivery")
    def get_delivery(job_id: str, request: Request):
        iid, err = _instance_param(request)
        if err:
            return err
        try:
            coordinator.get(job_id, iid)          # ownership check: no cross-instance view
        except CoordinatorError as exc:
            return error_response(exc.http_status, exc.code, str(exc))
        view = delivery.get(job_id, iid) if delivery is not None else None
        if view is None:
            return error_response(404, "unknown_delivery", "no delivery for this job")
        return view

    # -- device setup values (song analysis "apply to device") ----------------------------
    @app.post("/v1/slots/{slot}/settings")
    async def put_slot_settings(slot: int, request: Request):
        """Write genre/key/scale/phrase length onto the GENESIS device of bridge slot 1..4,
        as if turned by hand. Takes effect for the next press (the playing bank is unchanged)."""
        if delivery is None or getattr(delivery.transport, "name", "") != "bridge":
            return error_response(409, "bridge_unavailable", "needs --delivery bridge")
        if not 1 <= slot <= 4:
            return error_response(400, "invalid_request", "slot must be 1..4")
        try:
            body = json.loads((await request.body()).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return error_response(400, "invalid_request", "body is not valid UTF-8 JSON")
        from .press import encode_settings
        try:
            writes = encode_settings(body if isinstance(body, dict) else {})
        except ValueError as exc:
            return error_response(422, "invalid_request", str(exc))
        if not writes:
            return error_response(400, "invalid_request", "nothing to write")
        from .delivery import BridgeRefused, TransportError
        try:
            delivery.transport.send_params(slot, writes, at_next_bar=False)
        except BridgeRefused as exc:
            return error_response(409, "bridge_refused", exc.code)
        except TransportError:
            return error_response(503, "bridge_unreachable", "Bitwig / GENESIS Bridge not reachable")
        log_event("slot_settings_written", slot=slot, writes=len(writes))
        return envelope("ok", slot=slot, written=[w[0] for w in writes])

    # -- model selection (applies to the next job) and per-model metrics ------------------
    def _model_view():
        return envelope("ok", model=model_selector.get(), allowed=list(ALLOWED_MODELS),
                        providerMode=config.provider_mode)

    @app.get("/v1/model")
    def get_model():
        return _model_view()

    @app.put("/v1/model")
    async def put_model(request: Request):
        try:
            body = json.loads((await request.body()).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return error_response(400, "invalid_request", "body is not valid UTF-8 JSON")
        model = body.get("model") if isinstance(body, dict) else None
        try:
            model_selector.set(model)
        except UnknownModel as exc:
            return error_response(422, "unknown_model", str(exc))
        log_event("model_selected", model=model)
        return _model_view()

    @app.get("/v1/metrics/summary")
    def metrics_summary(request: Request):
        try:
            return metrics_mod.summary(request.query_params.get("since"))
        except ValueError as exc:
            return error_response(400, "invalid_request", str(exc))

    @app.get("/v1/metrics/calls")
    def metrics_calls(request: Request):
        raw = request.query_params.get("limit", "50")
        if not raw.isdigit():
            return error_response(400, "invalid_request", "limit must be a positive integer")
        return {"schemaVersion": 1, "calls": metrics_mod.recent(int(raw))}

    @app.post("/v1/metrics/ratings")
    async def metrics_rate(request: Request):
        try:
            body = json.loads((await request.body()).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return error_response(400, "invalid_request", "body is not valid UTF-8 JSON")
        if not isinstance(body, dict):
            return error_response(400, "invalid_request", "body must be an object")
        try:
            row = metrics_mod.rate(body.get("snapshotHash"), body.get("value"), body.get("note") or "")
        except ValueError as exc:
            return error_response(422, "invalid_rating", str(exc))
        return {"schemaVersion": 1, "status": "ok", "rating": row}

    from .analysis.api import register_analysis_routes   # POST /v1/analyze, /v1/analyze/apply
    register_analysis_routes(app, config, token, delivery)
    return app

