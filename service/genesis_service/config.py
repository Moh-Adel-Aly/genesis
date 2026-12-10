"""Service configuration, loopback enforcement and token file handling (spec §6.3, §8).

Security decisions
------------------
* The listener binds to a loopback address only. Any other host is refused
  unless ``allow_unsafe_host`` is set explicitly (``--unsafe-allow-non-loopback``).
* A fresh random bearer token (256 bits, ``secrets.token_urlsafe``) is generated
  at every start and written to a per-user file. The file is created with mode
  0600 on POSIX. On Windows ``os.chmod`` can only toggle the read-only bit, so we
  additionally run ``icacls <file> /inheritance:r /grant:r <user>:F`` (best
  effort: the file already lives under the per-user %LOCALAPPDATA% profile, which
  is not readable by other standard users; a failure of icacls is logged as a
  warning, never fatal).
* Provider credentials (Anthropic) are only ever read from the environment or the
  SDK's own credential resolution (``ant auth login`` profile). They are never
  written to disk, never put into the token file and never logged.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import secrets
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Tuple

from .logs import log_event

DEFAULT_PORT = 8765
MAX_BODY_BYTES = 256 * 1024
JOB_DEADLINE_S = 30.0
PROVIDER_CALL_TIMEOUT_S = 10.0
DEFAULT_MODEL = "claude-opus-5-5"
PROVIDER_MODES = ("local", "anthropic")
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1", "[::1]")


@dataclass(frozen=True)
class ServiceConfig:
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    allow_unsafe_host: bool = False
    provider_mode: str = "local"               # "local" | "anthropic" (explicit opt-in)
    anthropic_model: str = DEFAULT_MODEL
    provider_timeout_s: float = PROVIDER_CALL_TIMEOUT_S
    token_path: Optional[Path] = None
    max_body_bytes: int = MAX_BODY_BYTES
    job_deadline_s: float = JOB_DEADLINE_S
    job_ttl_s: float = 300.0                   # terminal jobs kept this long for polling
    instance_ttl_s: float = 3600.0             # idle instance revision state kept this long
    max_workers: int = 4
    max_instances: int = 64
    max_jobs: int = 256                        # hard cap on tracked jobs (full queue -> 503)
    # Host-header allow list (DNS-rebinding defence). Ports are ignored.
    allowed_hosts: Tuple[str, ...] = ("127.0.0.1", "localhost", "[::1]", "::1")
    dev_log_content: bool = False              # opt-in: allow musical content in logs

    def __post_init__(self):
        if self.provider_mode not in PROVIDER_MODES:
            raise ValueError(f"provider_mode must be one of {PROVIDER_MODES}")
        check_bind_host(self.host, self.allow_unsafe_host)


def is_loopback_host(host: str) -> bool:
    h = host.strip()
    if h.lower() == "localhost":
        return True
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def check_bind_host(host: str, allow_unsafe: bool) -> None:
    if not is_loopback_host(host) and not allow_unsafe:
        raise ValueError(
            f"refusing to bind non-loopback host {host!r}; pass the explicit unsafe flag to override")


def default_token_path() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "GENESIS" / "service.token"
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "genesis" / "service.token"
    return Path.home() / ".config" / "genesis" / "service.token"


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def _restrict_windows_acl(path: Path) -> bool:
    user = os.environ.get("USERNAME")
    if not user:
        return False
    domain = os.environ.get("USERDOMAIN")
    principal = f"{domain}\\{user}" if domain else user
    try:
        r = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{principal}:F"],
            capture_output=True, timeout=10, check=False)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def write_token_file(path: Path, token: str, port: int) -> Path:
    """Write {token, port} to ``path`` with owner-only permissions (best effort on Windows)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    if path.exists():
        path.unlink()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(str(path), flags, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(json.dumps({"schemaVersion": 1, "token": token, "port": port}).encode("utf-8"))
    if sys.platform == "win32":
        if not _restrict_windows_acl(path):
            log_event("token_acl_best_effort", logging.WARNING)
    else:
        os.chmod(path, 0o600)
    return path


def remove_token_file(path: Path) -> None:
    try:
        Path(path).unlink()
    except OSError:
        pass


def anthropic_credentials_hint() -> str:
    """Where credentials would come from, without revealing them."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "env:ANTHROPIC_API_KEY"
    if os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "env:ANTHROPIC_AUTH_TOKEN"
    return "sdk-default"   # e.g. an `ant auth login` profile; resolved by the SDK
