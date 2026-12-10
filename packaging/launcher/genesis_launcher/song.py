"""Song tab logic (no tkinter here, so it is testable): run an analysis, apply it to the device.

* The analysis runs in a child process (``GENESIS.exe --run-analysis`` / ``python -m
  genesis_launcher --run-analysis``), so a slow or crashing analysis never freezes the window
  and Cancel can stop it. The child is ``genesis_service analyze`` with ``--progress-json``.
  Its result goes to a JSON file in ``%LOCALAPPDATA%\\GENESIS\\analysis\\``; progress lines
  come over stderr.
* Apply sends the ticked rows to the running service (``POST /v1/analyze/apply``), which
  writes them to the device through the GENESIS Bridge.

Nothing here sends anything off this computer.
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import core

log = logging.getLogger("genesis_launcher")

AUDIO_TYPES = (("Audio", "*.wav *.flac *.ogg *.mp3 *.aif *.aiff"), ("All files", "*.*"))
QUICK_SECONDS = 150
# stderr lines that are library chatter, not user information (kept in the launcher log only).
_NOISE = re.compile(r"mpg123|Coremltools|tflite-runtime|Tensorflow is not installed|"
                    r"onnxruntime is not installed|UserWarning|FutureWarning|warnings\.warn")

EXIT_MESSAGES = {
    2: "The file could not be analyzed (see the log above).",
    3: ("Song analysis is not installed in this GENESIS build. In the repository run:\n"
        "  .venv\\Scripts\\python -m pip install -e \".[analysis]\"\n"
        "  .venv\\Scripts\\python -m pip install --no-deps basic-pitch==0.4.0\n"
        "then start the launcher from source: .venv\\Scripts\\python -m genesis_launcher"),
}


def results_dir() -> Path:
    return core.state_dir() / "analysis"


def sweep_temp() -> None:
    """Remove temp folders (audio slice copies) of earlier runs that were killed."""
    d = results_dir()
    if d.is_dir():
        for t in d.glob("tmp-*"):
            shutil.rmtree(t, ignore_errors=True)


def stamp() -> str:
    return _dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def safe_stem(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).stem).strip("._") or "song"
    return stem[:60]


@dataclass
class Options:
    whole_song: bool = False
    notes: bool = True
    midi: bool = False

    def cli_args(self, out_json: Path, midi_path: Optional[Path]) -> List[str]:
        args = ["--full"] if self.whole_song else ["--seconds", str(QUICK_SECONDS)]
        args.append("--notes" if (self.notes or self.midi) else "--no-notes")
        if self.midi and midi_path is not None:
            args += ["--midi", str(midi_path)]
        return args + ["--out", str(out_json), "--progress-json"]


@dataclass
class Run:
    """One analysis child process. Callbacks run on the reader thread: post to a queue."""
    song: Path
    options: Options
    on_progress: Callable[[float, str], None]
    on_log: Callable[[str], None]
    on_done: Callable[[Optional[dict], Optional[str]], None]
    out_json: Path = field(init=False)
    midi_path: Optional[Path] = field(init=False, default=None)
    proc: Optional[subprocess.Popen] = field(init=False, default=None)
    cancelled: bool = field(init=False, default=False)
    tmp_dir: Path = field(init=False)

    def __post_init__(self):
        d = results_dir()
        d.mkdir(parents=True, exist_ok=True)
        sweep_temp()                                   # leftovers of a run killed earlier
        self.tmp_dir = d / f"tmp-{stamp()}-{os.getpid()}"
        base = f"{safe_stem(self.song.name)}-{stamp()}"
        self.out_json = d / f"{base}.json"
        if self.options.midi:
            self.midi_path = d / f"{base}.mid"

    def command(self) -> List[str]:
        from .service_ctl import child_command
        return child_command(["--run-analysis", str(self.song),
                              *self.options.cli_args(self.out_json, self.midi_path)])

    def start(self) -> None:
        from .service_ctl import child_env
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        env = child_env()
        env["GENESIS_ANALYSIS_TMP"] = str(self.tmp_dir)   # the audio slice copy lives only here
        self.proc = subprocess.Popen(self.command(), env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                     text=True, encoding="utf-8", errors="replace",
                                     creationflags=flags)
        threading.Thread(target=self._read, daemon=True).start()

    def cancel(self) -> None:
        self.cancelled = True
        if self.proc is not None and self.proc.poll() is None:
            if sys.platform == "win32":
                # GENESIS.exe is one-file: the real Python child sits under the bootloader.
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                self.proc.terminate()

    def _read(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        last_error = ""
        for line in self.proc.stderr:
            line = line.rstrip()
            if not line:
                continue
            handled = handle_line(line, self.on_progress, self.on_log)
            if not handled:
                log.info("analysis: %s", line[:300])
            if line.startswith("genesis_service analyze:"):
                last_error = line.split(":", 1)[1].strip()
        code = self.proc.wait()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)
        if self.cancelled:
            self.out_json.unlink(missing_ok=True)
            self.on_done(None, "Cancelled.")
            return
        if code == 0:
            try:
                self.on_done(json.loads(self.out_json.read_text(encoding="utf-8")), None)
            except (OSError, ValueError) as exc:
                self.on_done(None, f"The analysis finished but its result could not be read ({type(exc).__name__}).")
            return
        msg = EXIT_MESSAGES.get(code, f"The analysis stopped with exit code {code}.")
        self.on_done(None, f"{last_error}\n{msg}" if last_error and code != 3 else msg)


def handle_line(line: str, on_progress, on_log) -> bool:
    """Route one stderr line. Returns False for noise (logged to the file only)."""
    if line.startswith("PROGRESS "):
        try:
            p = json.loads(line[9:])
            on_progress(float(p["fraction"]), str(p["message"]))
            on_log(str(p["message"]))
            return True
        except (ValueError, KeyError, TypeError):
            return False
    if _NOISE.search(line):
        return False
    if line.startswith("genesis_service analyze:"):
        on_log(line.split(":", 1)[1].strip())
        return True
    return False


# ---- results -> rows ---------------------------------------------------------------------

def confidence_level(c: float) -> str:
    return "high" if c >= 0.6 else "medium" if c >= 0.3 else "low"


def info_rows(result: dict) -> List[Dict[str, Any]]:
    """Read-only rows (not device parameters)."""
    a = result["analysis"]
    rows = [{"label": "Tempo", "display": f"{a['tempo']['value']:.1f} bpm",
             "confidence": a["tempo"]["confidence"],
             "note": "Set this as Bitwig's project tempo (not a GENESIS setting)"},
            {"label": "Meter", "display": f"{a['meter']['value']}/4", "confidence": a["meter"]["confidence"],
             "note": "GENESIS plays 4/4 only" if a["meter"]["value"] != 4 else "4/4 is supported"}]
    n = a.get("notes") or {}
    if "noteCount" in n:
        k = n.get("keyFromNotes", {})
        rows.append({"label": "Detected notes", "display": str(n["noteCount"]),
                     "confidence": k.get("confidence", 0.0),
                     "note": f"key from notes: {k.get('label', '-')}"})
    elif n.get("skipped"):
        rows.append({"label": "Detected notes", "display": "skipped", "confidence": 0.0,
                     "note": n["skipped"]})
    return rows


def summary_text(result: dict) -> str:
    a = result["analysis"]
    lines = [f"{a['source']['fileName']}: {a['tempo']['value']:.1f} bpm, "
             f"{a['key']['detail'].get('label', '')}, genre {a['genre']['value']}, "
             f"phrase {a['phrase']['value']} bars"]
    for row in result["plan"]:
        lines.append(f"  {'[x]' if row['apply'] else '[ ]'} {row['label']}: {row['display']} "
                     f"(confidence {row['confidence']:.2f})")
    for w in a.get("warnings", []):
        lines.append(f"  ! {w}")
    return "\n".join(lines)


# ---- apply -----------------------------------------------------------------------------------

def apply_to_device(slot: int, rows: List[dict], token_path: Optional[Path] = None) -> str:
    """POST the ticked rows to the running service. Returns a message for the log.
    Raises RuntimeError with a user-facing message on failure."""
    writes = [{"paramId": r["paramId"], "value": r["normalized"]} for r in rows]
    if not writes:
        raise RuntimeError("Nothing is ticked.")
    p = token_path or (core.state_dir() / "service.token")
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RuntimeError("The GENESIS service is not running. Start it on the Status tab "
                           "(Start AI service), then press Apply again.") from None
    req = urllib.request.Request(
        f"http://127.0.0.1:{int(info['port'])}/v1/analyze/apply", method="POST",
        data=json.dumps({"slot": int(slot), "writes": writes}).encode("utf-8"),
        headers={"Authorization": f"Bearer {info['token']}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            body = json.loads(r.read().decode("utf-8"))
        return f"Sent {body.get('written', len(writes))} settings to GENESIS slot {slot}."
    except urllib.error.HTTPError as exc:
        try:
            err = json.loads(exc.read().decode("utf-8")).get("error", {})
        except Exception:
            err = {}
        if exc.code == 404:
            raise RuntimeError("The running service is older than this launcher: restart it.") from None
        raise RuntimeError(err.get("message") or f"service error {exc.code}") from None
    except (urllib.error.URLError, OSError):
        raise RuntimeError("Cannot reach the GENESIS service. Is it running?") from None


AFTER_APPLY = ("Key, scale, genre and phrase length are now set on the device. They take effect "
               "with the next New Composition. Density, grid and lane activity changed right "
               "away, like turning the knobs.")
