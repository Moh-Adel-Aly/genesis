"""Loopback HTTP routes for song analysis (same bearer token and host checks as /v1/jobs).

  POST /v1/analyze         {"path": "<absolute local file>", "seconds": 150 | 0 (whole),
                            "notes": true|false|null (auto), "groups": [...],
                            "tempo": bpm|null (use this tempo), "sections": true|false}
                           -> 200 {"schema", "analysis", "plan", "preset"}
  POST /v1/analyze/apply   {"slot": 1..4, "writes": [{"paramId": "setup.key", "value": 0.909}, ...]}
                           -> 200 {"status": "ok", "written": n}

The analyze route reads a file that already exists on this computer; there is no upload. One
analysis runs at a time (409 ``analysis_busy``). Logs carry only the event, status, error
type and duration: never the path, file name or musical results.

The apply route sends the writes through the GENESIS Bridge (op ``P``, immediately, not at
the bar line) to the device on that slot. Only the analysis parameters in
``mapping.APPLY_PARAM_IDS`` are accepted. It reuses the delivery's bridge connection when
the service runs with ``--delivery bridge``; otherwise it opens a short-lived one.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..config import MAX_BRIDGE_SLOTS, ServiceConfig
from ..logs import log_event
from . import features, mapping
from .cli import result_dict

MAX_ANALYZE_BODY = 4096


def _error(http: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"status": "error", "error": {"code": code, "message": message}},
                        status_code=http)


async def _json_body(request: Request, limit: int) -> Any:
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise ValueError("body too large")
        chunks.append(chunk)
    return json.loads(b"".join(chunks).decode("utf-8"))


def register_analysis_routes(app: FastAPI, config: ServiceConfig, token: str,
                             delivery: Optional[Any], *, transport_factory=None) -> None:
    busy = threading.Lock()

    def _bridge():
        """(transport, owned). Reuses the delivery's bridge transport when there is one."""
        tx = getattr(delivery, "_tx", None) if delivery is not None else None
        if tx is not None and getattr(tx, "name", "") == "bridge":
            return tx, False
        if transport_factory is not None:
            return transport_factory(), True
        from ..delivery import BridgeTransport
        return BridgeTransport(config.bridge_host, config.bridge_port, token), True

    @app.post("/v1/analyze")
    async def analyze_song(request: Request):
        try:
            body = await _json_body(request, MAX_ANALYZE_BODY)
        except (ValueError, UnicodeDecodeError, RecursionError):
            return _error(400, "invalid_request", "body must be a small JSON object")
        if not isinstance(body, dict) or not isinstance(body.get("path"), str):
            return _error(400, "invalid_request", "'path' (absolute local file path) is required")
        seconds = body.get("seconds", features.DEFAULT_MAX_SECONDS)
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not (seconds == 0 or features.MIN_SECONDS <= seconds <= 3600):
            return _error(400, "invalid_request",
                          f"'seconds' must be 0 (whole song) or {features.MIN_SECONDS:.0f}..3600")
        notes = body.get("notes")
        if notes is not None and not isinstance(notes, bool):
            return _error(400, "invalid_request", "'notes' must be true, false or null")
        tempo = body.get("tempo")
        if tempo is not None and (isinstance(tempo, bool) or not isinstance(tempo, (int, float))
                                  or not 40 <= tempo <= 250):
            return _error(400, "invalid_request", "'tempo' must be null or 40..250 bpm")
        want_sections = body.get("sections", True)
        if not isinstance(want_sections, bool):
            return _error(400, "invalid_request", "'sections' must be true or false")
        groups = body.get("groups")
        if groups is not None and (not isinstance(groups, list)
                                   or any(g not in mapping.GROUP_NAMES for g in groups)):
            return _error(400, "invalid_request", f"'groups' must be a list of {list(mapping.GROUP_NAMES)}")
        try:
            path = features.check_path(body["path"])
        except ValueError as exc:
            return _error(400, "invalid_path", str(exc))
        try:
            features.check_available()
        except features.AnalysisUnavailable as exc:
            return _error(503, "analysis_unavailable", str(exc))
        if not busy.acquire(blocking=False):
            return _error(409, "analysis_busy", "another analysis is running")
        t0 = time.perf_counter()
        try:
            from starlette.concurrency import run_in_threadpool
            use_notes = features.notes_available()[0] if notes is None else notes
            a = await run_in_threadpool(features.analyze, path, max_seconds=float(seconds) or None,
                                        notes=use_notes, sections=want_sections,
                                        tempo=float(tempo) if tempo is not None else None)
            result = result_dict(a, mapping.DEFAULT_GROUPS if groups is None else groups)
        except ValueError as exc:
            log_event("analysis_failed", status="invalid_audio",
                      durationMs=int(1000 * (time.perf_counter() - t0)))
            return _error(422, "invalid_audio", str(exc))
        except Exception as exc:   # never leak a traceback (paths) to the client
            log_event("analysis_failed", status="error", errorType=type(exc).__name__)
            return _error(500, "analysis_failed", f"analysis failed ({type(exc).__name__})")
        finally:
            busy.release()
        log_event("analysis_done", status="ok", durationMs=int(1000 * (time.perf_counter() - t0)))
        return JSONResponse(result)

    @app.post("/v1/analyze/apply")
    async def apply_song(request: Request):
        try:
            body = await _json_body(request, MAX_ANALYZE_BODY)
        except (ValueError, UnicodeDecodeError, RecursionError):
            return _error(400, "invalid_request", "body must be a small JSON object")
        if not isinstance(body, dict):
            return _error(400, "invalid_request", "body must be a JSON object")
        slot = body.get("slot")
        if isinstance(slot, bool) or not isinstance(slot, int) or not 1 <= slot <= MAX_BRIDGE_SLOTS:
            return _error(400, "invalid_request", f"'slot' must be 1..{MAX_BRIDGE_SLOTS}")
        raw = body.get("writes")
        if not isinstance(raw, list) or not all(isinstance(w, dict) for w in raw):
            return _error(400, "invalid_request", "'writes' must be a list of {paramId, value}")
        try:
            writes = mapping.check_writes([(w.get("paramId"), w.get("value")) for w in raw])
        except (TypeError, ValueError) as exc:
            return _error(400, "invalid_writes", str(exc))
        from ..delivery import BridgeRefused, TransportError
        from starlette.concurrency import run_in_threadpool
        tx, owned = _bridge()
        try:
            await run_in_threadpool(tx.send_params, slot, writes, False)
        except BridgeRefused as exc:
            log_event("analysis_apply_failed", slot=slot, code=str(exc)[:40])
            return _error(502, "bridge_refused", f"the GENESIS Bridge refused: {exc}")
        except TransportError:
            log_event("analysis_apply_failed", slot=slot, code="bridge_unavailable")
            return _error(503, "bridge_unavailable",
                          "cannot reach the GENESIS Bridge (is Bitwig open with the extension enabled?)")
        finally:
            if owned:
                tx.close()
        log_event("analysis_applied", slot=slot, paramCount=len(writes))
        return JSONResponse({"status": "ok", "written": len(writes)})
