"""Per-model call metrics and listening ratings (T25 support).

Files under ``<data dir>/metrics/`` (``%LOCALAPPDATA%\\GENESIS\\metrics``):

* ``calls.jsonl`` - one ``{"type": "call"}`` row per provider call attempt (model
  requested and served, latency, token usage, estimated cost, stop reason,
  outcome, local validation result, prompt SHA-256 + length - never the prompt)
  and one ``{"type": "job"}`` row per finished generation (local fitness score of
  the selected candidate, approved yes/no). Rows are joined by ``jobId``.
* ``committed.jsonl`` - one row per snapshot committed on the device (snapshot
  hash, model, job id).
* ``ratings.jsonl`` - user ratings (+1 / -1, note <= 200 chars) of committed snapshots.

Every file rotates at 10 MB (``calls.jsonl`` -> ``calls.1.jsonl`` ... ``.5``).
Recording is OFF until :func:`enable` is called (the service entry points do;
tests use a temporary data dir), so importing never writes anything. No API key,
prompt text or musical content is ever written.

Launcher API: ``summary(since=None)``, ``recent(limit)``, ``rate(snapshot_hash, value, note)``.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from . import settings
from .models import MODELS, cost_usd

ROTATE_BYTES = 10 * 1024 * 1024
KEEP_ROTATED = 5
MAX_NOTE = 200
CALLS, COMMITTED, RATINGS = "calls", "committed", "ratings"
OUTCOMES = ("ok", "invalid_output", "refusal", "timeout", "api_error")

_lock = threading.Lock()
_enabled = False
_ctx = threading.local()


def enable(on: bool = True) -> None:
    global _enabled
    _enabled = bool(on)


def enabled() -> bool:
    return _enabled


def metrics_dir() -> Path:
    return settings.data_dir() / "metrics"


# -- job context (set by the job coordinator's worker thread) --------------------------------
def set_context(job_id: Optional[str], request_id: Optional[str] = None, action: Optional[str] = None,
                model: Optional[str] = None) -> None:
    _ctx.job_id, _ctx.request_id, _ctx.action, _ctx.model = job_id, request_id, action, model


def context() -> Dict[str, Optional[str]]:
    return {"jobId": getattr(_ctx, "job_id", None), "requestId": getattr(_ctx, "request_id", None),
            "action": getattr(_ctx, "action", None), "model": getattr(_ctx, "model", None)}


def clear_context() -> None:
    set_context(None)


# -- writing ---------------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _path(name: str, n: int = 0) -> Path:
    return metrics_dir() / (f"{name}.jsonl" if n == 0 else f"{name}.{n}.jsonl")


def _rotate_locked(name: str) -> None:
    p = _path(name)
    try:
        if p.stat().st_size < ROTATE_BYTES:
            return
    except OSError:
        return
    for n in range(KEEP_ROTATED, 0, -1):
        src = _path(name, n - 1)
        if src.exists():
            dst = _path(name, n)
            if dst.exists():
                dst.unlink()
            src.rename(dst)


def append(name: str, row: Mapping[str, Any], *, force: bool = False) -> bool:
    if not (_enabled or force):
        return False
    line = json.dumps(dict(row), sort_keys=True, separators=(",", ":"), default=str) + "\n"
    with _lock:
        metrics_dir().mkdir(parents=True, exist_ok=True)
        _rotate_locked(name)
        with open(_path(name), "a", encoding="utf-8") as f:
            f.write(line)
    return True


def prompt_fingerprint(*parts: str) -> Dict[str, Any]:
    text = "\n".join(p or "" for p in parts)
    return {"promptSha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "promptChars": len(text)}


def _usage(resp: Any) -> Dict[str, int]:
    u = getattr(resp, "usage", None)

    def g(k):
        v = getattr(u, k, None) if u is not None else None
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0

    return {"inputTokens": g("input_tokens"), "outputTokens": g("output_tokens"),
            "cacheReadTokens": g("cache_read_input_tokens"),
            "cacheCreationTokens": g("cache_creation_input_tokens")}


def record_call(*, role: str, model: str, resp: Any = None, latency_ms: int, outcome: str,
                error_class: str = "", validation: Optional[str] = None, validation_reason: str = "",
                prompt: Optional[Dict[str, Any]] = None, attempt: int = 1) -> Optional[Dict[str, Any]]:
    if not _enabled:
        return None
    usage = _usage(resp) if resp is not None else _usage(None)
    row: Dict[str, Any] = {"type": "call", "ts": _now(), **context(), "role": role, "model": model,
                           "servedModel": str(getattr(resp, "model", "") or "") or None,
                           "latencyMs": int(latency_ms), **usage,
                           "stopReason": getattr(resp, "stop_reason", None) if resp is not None else None,
                           "outcome": outcome if outcome in OUTCOMES else "api_error",
                           "errorClass": error_class or None, "validation": validation,
                           "validationReason": (validation_reason or None), "attempt": attempt}
    row["model"] = model
    if model in MODELS:
        c = cost_usd(model, usage["inputTokens"], usage["outputTokens"], usage["cacheReadTokens"],
                     usage["cacheCreationTokens"])
        row["costUsd"], row["costNotes"] = c["usd"], c["estimated"] or None
    if prompt:
        row.update(prompt)
    append(CALLS, row)
    return row


def record_job(*, job_id: Optional[str], action: Optional[str], model: Optional[str], status: str,
               fitness: Optional[float], approved: bool) -> None:
    if fitness is not None and not (isinstance(fitness, (int, float)) and math.isfinite(fitness)):
        fitness = None
    append(CALLS, {"type": "job", "ts": _now(), "jobId": job_id, "action": action, "model": model,
                   "status": status, "fitnessScore": fitness, "approved": bool(approved)})


def snapshot_hash(snapshot: Mapping[str, Any]) -> str:
    raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def record_commit(*, job_id: str, model: Optional[str], snap_hash: str, action: Optional[str] = None) -> None:
    append(COMMITTED, {"ts": _now(), "jobId": job_id, "model": model, "snapshotHash": snap_hash,
                       "action": action})


class RatingError(ValueError):
    pass


def rate(snapshot_hash_value: str, value: int, note: str = "") -> Dict[str, Any]:
    """Attach a listening rating (+1 / -1, optional note) to a committed snapshot."""
    if value not in (1, -1) or isinstance(value, bool):
        raise RatingError("value must be +1 or -1")
    if not isinstance(note, str) or len(note) > MAX_NOTE:
        raise RatingError(f"note must be a string of at most {MAX_NOTE} characters")
    if not any(r.get("snapshotHash") == snapshot_hash_value for r in _rows(COMMITTED)):
        raise RatingError("unknown snapshot (only committed snapshots can be rated)")
    row = {"ts": _now(), "snapshotHash": snapshot_hash_value, "value": value, "note": note or None}
    append(RATINGS, row, force=True)
    return row


# -- reading ---------------------------------------------------------------------------------
def _rows(name: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for n in range(KEEP_ROTATED, -1, -1):     # oldest first
        p = _path(name, n)
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(obj, dict):
                        out.append(obj)
        except OSError:
            continue
    return out


def _since_ok(row: Mapping[str, Any], since: Optional[str]) -> bool:
    return since is None or str(row.get("ts", "")) >= since


def _norm_since(since: Any) -> Optional[str]:
    if since in (None, ""):
        return None
    if isinstance(since, (int, float)):
        return datetime.fromtimestamp(float(since), timezone.utc).isoformat(timespec="milliseconds")
    try:
        dt = datetime.fromisoformat(str(since).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("since must be an ISO-8601 timestamp or epoch seconds") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def _pct(values: List[float], q: float) -> Optional[float]:
    if not values:
        return None
    v = sorted(values)
    k = max(0, min(len(v) - 1, math.ceil(q * len(v)) - 1))   # nearest-rank
    return v[k]


def recent(limit: int = 50) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit), 1000))
    rows = _rows(CALLS)
    jobs = {r.get("jobId"): r for r in rows if r.get("type") == "job"}
    committed = {r.get("jobId") for r in _rows(COMMITTED)}
    calls = [r for r in rows if r.get("type") == "call"][-limit:]
    out = []
    for r in reversed(calls):
        j = jobs.get(r.get("jobId"), {})
        out.append({**r, "fitnessScore": j.get("fitnessScore"), "approved": j.get("approved"),
                    "committed": r.get("jobId") in committed})
    return out


def summary(since: Any = None) -> Dict[str, Any]:
    s = _norm_since(since)
    rows = [r for r in _rows(CALLS) if _since_ok(r, s)]
    commits = [r for r in _rows(COMMITTED) if _since_ok(r, s)]
    ratings = [r for r in _rows(RATINGS) if _since_ok(r, s)]
    model_of_hash = {r.get("snapshotHash"): r.get("model") for r in _rows(COMMITTED)}
    per: Dict[str, Dict[str, Any]] = {}

    def bucket(m):
        return per.setdefault(m or "unknown", {"calls": 0, "ok": 0, "failures": {}, "lat": [], "in": [], "out": [],
                                               "cost": 0.0, "fit": [], "jobs": 0, "approved": 0,
                                               "committed": 0, "ratings": []})

    for r in rows:
        b = bucket(r.get("model"))
        if r.get("type") == "call":
            b["calls"] += 1
            good = r.get("outcome") == "ok" and r.get("validation") == "pass"
            if good:
                b["ok"] += 1
            else:
                key = r.get("outcome") or "api_error"
                if r.get("outcome") == "ok":
                    key = "validation_failed"
                if r.get("errorClass"):
                    key += ":" + str(r["errorClass"])
                b["failures"][key] = b["failures"].get(key, 0) + 1
            b["lat"].append(float(r.get("latencyMs") or 0))
            b["in"].append(int(r.get("inputTokens") or 0))
            b["out"].append(int(r.get("outputTokens") or 0))
            b["cost"] += float(r.get("costUsd") or 0.0)
        elif r.get("type") == "job":
            b["jobs"] += 1
            if r.get("approved"):
                b["approved"] += 1
            if isinstance(r.get("fitnessScore"), (int, float)):
                b["fit"].append(float(r["fitnessScore"]))
    for c in commits:
        bucket(c.get("model"))["committed"] += 1
    for r in ratings:
        bucket(model_of_hash.get(r.get("snapshotHash")))["ratings"].append(int(r.get("value") or 0))

    def avg(x):
        return round(sum(x) / len(x), 4) if x else None

    out = {}
    for m, b in per.items():
        out[m] = {"calls": b["calls"], "successRate": round(b["ok"] / b["calls"], 4) if b["calls"] else None,
                  "failures": b["failures"], "latencyMsP50": _pct(b["lat"], 0.50),
                  "latencyMsP95": _pct(b["lat"], 0.95), "avgInputTokens": avg(b["in"]),
                  "avgOutputTokens": avg(b["out"]), "totalCostUsd": round(b["cost"], 6),
                  "avgFitnessScore": avg(b["fit"]), "jobs": b["jobs"],
                  "approvalRate": round(b["approved"] / b["jobs"], 4) if b["jobs"] else None,
                  "committed": b["committed"], "avgRating": avg(b["ratings"]), "ratings": len(b["ratings"])}
    return {"schemaVersion": 1, "since": s, "models": out,
            "priceTable": "list prices 2026-11, verify (genesis_service.models)"}
