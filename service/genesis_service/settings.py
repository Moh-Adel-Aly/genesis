"""Per-user persisted settings: %LOCALAPPDATA%\\GENESIS\\settings.json (no secrets).

Currently only the AI model. Importable by the launcher::

    from genesis_service import settings
    settings.get_model()                 # "claude-opus-5-5" unless changed
    settings.set_model("claude-haiku-5-5")

A model switch applies to the next job: the generator reads the model once when a
job starts and keeps it for that job's planner and reviewer calls.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from .models import DEFAULT_MODEL, check_model

_lock = threading.Lock()
_override_dir: Optional[Path] = None      # tests / launcher may redirect the data folder


def data_dir() -> Path:
    if _override_dir is not None:
        return _override_dir
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "GENESIS"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "genesis"


def set_data_dir(path: Optional[Path]) -> None:
    """Redirect settings.json and metrics/ (tests, portable installs)."""
    global _override_dir
    _override_dir = Path(path) if path is not None else None


def settings_path() -> Path:
    return data_dir() / "settings.json"


def _read() -> Dict[str, Any]:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: Dict[str, Any]) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".settings-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def get_model() -> str:
    with _lock:
        m = _read().get("model")
    try:
        return check_model(m)
    except ValueError:
        return DEFAULT_MODEL


def set_model(model_id: str) -> str:
    """Validate and persist. Raises models.UnknownModel for anything but the three ids."""
    check_model(model_id)
    with _lock:
        data = _read()
        data["model"] = model_id
        data.setdefault("schemaVersion", 1)
        _write(data)
    return model_id


class ModelSelector:
    """Thread-safe current model of a running service (persisted on change)."""

    def __init__(self, initial: Optional[str] = None, persist: bool = True):
        self._lock = threading.Lock()
        self._persist = persist
        self._model = check_model(initial) if initial else get_model()

    def get(self) -> str:
        with self._lock:
            return self._model

    def set(self, model_id: str) -> str:
        check_model(model_id)
        with self._lock:
            if self._persist:
                set_model(model_id)
            self._model = model_id
            return model_id
