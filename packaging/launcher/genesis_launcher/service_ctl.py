"""Start/stop the companion service as a hidden child process of GENESIS.exe.

Parent side: :class:`ServiceProcess`. The child is the same executable started with
``--run-service`` (frozen) or ``python -m genesis_launcher --run-service`` (source).

Child side: :func:`run_service_child` runs ``genesis_service.__main__.main`` and a
watchdog thread. When the stop file appears or the launcher process is gone, the
watchdog raises KeyboardInterrupt in the main thread (uvicorn shuts down, the service
removes its token file). The parent falls back to terminating the child after a timeout.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from . import core

log = logging.getLogger("genesis_launcher")


def _pid_alive(pid: int) -> bool:
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x00100000 | 0x1000, False, pid)  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        return k32.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT -> still running
    finally:
        k32.CloseHandle(h)


def child_command(extra: list[str]) -> list[str]:
    if core.frozen():
        return [sys.executable, *extra]
    return [sys.executable, "-m", "genesis_launcher", *extra]


def child_env() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"      # song names with non-ASCII letters must not crash prints
    if not core.frozen():
        root = Path(__file__).resolve().parents[3]
        parts = [str(root / "packaging" / "launcher"), str(root / "core"), str(root / "service")]
        env["PYTHONPATH"] = os.pathsep.join(parts + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    return env


def token_port(token_path: Optional[Path] = None) -> Optional[int]:
    """Port from the service's token file (the token itself is never read out)."""
    p = token_path or (core.state_dir() / "service.token")
    try:
        return int(json.loads(p.read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


class ServiceProcess:
    def __init__(self, logs: Optional[Path] = None):
        self.proc: Optional[subprocess.Popen] = None
        self.logs = logs or core.logs_dir()
        self.stop_file = core.state_dir() / f"service-stop-{os.getpid()}"
        self.provider: Optional[str] = None
        self.model: Optional[str] = None

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def status(self) -> str:
        if not self.running():
            if self.proc is not None and self.proc.returncode not in (None, 0):
                return f"stopped (exit code {self.proc.returncode}; see logs)"
            return "stopped"
        port = token_port()
        what = "offline (no AI)" if self.provider == "local" else f"AI: {self.model}"
        return f"running on 127.0.0.1:{port} - {what}" if port else f"starting - {what}"

    def start(self, provider: str, model: Optional[str], env_file: Optional[Path] = None) -> None:
        if self.running():
            return
        self.logs.mkdir(parents=True, exist_ok=True)
        self.stop_file.unlink(missing_ok=True)
        args = ["--run-service", "--parent-pid", str(os.getpid()), "--stop-file", str(self.stop_file),
                "--log-file", str(self.logs / "service.log"), "--", "--provider", provider,
                # Deliver banks to Bitwig through the GENESIS Bridge; device button presses start jobs.
                "--delivery", "bridge"]
        if model and provider == "anthropic":
            args += ["--model", model]
        if env_file is not None and env_file.exists():
            args += ["--env-file", str(env_file)]
        out = open(self.logs / "service-console.log", "ab")
        self.proc = subprocess.Popen(child_command(args), env=child_env(), stdin=subprocess.DEVNULL,
                                     stdout=out, stderr=subprocess.STDOUT, creationflags=core.NO_WINDOW,
                                     cwd=str(core.state_dir()) if core.state_dir().exists() else None)
        out.close()
        self.provider, self.model = provider, model
        log.info("service started pid=%s provider=%s model=%s", self.proc.pid, provider, model)

    def stop(self, timeout: float = 8.0) -> None:
        if not self.running():
            return
        self.stop_file.parent.mkdir(parents=True, exist_ok=True)
        self.stop_file.write_text("stop", encoding="utf-8")
        try:
            self.proc.wait(timeout)
            log.info("service stopped cleanly")
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(5)
            (core.state_dir() / "service.token").unlink(missing_ok=True)
            log.warning("service did not stop in %.0f s; terminated", timeout)
        finally:
            self.stop_file.unlink(missing_ok=True)
            self.proc = None  # stopped on request: status shows plain "stopped"


def run_service_child(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="GENESIS --run-service")
    ap.add_argument("--parent-pid", type=int, required=True)
    ap.add_argument("--stop-file", type=Path, required=True)
    ap.add_argument("--log-file", type=Path, required=True)
    ap.add_argument("rest", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    rest = a.rest[1:] if a.rest[:1] == ["--"] else a.rest
    a.log_file.parent.mkdir(parents=True, exist_ok=True)
    # Windowed builds have no console streams: send the service's own JSON log to a file.
    stream = open(a.log_file, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or stream
    sys.stderr = stream

    def watchdog():
        import _thread
        while True:
            time.sleep(0.5)
            if a.stop_file.exists() or not _pid_alive(a.parent_pid):
                _thread.interrupt_main()
                return

    threading.Thread(target=watchdog, daemon=True, name="genesis-watchdog").start()
    from genesis_service.__main__ import main as service_main
    try:
        return service_main(rest)
    except KeyboardInterrupt:
        return 0
