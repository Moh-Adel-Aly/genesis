"""Firewall block rule for TCP 58017, added or removed through the normal Windows UAC prompt.

Bitwig's RemoteSocket (used by the GENESIS Bridge) listens on every network interface.
One inbound block rule stops other computers from reaching it; Windows Firewall does not
filter loopback, so GENESIS on this PC keeps working.

The launcher itself never runs elevated. For the one step that needs admin rights it asks
Windows (ShellExecuteExW, verb "runas") to start ``cmd.exe`` running two ``netsh`` commands:
delete the rule with exactly our name (idempotent re-add), then add it. Windows shows its
UAC prompt and the user decides; nothing here bypasses or answers that prompt. Only the
fixed rule name is ever passed to netsh, so other rules are never touched.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

RULE_NAME = "GENESIS - block inbound TCP 58017"
PORT = 58017
ERROR_CANCELLED = 1223  # the user clicked "No" on the UAC prompt
_SAFE_NAME = re.compile(r"^[A-Za-z0-9 ._()\-]{1,80}$")

EXPLAIN_ADD = ("Windows will ask for permission to add a firewall rule that blocks other computers "
               "from reaching GENESIS. Click Yes.\n\n"
               "GENESIS on this PC keeps working: the rule only affects connections from other computers.")
EXPLAIN_REMOVE = ("Windows will ask for permission to remove the GENESIS firewall rule "
                  f"(\"{RULE_NAME}\"). Click Yes. No other firewall rule is touched.")
SKIPPED_TEXT = "Skipped: other computers on your network can reach port 58017. Click 'Add firewall rule'."


def _check_name(name: str) -> str:
    if not _SAFE_NAME.match(name or ""):
        raise ValueError(f"refusing unexpected firewall rule name: {name!r}")
    return name


def _check_port(port: int) -> int:
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError(f"bad port {port}")
    return port


def system32() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"


# ---- command construction (pure)

def netsh_add_args(name: str = RULE_NAME, port: int = PORT) -> list[str]:
    return ["advfirewall", "firewall", "add", "rule", f"name={_check_name(name)}", "dir=in", "action=block",
            "protocol=TCP", f"localport={_check_port(port)}", "profile=any"]


def netsh_delete_args(name: str = RULE_NAME) -> list[str]:
    return ["advfirewall", "firewall", "delete", "rule", f"name={_check_name(name)}"]


def netsh_show_args(name: str = RULE_NAME) -> list[str]:
    return ["advfirewall", "firewall", "show", "rule", f"name={_check_name(name)}"]


def _cmdline(args: list[str]) -> str:
    """netsh arguments as one command-line string; name=... quoted (it contains spaces)."""
    out = []
    for a in args:
        if a.startswith("name="):
            a = f'name="{a[5:]}"'
        out.append(a)
    return " ".join(out)


def elevated_command(op: str, name: str = RULE_NAME, port: int = PORT) -> tuple[str, str]:
    """(file, parameters) for ShellExecuteExW. op 'add': delete same-name rule, then add
    (exit code = the add's). op 'remove': delete only that name."""
    netsh = str(system32() / "netsh.exe")
    delete = f'"{netsh}" {_cmdline(netsh_delete_args(name))}'
    if op == "add":
        inner = f'{delete} >nul 2>&1 & "{netsh}" {_cmdline(netsh_add_args(name, port))}'
    elif op == "remove":
        inner = delete
    else:
        raise ValueError(op)
    return str(system32() / "cmd.exe"), f'/d /s /c "{inner}"'


# ---- running

@dataclass
class ElevateResult:
    status: str                 # done | cancelled | failed
    exit_code: Optional[int] = None
    error: Optional[int] = None


def shell_execute_runas(file: str, params: str, timeout_ms: int = 120_000) -> ElevateResult:
    """Start ``file params`` via the UAC prompt (verb runas, hidden window) and wait for it."""
    if sys.platform != "win32":
        return ElevateResult("failed", error=-1)
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                    ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    SEE_MASK_NOCLOSEPROCESS, SEE_MASK_NOASYNC, SW_HIDE = 0x40, 0x100, 0
    info = SHELLEXECUTEINFOW(cbSize=ctypes.sizeof(SHELLEXECUTEINFOW), fMask=SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC,
                             hwnd=None, lpVerb="runas", lpFile=file, lpParameters=params,
                             lpDirectory=str(system32()), nShow=SW_HIDE)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.get_last_error()
        return interpret_shell_error(err)
    if not info.hProcess:
        return ElevateResult("failed", error=0)
    try:
        if kernel32.WaitForSingleObject(info.hProcess, timeout_ms) != 0:
            return ElevateResult("failed", error=258)  # WAIT_TIMEOUT
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return ElevateResult("done", exit_code=int(code.value))
    finally:
        kernel32.CloseHandle(info.hProcess)


def interpret_shell_error(err: int) -> ElevateResult:
    return ElevateResult("cancelled" if err == ERROR_CANCELLED else "failed", error=err)


def rule_present(name: str = RULE_NAME, run: Callable = subprocess.run) -> Optional[bool]:
    """Non-elevated read-only query; None when it cannot be determined."""
    if sys.platform != "win32" and run is subprocess.run:
        return None
    try:
        r = run([str(system32() / "netsh.exe"), *netsh_show_args(name)], capture_output=True, text=True,
                timeout=15, creationflags=0x08000000 if sys.platform == "win32" else 0)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.returncode == 0 and name in (r.stdout or "")


# ---- flows (pure orchestration; UI and OS calls injected)

@dataclass
class Outcome:
    state: str     # present | added | removed | absent | skipped | cancelled | failed
    message: str
    level: str     # OK | WARN | FAIL


def ensure_rule(*, present: Callable[[], Optional[bool]], confirm: Callable[[], bool],
                elevate: Callable[[str, str], ElevateResult] = shell_execute_runas,
                name: str = RULE_NAME, port: int = PORT) -> Outcome:
    if present():
        return Outcome("present", "Firewall rule already in place.", "OK")
    if not confirm():
        return Outcome("skipped", SKIPPED_TEXT, "WARN")
    res = elevate(*elevated_command("add", name, port))
    if res.status == "cancelled":
        return Outcome("cancelled", SKIPPED_TEXT, "WARN")
    if res.status != "done":
        return Outcome("failed", f"Could not start the firewall step (error {res.error}). "
                                 "Advanced: packaging\\firewall.ps1.", "FAIL")
    if present():
        return Outcome("added", "Firewall rule added: other computers can no longer reach port 58017.", "OK")
    return Outcome("failed", f"The firewall rule was not created (netsh exit {res.exit_code}).", "FAIL")


def remove_rule(*, present: Callable[[], Optional[bool]], confirm: Callable[[], bool],
                elevate: Callable[[str, str], ElevateResult] = shell_execute_runas,
                name: str = RULE_NAME) -> Outcome:
    if not present():
        return Outcome("absent", "No GENESIS firewall rule to remove.", "OK")
    if not confirm():
        return Outcome("skipped", "Firewall rule kept.", "OK")
    res = elevate(*elevated_command("remove", name))
    if res.status == "cancelled":
        return Outcome("cancelled", "Firewall rule kept (Windows permission was not given).", "WARN")
    if res.status != "done":
        return Outcome("failed", f"Could not start the firewall step (error {res.error}).", "FAIL")
    if present():
        return Outcome("failed", f"The firewall rule is still there (netsh exit {res.exit_code}).", "FAIL")
    return Outcome("removed", "GENESIS firewall rule removed.", "OK")


def check_detail(present: Optional[bool], skipped: bool) -> Optional[tuple[str, str]]:
    """(status, detail) for the checklist row; None when it cannot be determined (row hidden)."""
    if present is None:
        return None
    if present:
        return "OK", "present: other computers cannot reach port 58017 (this PC still can)"
    if skipped:
        return "WARN", SKIPPED_TEXT
    return "WARN", "absent: click 'Add firewall rule' (Windows asks for permission once)"
