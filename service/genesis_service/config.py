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
* Provider credentials (Anthropic) are only ever read from the environment, from
  the repo-root ``.env`` file (see below) or the SDK's own credential resolution
  (``ant auth login`` profile). They are never written to disk by the service,
  never put into the token file, never sent to the Bitwig bridge and never logged.

``.env`` file
-------------
At startup ``python -m genesis_service`` loads ``<repo root>/.env`` (or
``--env-file PATH``) with :func:`load_env_file`: ``KEY=VALUE`` lines, ``#``
comments, blank lines ignored, optional ``export`` prefix, optional single or
double quotes. Real environment variables take precedence; empty values are
ignored. Only key *names* are logged (``env_file_loaded``), never values. A
missing default ``.env`` is not an error. ``.env`` is git-ignored; ``.env.example``
shows the expected keys (``ANTHROPIC_API_KEY=``).
"""
from __future__ import annotations

import ipaddress
import re
import json
import logging
import os
import secrets
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, MutableMapping, Optional, Tuple

from .logs import log_event

DEFAULT_PORT = 8765
MAX_BODY_BYTES = 256 * 1024
JOB_DEADLINE_S = 30.0
PROVIDER_CALL_TIMEOUT_S = 10.0
DEFAULT_MODEL = "claude-opus-5-5"
PROVIDER_MODES = ("local", "anthropic")
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1", "[::1]")
DELIVERY_MODES = ("off", "bridge", "midi")
MAX_BRIDGE_SLOTS = 4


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
    # Host delivery (service/genesis_service/delivery.py, docs/bridge.md). Off by default:
    # the service then never opens a connection to Bitwig.
    delivery_mode: str = "off"                 # "off" | "bridge" | "midi"
    bridge_host: str = "127.0.0.1"             # loopback only, enforced
    bridge_port: int = 58017
    midi_out_port: str = ""                    # M1: loopMIDI port the bridge/track reads
    midi_monitor_port: str = ""                # optional: device ch16 status (accept/reject/swap)
    instance_slots: Tuple[Tuple[str, int], ...] = ()   # (instanceId, bridge slot 1..4)
    press_watch: bool = True        # bridge: turn device button presses into jobs (press.py)
    delivery_timing: str = "reveal_bar"        # "reveal_bar" | "immediate"
    midi_params_policy: str = "refuse"         # M1 cannot write parameters: "refuse" | "skip"
    delivery_max_wait_s: float = 120.0         # give up waiting for the reveal window / device
    delivery_attempts: int = 3                 # send attempts (connect errors, device rejects)
    reveal_margin_beats: float = 0.5           # send no later than this before the reveal bar
    # Bridge mailbox (docs/bridge.md "Bank over parameters"): the bridge writes 64 symbols per
    # batch every 30 ms, so a frame needs time to land; the send window opens that much earlier,
    # sized for a fast tempo (beats per second) because the bridge reports no tempo.
    mailbox_batch_symbols: int = 64
    mailbox_pace_s: float = 0.03
    mailbox_max_beats_per_s: float = 3.5
    persist_settings: bool = False             # PUT /v1/model writes settings.json (service entry points)

    def __post_init__(self):
        from .models import check_model
        check_model(self.anthropic_model)          # only the three allowed ids
        if self.provider_mode not in PROVIDER_MODES:
            raise ValueError(f"provider_mode must be one of {PROVIDER_MODES}")
        check_bind_host(self.host, self.allow_unsafe_host)
        if self.delivery_mode not in DELIVERY_MODES:
            raise ValueError(f"delivery_mode must be one of {DELIVERY_MODES}")
        if not is_loopback_host(self.bridge_host):
            raise ValueError("bridge_host must be a loopback address (no remote bridge)")
        if self.delivery_timing not in ("reveal_bar", "immediate"):
            raise ValueError("delivery_timing must be reveal_bar or immediate")
        if self.midi_params_policy not in ("refuse", "skip"):
            raise ValueError("midi_params_policy must be refuse or skip")
        slots = [s for _, s in self.instance_slots]
        if any(not 1 <= s <= MAX_BRIDGE_SLOTS for s in slots) or len(set(slots)) != len(slots):
            raise ValueError(f"instance slots must be unique integers 1..{MAX_BRIDGE_SLOTS}")
        ids = [i for i, _ in self.instance_slots]
        if len(set(ids)) != len(ids):
            raise ValueError("an instanceId may be mapped to one slot only")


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
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        if os.environ.get(key):
            return f"dotenv:{key}" if key in _DOTENV_KEYS else f"env:{key}"
    return "sdk-default"   # e.g. an `ant auth login` profile; resolved by the SDK


# -- .env loading -------------------------------------------------------------
_ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DOTENV_KEYS: set = set()     # names (never values) of variables that came from a .env file


def default_env_path() -> Path:
    """``<repo root>/.env``: this file lives in <repo>/service/genesis_service/."""
    return Path(__file__).resolve().parents[2] / ".env"


def env_file_candidates() -> list:
    """Where ``.env`` is looked for, first existing wins. Frozen (PyInstaller GENESIS.exe):
    next to the exe, then %LOCALAPPDATA%\\GENESIS\\.env. Source checkout: the repo root."""
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return [Path(sys.executable).resolve().parent / ".env", Path(base) / "GENESIS" / ".env"]
    return [default_env_path()]


def _unquote(raw: str) -> str:
    v = raw.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        inner = v[1:-1]
        if v[0] == '"':
            inner = re.sub(r'\\(["\\nt])', lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), inner)
        return inner
    # unquoted: an inline comment starts at " #"
    cut = re.search(r"\s#", v)
    return (v[:cut.start()] if cut else v).strip()


def parse_env_text(text: str) -> Tuple[Dict[str, str], list]:
    """Parse .env text. Returns ({key: value}, [line numbers that were ignored as malformed])."""
    out: Dict[str, str] = {}
    bad = []
    for no, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("export "):
            s = s[7:].lstrip()
        key, sep, value = s.partition("=")
        key = key.strip()
        if not sep or not _ENV_KEY.fullmatch(key):
            bad.append(no)
            continue
        out[key] = _unquote(value)
    return out, bad


def load_env_file(path: Optional[Path] = None, environ: Optional[MutableMapping[str, str]] = None,
                  *, required: bool = False) -> Dict[str, str]:
    """Load ``path`` (default: repo-root .env) into ``environ`` (default os.environ).

    Real environment variables win; empty values are skipped. Returns
    ``{key: "dotenv" | "env"}`` source labels for every key found in the file -
    never the values. A missing file returns {} (or raises FileNotFoundError when
    ``required``)."""
    env = os.environ if environ is None else environ
    if path is not None:
        p = Path(path)
    else:
        p = next((c for c in env_file_candidates() if c.is_file()), env_file_candidates()[0])
    if not p.is_file():
        if required:
            raise FileNotFoundError(str(p))
        return {}
    try:
        text = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        log_event("env_file_unreadable", logging.WARNING, errorType=type(exc).__name__)
        return {}
    values, bad = parse_env_text(text)
    sources: Dict[str, str] = {}
    for key, value in values.items():
        if env.get(key):
            sources[key] = "env"            # real environment variable takes precedence
        elif value:
            env[key] = value
            sources[key] = "dotenv"
            if environ is None:
                _DOTENV_KEYS.add(key)
    for key, src in sources.items():
        log_event("env_file_loaded" if src == "dotenv" else "env_file_key_overridden",
                  source=f"{src}:{key}")
    if bad:
        log_event("env_file_malformed_lines", logging.WARNING, code=",".join(map(str, bad[:20])))
    return sources
