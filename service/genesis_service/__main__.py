"""``python -m genesis_service`` - run the loopback companion service.

Examples::

    python -m genesis_service                      # local (rule-based) provider, 127.0.0.1:8765
    python -m genesis_service --provider anthropic # explicit opt-in to remote AI inference
    python -m genesis_service --port 0             # pick a free port (written to the token file)

The bearer token and port are written to the per-user token file
(``--token-file``, default %LOCALAPPDATA%\\GENESIS\\service.token on Windows,
$XDG_RUNTIME_DIR/genesis/service.token or ~/.config/genesis/service.token elsewhere).
Anthropic credentials are read by the SDK from ANTHROPIC_API_KEY /
ANTHROPIC_AUTH_TOKEN or an ``ant auth login`` profile; never from arguments.
"""
from __future__ import annotations

import argparse
import logging
import socket
import sys
from pathlib import Path

from . import __version__
from .config import (
    DEFAULT_MODEL, DEFAULT_PORT, PROVIDER_MODES, ServiceConfig, check_bind_host, default_token_path,
    generate_token, remove_token_file, write_token_file,
)
from .logs import configure_logging, log_event


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="genesis_service", description="GENESIS loopback companion service")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--provider", choices=PROVIDER_MODES, default="local",
                   help="local (default) or anthropic (explicit opt-in to remote inference)")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--token-file", type=Path, default=None)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--unsafe-allow-non-loopback", action="store_true",
                   help="UNSAFE: allow binding a non-loopback address")
    p.add_argument("--dev-log-content", action="store_true",
                   help="developer only: allow musical content in logs (never during performance)")
    p.add_argument("--log-level", default="INFO")
    p.add_argument("--version", action="version", version=__version__)
    return p.parse_args(argv)


def _free_port(host: str) -> int:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        s.bind((host.strip("[]"), 0))
        return s.getsockname()[1]


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        check_bind_host(args.host, args.unsafe_allow_non_loopback)
    except ValueError as exc:
        print(f"genesis_service: {exc}", file=sys.stderr)
        return 2
    configure_logging(getattr(logging, str(args.log_level).upper(), logging.INFO), args.dev_log_content)
    port = args.port or _free_port(args.host)
    config = ServiceConfig(host=args.host, port=port, allow_unsafe_host=args.unsafe_allow_non_loopback,
                           provider_mode=args.provider, anthropic_model=args.model,
                           token_path=args.token_file or default_token_path(), max_workers=args.workers,
                           dev_log_content=args.dev_log_content)
    token = generate_token()
    from .app import create_app
    app = create_app(config, token)
    path = write_token_file(config.token_path, token, port)
    log_event("service_start", host=args.host, port=port, mode=args.provider,
              model=args.model if args.provider == "anthropic" else None)
    import uvicorn
    try:
        uvicorn.run(app, host=args.host.strip("[]"), port=port, access_log=False,
                    log_level=str(args.log_level).lower(), server_header=False)
    finally:
        remove_token_file(path)
        log_event("service_stop")
    return 0


if __name__ == "__main__":
    sys.exit(main())
