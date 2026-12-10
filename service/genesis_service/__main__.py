"""``python -m genesis_service`` - run the loopback companion service.

Examples::

    python -m genesis_service                      # local (rule-based) provider, 127.0.0.1:8765
    python -m genesis_service --provider anthropic # explicit opt-in to remote AI inference
    python -m genesis_service --port 0             # pick a free port (written to the token file)

    python -m genesis_service --delivery bridge --instance-slot <instanceId>=1   # deliver to Bitwig

The bearer token and port are written to the per-user token file
(``--token-file``, default %LOCALAPPDATA%\\GENESIS\\service.token on Windows,
$XDG_RUNTIME_DIR/genesis/service.token or ~/.config/genesis/service.token elsewhere).
The GENESIS Bridge extension reads the same file to authenticate the service.

Anthropic key (``--provider anthropic``), first hit wins: environment variable
ANTHROPIC_API_KEY -> repo-root ``.env`` (``--env-file PATH``; real env wins) ->
Windows Credential Manager entry ``GENESIS/ANTHROPIC_API_KEY`` -> a small dialog
(Save / Show / Run offline). ``--set-key`` opens the dialog anyway, ``--forget-key``
deletes the saved entry. Keys are never taken from arguments, logged or printed;
the status line only names the source. See genesis_service.credentials.
"""
from __future__ import annotations

import argparse
import logging
import socket
import sys
from pathlib import Path

from . import __version__
from .config import (
    DEFAULT_MODEL, DEFAULT_PORT, DELIVERY_MODES, PROVIDER_MODES, ServiceConfig, check_bind_host,
    default_token_path, load_env_file,
)
from .logs import configure_logging
from .models import ALLOWED_MODELS


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="genesis_service", description="GENESIS loopback companion service")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--provider", choices=PROVIDER_MODES, default="local",
                   help="local (default) or anthropic (explicit opt-in to remote inference)")
    p.add_argument("--model", default=None, choices=ALLOWED_MODELS,
                   help=f"AI model (persisted in settings.json; default from settings, else {DEFAULT_MODEL})")
    p.add_argument("--token-file", type=Path, default=None)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--unsafe-allow-non-loopback", action="store_true",
                   help="UNSAFE: allow binding a non-loopback address")
    p.add_argument("--dev-log-content", action="store_true",
                   help="developer only: allow musical content in logs (never during performance)")
    p.add_argument("--log-level", default="INFO")
    p.add_argument("--env-file", type=Path, default=None,
                   help="settings file with KEY=VALUE lines (default: <repo>/.env; env vars win)")
    p.add_argument("--set-key", action="store_true",
                   help="open the Anthropic key prompt even if a key is already available")
    p.add_argument("--forget-key", action="store_true",
                   help="delete the saved key from Windows Credential Manager and exit")
    d = p.add_argument_group("host delivery (docs/bridge.md)")
    d.add_argument("--delivery", choices=DELIVERY_MODES, default="off",
                   help="off (default), bridge (GENESIS Bridge extension, TCP) or midi (loopMIDI, M1)")
    d.add_argument("--bridge-port", type=int, default=58017)
    d.add_argument("--instance-slot", action="append", default=[], metavar="INSTANCE_ID=SLOT",
                   help="map a device instanceId to bridge slot 1..4 (repeatable)")
    d.add_argument("--delivery-timing", choices=("reveal_bar", "immediate"), default="reveal_bar")
    d.add_argument("--midi-out", default="", help="M1: loopMIDI output port name")
    d.add_argument("--midi-monitor", default="", help="optional: port carrying the device's ch16 status")
    d.add_argument("--midi-params", choices=("refuse", "skip"), default="refuse",
                   help="M1 cannot write parameters: refuse rhythm deliveries (default) or skip params")
    p.add_argument("--version", action="version", version=__version__)
    return p.parse_args(argv)


def _free_port(host: str) -> int:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        s.bind((host.strip("[]"), 0))
        return s.getsockname()[1]


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["analyze"]:                      # local song analysis (docs/analysis.md)
        from .analysis.cli import main as analyze_main
        return analyze_main(argv[1:])
    args = parse_args(argv)
    try:
        check_bind_host(args.host, args.unsafe_allow_non_loopback)
    except ValueError as exc:
        print(f"genesis_service: {exc}", file=sys.stderr)
        return 2
    configure_logging(getattr(logging, str(args.log_level).upper(), logging.INFO), args.dev_log_content)
    try:
        env_sources = load_env_file(args.env_file, required=args.env_file is not None)
    except FileNotFoundError:
        print("genesis_service: --env-file not found", file=sys.stderr)
        return 2
    from . import credentials
    if args.forget_key:
        removed = credentials.forget_key()
        print("genesis_service: saved key " + ("deleted" if removed else "not found")
              + " (Windows Credential Manager)", file=sys.stderr)
        return 0
    provider = args.provider
    if provider == "anthropic" or args.set_key:
        res = credentials.resolve_api_key(
            dotenv_keys=frozenset(k for k, v in env_sources.items() if v == "dotenv"),
            store=credentials.default_store(), force_prompt=args.set_key)
        if provider == "anthropic":
            provider = res.provider_mode
            if provider == "local":
                print("genesis_service: no Anthropic key - running offline (local provider, no AI)",
                      file=sys.stderr)
            else:
                print(f"genesis_service: key from: {res.label}", file=sys.stderr)
                from .providers import anthropic_provider
                anthropic_provider.AUTH_FAILURE_HOOKS.append(credentials.mark_active_key_invalid)
    slots = []
    for item in args.instance_slot:
        iid, sep, slot = item.partition("=")
        if not sep or not slot.isdigit():
            print("genesis_service: --instance-slot must be INSTANCE_ID=SLOT", file=sys.stderr)
            return 2
        slots.append((iid.strip().lower(), int(slot)))
    port = args.port or _free_port(args.host)
    from . import runner, settings
    try:
        if args.model is not None:
            settings.set_model(args.model)            # --model is persisted for the next start
        model = args.model or settings.get_model()
        config = ServiceConfig(host=args.host, port=port, allow_unsafe_host=args.unsafe_allow_non_loopback,
                               provider_mode=provider, anthropic_model=model, persist_settings=True,
                               token_path=args.token_file or default_token_path(), max_workers=args.workers,
                               dev_log_content=args.dev_log_content, delivery_mode=args.delivery,
                               bridge_port=args.bridge_port, instance_slots=tuple(slots),
                               delivery_timing=args.delivery_timing, midi_out_port=args.midi_out,
                               midi_monitor_port=args.midi_monitor, midi_params_policy=args.midi_params)
    except ValueError as exc:
        print(f"genesis_service: {exc}", file=sys.stderr)
        return 2
    if provider == "anthropic":
        print(f"genesis_service: model {model} (switch at runtime: PUT /v1/model)", file=sys.stderr)
    return runner.run_service(config)


if __name__ == "__main__":
    sys.exit(main())
