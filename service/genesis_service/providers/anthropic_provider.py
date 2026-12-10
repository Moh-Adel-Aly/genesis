"""Anthropic (Claude) planner and reviewer (spec §5, §6.4).

SDK usage (checked against installed ``anthropic`` 2.19.0 source):
``client.with_options(timeout=..., max_retries=0).beta.messages.create(
    model=..., max_tokens=..., system=[...], messages=[...],
    output_config={"effort": ..., "format": {"type": "json_schema", "schema": ...}},
    betas=["server-side-fallback-2026-07-01"], fallbacks="default")``
Structured outputs constrain the response to our JSON schema; we still parse
and validate everything locally (schemas cannot express ranges, and model
output is untrusted). ``fallbacks="default"`` asks the API to re-run a request
declined for policy reasons on its default fallback model; disable with
``use_fallbacks=False``. Per-model policy (genesis_service.models): only
claude-opus-5-5 / claude-sonnet-5-5 / claude-haiku-5-5; never ``thinking``,
``budget_tokens``, sampling parameters or a forced ``tool_choice``; explicit
``output_config.effort``; server-side fallback only for models that have it
(not Haiku 5.5: a refusal there fails the job). Every call attempt is recorded
in genesis_service.metrics (when enabled) - prompt as hash + length only.

What the provider sees: a compact, whitelisted request summary (genre, custom
genre as escaped data, key/scale/length, masks, locks, ranges, live controls,
variation) and, for review, the candidates' compact summaries. Never audio,
file paths, credentials, the pitch bank, the active snapshot or the project.

Timeouts: each call is capped at ``call_timeout_s`` (10 s) and at the time left
before the job deadline; one bounded retry (timeouts, connection errors, 429,
5xx, malformed or invalid output) if the deadline still allows it. SDK-level
retries are disabled so the budget is ours. Cancellation is checked before each
attempt and after each response; a late response after cancel is discarded.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from genesis_core.providers import CandidateSummary, Issue, Patch, ProviderError, Recipe, Review

from .. import metrics
from ..config import DEFAULT_MODEL, PROVIDER_CALL_TIMEOUT_S
from ..logs import log_event
from ..models import MODELS, UnknownModel, check_model
from .fields import (
    LANES, FieldContext, FieldError, allowed_field_ids, coerce_kind, context_from_request,
    describe_field, validate_point, validate_recipe_entry,
)

try:  # the SDK is an optional dependency (service extra)
    import anthropic as _anthropic
except ImportError:  # pragma: no cover - exercised only without the SDK
    _anthropic = None

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
PLANNER_PROMPT_VERSION = "planner.v1"
REVIEWER_PROMPT_VERSION = "reviewer.v1"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

MAX_TEXT = 200
MAX_RATIONALE = 500
MAX_REASON = 300
MAX_ISSUES = 16
MAX_PATCHES = 8
MAX_CANDIDATE_JSON = 48 * 1024


def load_prompt(version: str) -> str:
    return (PROMPT_DIR / f"{version}.md").read_text(encoding="utf-8")


class OutputError(Exception):
    """Model output failed parsing or validation (retryable once)."""


# --- data minimisation ---------------------------------------------------------
_CTRL = re.compile(r"\s+")


def sanitize_text(value: Any, limit: int = MAX_TEXT) -> str:
    if not isinstance(value, str):
        return ""
    s = "".join(ch if unicodedata.category(ch)[0] != "C" else " " for ch in value)
    return _CTRL.sub(" ", s).strip()[:limit]


def _plain(value: Any, depth: int = 0) -> Any:
    """Copy JSON-primitive structures only (bounded depth/size); drop everything else."""
    if depth > 4:
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return sanitize_text(value, 64)
    if isinstance(value, (list, tuple)):
        return [_plain(v, depth + 1) for v in list(value)[:64]]
    if isinstance(value, Mapping):
        return {str(k)[:32]: _plain(v, depth + 1) for k, v in list(value.items())[:32]}
    return None


def compact_request_summary(request: Mapping[str, Any]) -> Dict[str, Any]:
    """Whitelist of what a provider may see about a request."""
    s = request.get("settings") if isinstance(request.get("settings"), Mapping) else {}
    kind = request.get("kind")
    kind = getattr(kind, "value", kind)
    constraints = {
        "root": _plain(s.get("root")), "scale": _plain(s.get("scale")),
        "phraseBars": _plain(s.get("phraseBars")), "pitchMask": _plain(s.get("pitchMask")),
        "restMasks": _plain(s.get("restMasks")), "locks": _plain(request.get("locks") or []),
    }
    for key in ("ranges", "laneRanges", "padVoiceLimit", "chromaticTension", "channels"):
        if key in request:
            constraints[key] = _plain(request[key])
    return {
        "kind": str(kind),
        "genre": sanitize_text(s.get("genre"), 64),
        "customGenre": sanitize_text(s.get("customGenre"), MAX_TEXT),
        "variation": _plain(s.get("variation")),
        "effectiveControls": _plain(request.get("effectiveControls") or {}),
        "constraints": constraints,
    }


def _json_block(tag: str, payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=True)
    # Make it impossible for data to close the tag or open a new one.
    raw = raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f"<{tag}>\n{raw}\n</{tag}>"


def _parse_value_json(raw: Any) -> Any:
    if not isinstance(raw, str) or len(raw) > 4096:
        raise OutputError("valueJson must be a short string")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise OutputError("valueJson is not valid JSON") from exc


# --- schemas ---------------------------------------------------------------------
def planner_schema(allowed: Sequence[str]) -> Dict[str, Any]:
    return {
        "type": "object", "additionalProperties": False, "required": ["fields", "rationale"],
        "properties": {
            "fields": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["fieldId", "mode", "valueJson"],
                "properties": {
                    "fieldId": {"type": "string", "enum": list(allowed)},
                    "mode": {"type": "string", "enum": ["fixed", "range", "choices"]},
                    "valueJson": {"type": "string"},
                }}},
            "rationale": {"type": "string"},
        },
    }


def reviewer_schema(ids: Sequence[str], allowed: Sequence[str]) -> Dict[str, Any]:
    cid = {"type": "string", "enum": list(ids)}
    patch_props: Dict[str, Any] = {"candidateId": cid, "valueJson": {"type": "string"},
                                   "fieldId": {"type": "string", "enum": list(allowed)} if allowed
                                   else {"type": "string"}}
    return {
        "type": "object", "additionalProperties": False,
        "required": ["rankedCandidateIds", "issues", "patches", "rationale"],
        "properties": {
            "rankedCandidateIds": {"type": "array", "items": cid},
            "issues": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["candidateId", "lane", "tick", "reason"],
                "properties": {
                    "candidateId": cid,
                    "lane": {"anyOf": [{"type": "string", "enum": list(LANES)}, {"type": "null"}]},
                    "tick": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                    "reason": {"type": "string"},
                }}},
            "patches": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["candidateId", "fieldId", "valueJson"], "properties": patch_props}},
            "rationale": {"type": "string"},
        },
    }


# --- error classification --------------------------------------------------------
def _exc_classes(*names: str) -> tuple:
    if _anthropic is None:
        return ()
    return tuple(getattr(_anthropic, n) for n in names if hasattr(_anthropic, n))


_FATAL = _exc_classes("AuthenticationError", "PermissionDeniedError", "BadRequestError",
                      "NotFoundError", "UnprocessableEntityError")
_RETRYABLE = _exc_classes("APITimeoutError", "APIConnectionError", "RateLimitError",
                          "InternalServerError")
_STATUS = _exc_classes("APIStatusError")
_AUTH = _exc_classes("AuthenticationError")

# Called (no arguments) when the provider rejects the credentials (401). Registered by
# __main__ (credentials.mark_active_key_invalid); hooks must not raise or prompt.
AUTH_FAILURE_HOOKS: List[Callable[[], Any]] = []


def _auth_failed() -> None:
    for hook in list(AUTH_FAILURE_HOOKS):
        try:
            hook()
        except Exception:
            pass


class _AnthropicBase:
    is_ai = True

    def __init__(self, client: Any = None, *, model: str = DEFAULT_MODEL,
                 call_timeout_s: float = PROVIDER_CALL_TIMEOUT_S, deadline: Optional[float] = None,
                 cancel: Any = None, clock: Callable[[], float] = time.monotonic,
                 max_attempts: int = 2, min_call_s: float = 1.0, use_fallbacks: bool = True,
                 effort: str = "low", max_tokens: int = 8000):
        if client is None:
            if _anthropic is None:
                raise ProviderError("anthropic SDK not installed")
            # Credentials come only from env / the SDK's own resolution; never passed or logged here.
            client = _anthropic.Anthropic(max_retries=0)
        self._client = client
        try:
            check_model(model)
        except UnknownModel as exc:
            raise ProviderError(str(exc)) from None
        use_fallbacks = use_fallbacks and MODELS[model].server_fallback
        self.model = model
        self.name = f"anthropic:{model}"
        self._call_timeout = float(call_timeout_s)
        self._deadline = deadline
        self._cancel = cancel
        self._clock = clock
        self._max_attempts = max(1, min(int(max_attempts), 2))   # one bounded retry at most
        self._min_call_s = min_call_s
        self._use_fallbacks = use_fallbacks
        self._effort = effort
        self._max_tokens = max_tokens

    @staticmethod
    def _is_cancelled(cancel: Any) -> bool:
        if cancel is None:
            return False
        if hasattr(cancel, "is_set"):
            return bool(cancel.is_set())
        if callable(cancel):
            return bool(cancel())
        return bool(cancel)

    def _create(self, timeout: float, system: str, user: str, schema: Mapping[str, Any]) -> Any:
        kwargs: Dict[str, Any] = dict(
            model=self.model, max_tokens=self._max_tokens,
            system=[{"type": "text", "text": system}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": self._effort, "format": {"type": "json_schema", "schema": schema}},
        )
        if self._use_fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return self._client.with_options(timeout=timeout, max_retries=0).beta.messages.create(**kwargs)

    @staticmethod
    def _extract_json(resp: Any) -> Dict[str, Any]:
        stop = getattr(resp, "stop_reason", None)
        if stop == "refusal":
            raise OutputError("refusal")
        if stop == "max_tokens":
            raise OutputError("truncated")
        texts = [getattr(b, "text", "") for b in (getattr(resp, "content", None) or [])
                 if getattr(b, "type", None) == "text"]
        raw = "".join(texts).strip()
        if not raw:
            raise OutputError("empty output")
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise OutputError("malformed JSON") from exc
        if not isinstance(data, dict):
            raise OutputError("output is not an object")
        return data

    def _call(self, prompt_version: str, system: str, user: str, schema: Mapping[str, Any],
              validate: Callable[[Dict[str, Any]], Any], deadline: Optional[float], cancel: Any) -> Any:
        last = "no attempt"
        for attempt in range(1, self._max_attempts + 1):
            if self._is_cancelled(cancel):
                raise ProviderError("canceled")
            timeout = self._call_timeout
            if deadline is not None:
                timeout = min(timeout, deadline - self._clock())
            if timeout < self._min_call_s:
                raise ProviderError(f"deadline exhausted ({last})")
            t0 = self._clock()
            role = "planner" if prompt_version.startswith("planner") else "reviewer"
            fp = metrics.prompt_fingerprint(system, user) if metrics.enabled() else None

            def rec(outcome, resp=None, exc=None, validation=None, reason=""):
                metrics.record_call(role=role, model=self.model, resp=resp,
                                    latency_ms=int((self._clock() - t0) * 1000), outcome=outcome,
                                    error_class=type(exc).__name__ if exc is not None else "",
                                    validation=validation, validation_reason=reason, prompt=fp,
                                    attempt=attempt)
            try:
                resp = self._create(timeout, system, user, schema)
            except _FATAL as exc:
                rec("api_error", exc=exc)
                if (_AUTH and isinstance(exc, _AUTH)) or getattr(exc, "status_code", 0) == 401:
                    _auth_failed()
                log_event("provider_call_failed", provider=self.name, attempt=attempt,
                          errorType=type(exc).__name__, promptVersion=prompt_version)
                raise ProviderError(f"provider rejected call: {type(exc).__name__}") from None
            except _RETRYABLE + (TimeoutError, ConnectionError) as exc:
                rec("timeout" if "Timeout" in type(exc).__name__ else "api_error", exc=exc)
                last = type(exc).__name__
                log_event("provider_call_retryable", provider=self.name, attempt=attempt,
                          errorType=last, promptVersion=prompt_version)
                continue
            except _STATUS as exc:
                rec("api_error", exc=exc)
                last = type(exc).__name__
                status = getattr(exc, "status_code", 0) or 0
                if status == 401:
                    _auth_failed()
                log_event("provider_call_failed", provider=self.name, attempt=attempt,
                          errorType=last, httpStatus=status, promptVersion=prompt_version)
                if status >= 500:
                    continue
                raise ProviderError(f"provider error: {last}") from None
            if self._is_cancelled(cancel):
                rec("ok", resp=resp, validation="discarded", reason="canceled")
                raise ProviderError("canceled")      # late response discarded
            if deadline is not None and self._clock() > deadline:
                rec("timeout", resp=resp, validation="discarded", reason="deadline_exceeded")
                raise ProviderError("deadline exceeded")
            try:
                result = validate(self._extract_json(resp))
            except (OutputError, FieldError) as exc:
                refusal = str(exc) == "refusal"
                rec("refusal" if refusal else "invalid_output", resp=resp, validation="fail",
                    reason=str(exc)[:80])
                last = f"invalid output: {exc}"
                log_event("provider_output_rejected", provider=self.name, attempt=attempt,
                          reason=str(exc)[:120], promptVersion=prompt_version)
                if str(exc) == "refusal":
                    raise ProviderError("model declined the request") from None
                continue
            rec("ok", resp=resp, validation="pass")
            log_event("provider_call_ok", provider=self.name, attempt=attempt,
                      promptVersion=prompt_version, served=str(getattr(resp, "model", "")),
                      durationMs=int((self._clock() - t0) * 1000))
            return result
        raise ProviderError(f"provider failed after {self._max_attempts} attempt(s): {last}")


class AnthropicPlanner(_AnthropicBase):
    prompt_version = PLANNER_PROMPT_VERSION

    def plan(self, request: Mapping[str, Any], allowed_fields: Sequence[str],
             limits: Mapping[str, Any]) -> Recipe:
        try:
            kind = coerce_kind(request.get("kind"))
        except FieldError as exc:
            raise ProviderError(str(exc)) from None
        locks = request.get("locks") or ()
        allowed = allowed_field_ids(kind, allowed_fields, locks if isinstance(locks, (list, tuple)) else ())
        if not allowed:
            raise ProviderError("no mutable fields allowed for this request")
        ctx = context_from_request(request)
        limits = limits or {}
        deadline = limits.get("deadline", self._deadline)
        cancel = limits.get("cancel", self._cancel)
        payload = {
            "request": compact_request_summary(request),
            "allowedFields": list(allowed),
            "fieldRules": {f: describe_field(f, ctx) for f in allowed},
            "limits": {k: v for k, v in limits.items()
                       if k in ("initialCandidates", "maxCandidates", "maxRounds",
                                "initial_candidates", "max_candidates", "max_rounds")
                       and isinstance(v, int)},
        }
        user = _json_block("request_data", payload)

        def validate(data: Dict[str, Any]) -> Recipe:
            return self._validate(data, kind, allowed, ctx)

        return self._call(self.prompt_version, load_prompt(self.prompt_version), user,
                          planner_schema(allowed), validate, deadline, cancel)

    def _validate(self, data: Dict[str, Any], kind, allowed: Sequence[str], ctx: FieldContext) -> Recipe:
        entries = data.get("fields")
        if not isinstance(entries, list) or len(entries) > len(allowed):
            raise OutputError("fields must be a bounded list")
        fields: Dict[str, Any] = {}
        for e in entries:
            if not isinstance(e, Mapping):
                raise OutputError("field entry must be an object")
            fid = e.get("fieldId")
            if fid not in allowed:
                raise OutputError("field not allowed")
            if fid in fields:
                raise OutputError("duplicate field")
            fields[fid] = validate_recipe_entry(fid, e.get("mode"), _parse_value_json(e.get("valueJson")), ctx)
        rationale = data.get("rationale", "")
        if not isinstance(rationale, str):
            raise OutputError("rationale must be a string")
        return Recipe(kind=kind, fields=fields, provider=self.name, is_ai=True,
                      rationale=sanitize_text(rationale, MAX_RATIONALE))


class AnthropicReviewer(_AnthropicBase):
    prompt_version = REVIEWER_PROMPT_VERSION

    def review(self, request: Mapping[str, Any], candidates: Sequence[CandidateSummary],
               metrics_doc: Mapping[str, str]) -> Review:
        if not candidates:
            raise ProviderError("no candidates to review")
        try:
            kind = coerce_kind(request.get("kind"))
        except FieldError as exc:
            raise ProviderError(str(exc)) from None
        locks = request.get("locks") or ()
        allowed = allowed_field_ids(kind, None, locks if isinstance(locks, (list, tuple)) else ())
        ctx = context_from_request(request)
        ids = [str(c.candidate_id) for c in candidates]
        if len(set(ids)) != len(ids):
            raise ProviderError("duplicate candidate ids")
        payload = {
            "request": compact_request_summary(request),
            "candidates": self._candidate_payload(candidates),
            "metricsDoc": {str(k)[:64]: sanitize_text(v, 200) for k, v in list((metrics_doc or {}).items())[:32]},
            "allowedFields": list(allowed),
            "fieldRules": {f: describe_field(f, ctx) for f in allowed},
        }
        user = _json_block("review_data", payload)

        def validate(data: Dict[str, Any]) -> Review:
            return self._validate(data, ids, allowed, ctx)

        return self._call(self.prompt_version, load_prompt(self.prompt_version), user,
                          reviewer_schema(ids, allowed), validate, self._deadline, self._cancel)

    @staticmethod
    def _candidate_payload(candidates: Sequence[CandidateSummary]) -> List[Dict[str, Any]]:
        def build(drop_events: bool) -> List[Dict[str, Any]]:
            out = []
            for c in candidates:
                lanes = _plain(c.lane_summaries) or {}
                if drop_events and isinstance(lanes, dict):
                    lanes = {k: ({kk: vv for kk, vv in v.items() if "event" not in kk.lower()}
                                 if isinstance(v, dict) else v) for k, v in lanes.items()}
                out.append({"candidateId": str(c.candidate_id), "score": _plain(c.score),
                            "metrics": _plain(c.metrics), "lanes": lanes})
            return out
        full = build(False)
        if len(json.dumps(full)) <= MAX_CANDIDATE_JSON:
            return full
        return build(True)

    def _validate(self, data: Dict[str, Any], ids: Sequence[str], allowed: Sequence[str],
                  ctx: FieldContext) -> Review:
        idset = set(ids)
        ranked = data.get("rankedCandidateIds")
        if not isinstance(ranked, list) or not ranked:
            raise OutputError("empty ranking")
        if any(not isinstance(r, str) or r not in idset for r in ranked):
            raise OutputError("ranking references unknown candidate")
        if len(set(ranked)) != len(ranked):
            raise OutputError("duplicate ids in ranking")
        max_tick = ctx.phrase_bars * 3840
        issues = []
        raw_issues = data.get("issues", [])
        if not isinstance(raw_issues, list):
            raise OutputError("issues must be a list")
        for it in raw_issues[:MAX_ISSUES]:
            if not isinstance(it, Mapping) or it.get("candidateId") not in idset:
                raise OutputError("issue references unknown candidate")
            lane = it.get("lane")
            if lane is not None and lane not in LANES:
                raise OutputError("issue lane invalid")
            tick = it.get("tick")
            if tick is not None and (isinstance(tick, bool) or not isinstance(tick, int)
                                     or not 0 <= tick < max_tick):
                raise OutputError("issue tick invalid")
            issues.append(Issue(candidate_id=it["candidateId"], lane=lane, tick=tick,
                                reason=sanitize_text(it.get("reason"), MAX_REASON)))
        raw_patches = data.get("patches", [])
        if not isinstance(raw_patches, list) or len(raw_patches) > MAX_PATCHES:
            raise OutputError("patches must be a list of at most 8")
        patches = []
        for p in raw_patches:
            if not isinstance(p, Mapping) or p.get("candidateId") not in idset:
                raise OutputError("patch references unknown candidate")
            fid = p.get("fieldId")
            if fid not in allowed:
                raise OutputError("patch field not allowed")
            value = validate_point(fid, _parse_value_json(p.get("valueJson")), ctx)
            patches.append(Patch(candidate_id=p["candidateId"], field_id=fid, value=value))
        rationale = data.get("rationale", "")
        if not isinstance(rationale, str):
            raise OutputError("rationale must be a string")
        return Review(ranked_candidate_ids=tuple(ranked), issues=tuple(issues), patches=tuple(patches),
                      rationale=sanitize_text(rationale, MAX_RATIONALE), provider=self.name, is_ai=True)
