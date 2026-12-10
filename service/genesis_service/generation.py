"""Adapter from the job coordinator to ``genesis_core.search.generate`` (spec §5.1).

This is the single seam between the service and the core engine. The core
modules (search, serialize, local_provider, validate) are imported lazily so
the service, its tests and /v1/health work before they exist; ``core_status``
reports whether they are importable.

Assumed core API (owned by the core package):
* ``search.generate(request_dict, active_snapshot, planner, reviewer, *, limits=search.Limits,
  cancel, clock)`` -> ``GenerationResult(status, snapshot, diagnostics)``.
* ``serialize.snapshot_from_dict`` / ``serialize.snapshot_to_dict``.
* ``local_provider.LocalPlanner`` / ``LocalReviewer``.
* ``validate.validate_request`` (optional extra request validation).
"""
from __future__ import annotations

import importlib
import time
from typing import Any, Callable, Dict, List, Mapping, Optional

from .config import ServiceConfig
from .jobs import CancelToken, GenerationOutcome, Generator
from . import metrics
from .logs import log_event

CORE_MODULES = ("search", "serialize", "local_provider", "validate")


def _core(name: str):
    return importlib.import_module(f"genesis_core.{name}")


def core_status() -> Dict[str, bool]:
    out = {}
    for m in CORE_MODULES:
        try:
            _core(m)
            out[m] = True
        except Exception:
            out[m] = False
    return out


def _fmt(e: Any) -> str:
    code, msg = getattr(e, "code", None), getattr(e, "message", None)
    return (f"{code}: {msg}" if code and msg else str(e))[:200]


def core_request_validator() -> Optional[Callable[[Mapping[str, Any]], List[str]]]:
    """Wrap ``genesis_core.validate.validate_request`` into ``request -> [errors]`` if available."""
    try:
        fn = getattr(_core("validate"), "validate_request")
    except Exception:
        return None

    def run(request: Mapping[str, Any]) -> List[str]:
        try:
            res = fn(request)
        except Exception as exc:  # validators may raise on invalid input
            return [str(exc)[:200] or type(exc).__name__]
        if res is None or res is True:
            return []
        if res is False:
            return ["invalid request"]
        if isinstance(res, (list, tuple)):
            return [_fmt(e) for e in res]
        errs = getattr(res, "errors", None)
        if errs is not None:
            return [_fmt(e) for e in errs]
        ok = getattr(res, "ok", None)
        return [] if ok in (None, True) else ["invalid request"]

    return run


def make_providers(config: ServiceConfig, deadline: float, cancel: CancelToken, client: Any = None,
                   model: Optional[str] = None):
    """Per-job planner/reviewer (AI providers carry the job's deadline, cancel token and the
    model chosen when the job started)."""
    if config.provider_mode == "anthropic":
        from .providers.anthropic_provider import AnthropicPlanner, AnthropicReviewer
        kw = dict(model=model or config.anthropic_model, call_timeout_s=config.provider_timeout_s,
                  deadline=deadline, cancel=cancel)
        return AnthropicPlanner(client, **kw), AnthropicReviewer(client, **kw)
    lp = _core("local_provider")
    return lp.LocalPlanner(), lp.LocalReviewer()


def make_core_generator(config: ServiceConfig, client_factory: Optional[Callable[[], Any]] = None,
                        model_selector: Any = None) -> Generator:
    """``model_selector.get()`` (settings.ModelSelector) is read once per job at its start, so a
    runtime model switch applies to the next job, never to one in flight."""
    shared_client: Dict[str, Any] = {}

    def client() -> Any:
        if config.provider_mode != "anthropic":
            return None
        if "c" not in shared_client:
            if client_factory is not None:
                shared_client["c"] = client_factory()
            else:
                import anthropic
                shared_client["c"] = anthropic.Anthropic(max_retries=0)
        return shared_client["c"]

    def generate(request: Mapping[str, Any], cancel: CancelToken, deadline: float) -> GenerationOutcome:
        search, serialize = _core("search"), _core("serialize")
        raw_active = request.get("activeSnapshot")
        if not isinstance(raw_active, Mapping):
            # The service keeps no snapshot cache: the adapter must send the active snapshot.
            return GenerationOutcome(status="error", error="invalid_request")
        try:
            active = serialize.snapshot_from_dict(raw_active)
        except Exception:
            return GenerationOutcome(status="error", error="invalid_request")
        model = model_selector.get() if model_selector is not None else config.anthropic_model
        if config.provider_mode == "anthropic":
            ctx = metrics.context()
            metrics.set_context(ctx["jobId"], ctx["requestId"], ctx["action"], model)
        planner, reviewer = make_providers(config, deadline, cancel, client(), model=model)
        remaining = max(0.0, deadline - time.monotonic())
        if config.provider_mode == "anthropic":
            # The AI provider enforces the 10 s per-call timeout and its single bounded retry
            # itself (deadline-aware), so search must not add a second retry layer.
            limits = search.Limits(deadline_s=remaining, provider_retries=0,
                                   provider_timeout_s=2 * config.provider_timeout_s + 1.0)
        else:
            limits = search.Limits(deadline_s=remaining, provider_timeout_s=config.provider_timeout_s)
        result = search.generate(request, active, planner, reviewer, limits=limits, cancel=cancel,
                                 clock=time.monotonic)
        status = getattr(result, "status", "error")
        status = str(getattr(status, "value", status))
        diagnostics = getattr(result, "diagnostics", None)
        diagnostics = diagnostics if isinstance(diagnostics, Mapping) else {}
        plan_diag = diagnostics.get("planner") if isinstance(diagnostics.get("planner"), Mapping) else {}
        provider = str(plan_diag.get("provider") or getattr(planner, "name", ""))
        is_ai = bool(plan_diag.get("isAi", getattr(planner, "is_ai", False)))
        snap = getattr(result, "snapshot", None)
        selected = diagnostics.get("selected") if isinstance(diagnostics.get("selected"), Mapping) else {}
        report = selected.get("report") if isinstance(selected.get("report"), Mapping) else {}
        ctx = metrics.context()
        metrics.record_job(job_id=ctx["jobId"], action=ctx["action"] or str(request.get("kind") or ""),
                           model=model if config.provider_mode == "anthropic" else "local", status=status,
                           fitness=report.get("total"), approved=status == "ready" and snap is not None)
        if status == "ready" and snap is not None:
            return GenerationOutcome(status="ready", snapshot=serialize.snapshot_to_dict(snap),
                                     diagnostics=diagnostics, provider=provider, is_ai=is_ai)
        if status in ("no_match", "canceled"):
            return GenerationOutcome(status=status, diagnostics=diagnostics, provider=provider, is_ai=is_ai)
        code = error_code(str(diagnostics.get("error", "")))
        log_event("generation_error", code=code)
        return GenerationOutcome(status="error", error=code, diagnostics=diagnostics,
                                 provider=provider, is_ai=is_ai)

    return generate


def error_code(diag_error: str) -> str:
    """Map a private search diagnostic to a public job_status error code (no content leaks)."""
    e = diag_error.lower()
    if e.startswith("invalid_request"):
        return "invalid_request"
    if "deadline" in e:
        return "timeout"
    if e.startswith(("planner", "reviewer", "invalid_recipe")):
        return "provider_error"
    return "internal"
