"""Structured logging without musical content (spec §6.3, §8).

Only whitelisted metadata keys are emitted. Pitches, events, banks, prompts,
model output and request bodies are dropped unless the opt-in developer flag
``dev_content`` is enabled, in which case they go under the ``devDetail`` key.
Credentials are never passed to the logger at all.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Mapping

LOGGER_NAME = "genesis_service"
log = logging.getLogger(LOGGER_NAME)

SAFE_KEYS = frozenset({
    "event", "jobId", "requestId", "instanceId", "kind", "status", "reason", "durationMs",
    "activeRevision", "controlRevision", "configRevision", "provider", "model", "attempt",
    "errorType", "httpStatus", "code", "candidateCount", "patchCount", "workers", "host",
    "port", "mode", "promptVersion", "served", "remainingMs",
    # .env loader (key NAMES only, e.g. "dotenv:ANTHROPIC_API_KEY") and host delivery
    "source", "slot", "gen", "transport", "symbols", "deliveryState", "paramCount",
})

_dev_content = False


def set_dev_content(enabled: bool) -> None:
    global _dev_content
    _dev_content = bool(enabled)


def dev_content_enabled() -> bool:
    return _dev_content


def log_event(event: str, level: int = logging.INFO, *, detail: Any = None, **fields: Any) -> None:
    rec: dict = {"event": event}
    for k, v in fields.items():
        if k in SAFE_KEYS and (v is None or isinstance(v, (str, int, float, bool))):
            rec[k] = v
    if detail is not None and _dev_content:
        rec["devDetail"] = detail
    log.log(level, event, extra={"genesis": rec})


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: Mapping[str, Any] = getattr(record, "genesis", None) or {"event": record.getMessage()}
        out = {"ts": round(record.created, 3), "level": record.levelname, **payload}
        return json.dumps(out, default=str, sort_keys=True)


def configure_logging(level: int = logging.INFO, dev_content: bool = False) -> None:
    set_dev_content(dev_content)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    log.handlers[:] = [handler]
    log.setLevel(level)
    log.propagate = False
