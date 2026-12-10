"""Run the service in-process (CLI and the GENESIS.exe launcher).

Stable launcher API::

    from genesis_service import runner, keys, settings, metrics
    runner.load_settings_env()                          # .env (repo / next to exe / %LOCALAPPDATA%)
    cfg = runner.build_config(provider="anthropic")     # resolves model from settings.json
    handle = runner.start_service_in_thread(cfg)        # background thread, returns at once
    handle.wait_ready(5); handle.port; handle.running
    handle.stop()                                        # clean shutdown, token file removed

``run_service(config, stop_event)`` blocks the calling thread until ``stop_event``
is set (or the server exits). Nothing here needs a console; uvicorn installs no
signal handlers outside the main thread.
"""
from __future__ import annotations

import socket
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, Optional

from . import metrics, settings
from .config import (
    ServiceConfig, default_token_path, generate_token, load_env_file, remove_token_file, write_token_file,
)
from .logs import log_event


def load_settings_env(env_file: Optional[Path] = None, *, required: bool = False) -> Dict[str, str]:
    """Load .env into os.environ (real env wins). Returns {key: "env"|"dotenv"} (names only)."""
    return load_env_file(env_file, required=required)


def build_config(*, provider: str = "local", model: Optional[str] = None, **overrides: Any) -> ServiceConfig:
    """ServiceConfig for an interactive run: model from ``model`` (persisted) or settings.json,
    settings persistence on, token file at the default per-user path."""
    if model is not None:
        settings.set_model(model)
    resolved = model or settings.get_model()
    overrides.setdefault("token_path", default_token_path())
    return ServiceConfig(provider_mode=provider, anthropic_model=resolved, persist_settings=True, **overrides)


def _free_port(host: str) -> int:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        s.bind((host.strip("[]"), 0))
        return s.getsockname()[1]


class ServiceHandle:
    def __init__(self, thread: threading.Thread, stop_event: threading.Event, state: Dict[str, Any]):
        self.thread = thread
        self._stop = stop_event
        self._state = state

    @property
    def port(self) -> Optional[int]:
        return self._state.get("port")

    @property
    def running(self) -> bool:
        return self.thread.is_alive() and bool(self._state.get("started"))

    @property
    def error(self) -> Optional[str]:
        return self._state.get("error")

    def wait_ready(self, timeout: float = 10.0) -> bool:
        return self._state["ready"].wait(timeout) and bool(self._state.get("started"))

    def stop(self, timeout: float = 10.0) -> bool:
        self._stop.set()
        self.thread.join(timeout)
        return not self.thread.is_alive()


def run_service(config: ServiceConfig, stop_event: Optional[threading.Event] = None, *,
                _state: Optional[Dict[str, Any]] = None) -> int:
    """Serve until ``stop_event`` is set. Writes the token file on start, removes it on exit."""
    import uvicorn
    from .app import create_app
    state = _state if _state is not None else {"ready": threading.Event()}
    stop_event = stop_event or threading.Event()
    if not config.port:
        config = replace(config, port=_free_port(config.host))
    state["port"] = config.port
    metrics.enable(True)
    token = generate_token()
    app = create_app(config, token)
    path = write_token_file(config.token_path or default_token_path(), token, config.port)
    server = uvicorn.Server(uvicorn.Config(app, host=config.host.strip("[]"), port=config.port,
                                           access_log=False, log_level="warning", server_header=False,
                                           log_config=None))

    def watch():
        while not stop_event.wait(0.1):
            if server.should_exit:
                return
        server.should_exit = True

    def mark_started():
        while not server.started and not stop_event.is_set() and not server.should_exit:
            stop_event.wait(0.02)
        state["started"] = bool(server.started)
        state["ready"].set()

    threading.Thread(target=watch, name="genesis-service-stop", daemon=True).start()
    threading.Thread(target=mark_started, name="genesis-service-ready", daemon=True).start()
    log_event("service_start", host=config.host, port=config.port, mode=config.provider_mode,
              model=config.anthropic_model if config.provider_mode == "anthropic" else None,
              transport=config.delivery_mode)
    try:
        server.run()
    except BaseException as exc:      # report, never crash the launcher's UI thread
        state["error"] = type(exc).__name__
        return 1
    finally:
        remove_token_file(path)
        state["started"] = False
        state["ready"].set()
        log_event("service_stop")
    return 0


def start_service_in_thread(config: ServiceConfig) -> ServiceHandle:
    stop_event = threading.Event()
    state: Dict[str, Any] = {"ready": threading.Event()}
    t = threading.Thread(target=run_service, args=(config, stop_event), kwargs={"_state": state},
                         name="genesis-service", daemon=True)
    t.start()
    return ServiceHandle(t, stop_event, state)
