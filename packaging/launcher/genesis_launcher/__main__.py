"""Entry point: ``GENESIS.exe`` (GUI), ``--selftest``, and the internal child modes."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path


def _setup_logging() -> None:
    from . import core
    try:
        core.logs_dir().mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=str(core.logs_dir() / "launcher.log"), level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s")
    except OSError:
        pass


def _attach_console() -> None:
    """Windowed exe: print into the console it was started from, if any."""
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):  # ATTACH_PARENT_PROCESS
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            sys.stderr = sys.stdout


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--run-service"]:
        from .service_ctl import run_service_child
        return run_service_child(argv[1:])
    if argv[:1] == ["--run-analysis"]:            # Song tab child: genesis_service analyze ...
        try:
            from genesis_service.analysis.cli import main as analyze_main
        except ImportError:
            print("genesis_service analyze: song analysis is not part of this build", file=sys.stderr)
            return 3
        return analyze_main(argv[1:])
    ap = argparse.ArgumentParser(prog="GENESIS")
    ap.add_argument("--selftest", action="store_true",
                    help="run the status checks headless, print JSON and exit (installs nothing)")
    ap.add_argument("--selftest-out", type=Path, help="also write the JSON here")
    a = ap.parse_args(argv)
    _setup_logging()
    if a.selftest:
        _attach_console()
        from .core import selftest
        rep = selftest()
        text = json.dumps(rep, indent=2)
        if a.selftest_out:
            a.selftest_out.write_text(text, encoding="utf-8")
        if sys.stdout is not None:
            print(text)
        return 0
    from .gui import run_gui
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
