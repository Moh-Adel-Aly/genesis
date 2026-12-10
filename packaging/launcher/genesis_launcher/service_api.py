"""Thin interface to the companion service (genesis_service) used by the launcher.

Uses the service's launcher API when importable and degrades to harmless fallbacks
otherwise (so the launcher still runs if a service module is missing or fails):

  settings.set_model(id) / settings.get_model()      persisted in %LOCALAPPDATA%\\GENESIS\\settings.json
  metrics.summary(since) / metrics.recent(limit)      per-model aggregates / recent call rows
  metrics.metrics_dir() + committed.jsonl            last committed snapshot hash (for rating)
  metrics.rate(snapshot_hash, value, note)
  keys.prompt_and_save(parent) / keys.forget_key()   key dialog -> Windows Credential Manager
  PUT /v1/model on the running service               live model switch (next job, not the running one)

Never reads out, logs or displays the API key, the service token or prompts.
"""
from __future__ import annotations

import datetime as _dt
import importlib
import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from . import core

log = logging.getLogger("genesis_launcher")
LAUNCHER_SETTINGS = "launcher.json"
OFFLINE = "offline"


def _module(name: str):
    try:
        return importlib.import_module(f"genesis_service.{name}")
    except Exception as exc:  # missing or failing module: degrade, never crash the window
        log.info("genesis_service.%s unavailable: %s", name, type(exc).__name__)
        return None


# ---- launcher-local settings (offline choice, first-run flag). Never holds secrets.

def _settings_path() -> Path:
    return core.state_dir() / LAUNCHER_SETTINGS


def load_local(path: Optional[Path] = None) -> dict:
    p = path or _settings_path()
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_local(data: dict, path: Optional[Path] = None) -> None:
    p = path or _settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(p)


# ---- model

def _put_model_live(model_id: str, token_path: Optional[Path] = None) -> bool:
    """Tell a running service (loopback, port + token from its token file)."""
    p = token_path or (core.state_dir() / "service.token")
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
        req = urllib.request.Request(f"http://127.0.0.1:{int(info['port'])}/v1/model", method="PUT",
                                     data=json.dumps({"model": model_id}).encode("utf-8"),
                                     headers={"Authorization": f"Bearer {info['token']}",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status == 200
    except Exception as exc:  # no service running, old service, network error
        log.info("live model switch not applied: %s", type(exc).__name__)
        return False


def set_model(model_id: str) -> str:
    """Remember the choice and pass it on. Returns 'live' (running service switched for the
    next job), 'saved' (service settings; used at next start) or 'local-only'."""
    data = load_local()
    data["model"] = model_id
    save_local(data)
    if model_id == OFFLINE:
        return "local-only"
    mod = _module("settings")
    saved = False
    if mod is not None and hasattr(mod, "set_model"):
        try:
            mod.set_model(model_id)
            saved = True
        except Exception as exc:
            log.warning("settings.set_model failed: %s", type(exc).__name__)
    if _put_model_live(model_id):
        return "live"
    return "saved" if saved else "local-only"


def get_model(default: str) -> str:
    local = load_local().get("model")
    if local:
        return local
    mod = _module("settings")
    if mod is not None and hasattr(mod, "get_model"):
        try:
            return mod.get_model()
        except Exception:
            pass
    return default


# ---- metrics

def since_iso(window: str, now: _dt.datetime, session_start: _dt.datetime) -> Optional[str]:
    from .models import window_start
    s = window_start(window, now, session_start)
    return None if s is None else s.astimezone(_dt.timezone.utc).isoformat(timespec="milliseconds")


def metrics_view(since: Optional[str], limit: int = 500) -> tuple[Optional[dict], list[dict], str]:
    """(summary or None, recent call rows, status text)."""
    mod = _module("metrics")
    if mod is None:
        return None, [], "metrics not available in this build"
    summ, rows, status = None, [], "ok"
    try:
        summ = mod.summary(since)
    except Exception as exc:
        status = f"metrics summary error: {type(exc).__name__}"
    try:
        rows = list(mod.recent(limit))
    except Exception as exc:
        status = f"metrics error: {type(exc).__name__}"
    return summ, rows, status


def last_committed(metrics_mod=None) -> Optional[dict]:
    """Newest row of metrics/committed.jsonl (snapshotHash, model, ts), or None."""
    mod = metrics_mod or _module("metrics")
    if mod is None or not hasattr(mod, "metrics_dir"):
        return None
    d = Path(mod.metrics_dir())
    for name in ("committed.jsonl", "committed.1.jsonl"):
        try:
            lines = [x for x in (d / name).read_text(encoding="utf-8").splitlines() if x.strip()]
        except OSError:
            continue
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("snapshotHash"):
                return row
    return None


def rate(value: int, note: str = "") -> str:
    mod = _module("metrics")
    if mod is None or not hasattr(mod, "rate"):
        return "rating not available in this build"
    last = last_committed(mod)
    if last is None:
        return "nothing to rate yet (no AI bank has been committed)"
    try:
        mod.rate(last["snapshotHash"], int(value), note[:200])
        return "saved"
    except Exception as exc:
        return f"not saved: {exc}" if isinstance(exc, ValueError) else f"not saved ({type(exc).__name__})"


# ---- API key

def prompt_key(parent=None) -> Optional[bool]:
    """Key dialog from the service (saves to Credential Manager). None if unavailable.
    The key is removed from this process's environment again afterwards, so the launcher
    never holds it and status shows 'saved on this PC'."""
    mod = _module("keys")
    if mod is None or not hasattr(mod, "prompt_and_save"):
        return None
    had = "ANTHROPIC_API_KEY" in os.environ
    try:
        return bool(mod.prompt_and_save(parent))
    finally:
        if not had:
            os.environ.pop("ANTHROPIC_API_KEY", None)


# ---- song analysis (runs inside the local service; audio never leaves this PC)

class ServiceCallError(RuntimeError):
    """A readable reason for the window ("service not running", the service's error message)."""


def _call(method: str, path: str, body: Optional[dict] = None, timeout: float = 10.0,
          token_path: Optional[Path] = None) -> dict:
    p = token_path or (core.state_dir() / "service.token")
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ServiceCallError("The GENESIS service is not running. Start it on the Status tab.") from None
    req = urllib.request.Request(f"http://127.0.0.1:{int(info['port'])}{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode("utf-8"),
                                 headers={"Authorization": f"Bearer {info['token']}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            err = json.loads(exc.read() or b"{}").get("error") or {}
        except ValueError:
            err = {}
        raise ServiceCallError(str(err.get("message") or err.get("code") or f"HTTP {exc.code}")) from None
    except (urllib.error.URLError, OSError, ValueError):
        raise ServiceCallError("The GENESIS service is not reachable. Start it on the Status tab.") from None


def analyze_song(path: str) -> dict:
    """Local analysis of an audio file by the running service (can take a minute)."""
    return _call("POST", "/v1/analyze", {"path": str(path)}, timeout=600.0)


def apply_device_settings(slot: int, settings: dict) -> dict:
    """Write genre/key/scale/phrase length onto the GENESIS device of bridge slot ``slot``."""
    keep = {k: settings[k] for k in ("genre", "root", "scale", "phraseBars") if settings.get(k) is not None}
    return _call("POST", f"/v1/slots/{int(slot)}/settings", keep)
