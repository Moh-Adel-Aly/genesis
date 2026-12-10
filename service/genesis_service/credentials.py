"""Anthropic API key resolution for ``--provider anthropic`` (spec §5, §8).

Lookup order (first non-empty wins):

1. real environment variable ``ANTHROPIC_API_KEY``;
2. repo-root ``.env`` (loaded into the process environment by
   :func:`genesis_service.config.load_env_file` before this runs; real env wins);
3. Windows Credential Manager, generic credential ``GENESIS/ANTHROPIC_API_KEY``,
   persisted with ``CRED_PERSIST_LOCAL_MACHINE`` (Win32 docs: visible to this user's
   logon sessions on this computer only, not roaming). ENTERPRISE (roaming)
   persistence is never used;
4. interactive prompt (tkinter dialog with masked entry, Show, Save, Run offline;
   console ``getpass`` fallback). "Save" stores the key in Credential Manager;
   "Run offline" starts the local (non-AI) provider.

A key the provider rejects (HTTP 401 / ``AuthenticationError``) is marked invalid
in its Credential Manager entry (the entry's Comment becomes ``invalid``; the key
itself is not rewritten elsewhere). The next start treats an invalid entry as
missing and prompts again - at most once per start, never in a loop.

The key value is never logged, printed or written anywhere except Credential
Manager and this process's own environment (so the SDK finds it). Status lines
only name the source: ``env``, ``.env``, ``Windows Credential Manager``.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .logs import log_event

ENV_KEY = "ANTHROPIC_API_KEY"
CRED_TARGET = "GENESIS/ANTHROPIC_API_KEY"
INVALID_MARK = "invalid"
VALID_COMMENT = "GENESIS companion service"
KEY_RE = re.compile(r"sk-ant-\S+")

SOURCE_LABELS = {"env": "env", "dotenv": ".env", "credman": "Windows Credential Manager",
                 "prompt": "Windows Credential Manager (saved now)", "session": "prompt (this session only)"}


def check_key_format(key: str) -> bool:
    """Basic shape check only: starts with ``sk-ant-``, no whitespace, sane length."""
    return isinstance(key, str) and 20 <= len(key) <= 512 and KEY_RE.fullmatch(key) is not None


# -- Windows Credential Manager via ctypes (advapi32) ---------------------------------------
class CredentialStoreError(Exception):
    pass


class WindowsCredentialStore:
    """Generic credentials through advapi32 CredWriteW / CredReadW / CredDeleteW / CredFree."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2      # this user, this computer, not roaming
    ERROR_NOT_FOUND = 1168

    def __init__(self, advapi32=None):
        import ctypes
        from ctypes import wintypes
        self._ctypes = ctypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
                        ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                        ("LastWritten", FILETIME), ("CredentialBlobSize", wintypes.DWORD),
                        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
                        ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

        self.CREDENTIALW = CREDENTIALW
        if advapi32 is None:
            advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
            advapi32.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
            advapi32.CredWriteW.restype = wintypes.BOOL
            advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                           ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
            advapi32.CredReadW.restype = wintypes.BOOL
            advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
            advapi32.CredDeleteW.restype = wintypes.BOOL
            advapi32.CredFree.argtypes = [ctypes.c_void_p]
            advapi32.CredFree.restype = None
        self._api = advapi32

    def _last_error(self) -> int:
        return self._ctypes.get_last_error()

    def read(self, target: str = CRED_TARGET):
        """Returns (secret, comment) or None when the entry does not exist."""
        ctypes = self._ctypes
        ptr = ctypes.POINTER(self.CREDENTIALW)()
        if not self._api.CredReadW(target, self.CRED_TYPE_GENERIC, 0, ctypes.byref(ptr)):
            if self._last_error() == self.ERROR_NOT_FOUND:
                return None
            raise CredentialStoreError("CredReadW failed")
        try:
            cred = ptr.contents
            blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
            return blob.decode("utf-16-le"), (cred.Comment or "")
        finally:
            self._api.CredFree(ptr)

    def write(self, secret: str, comment: str = VALID_COMMENT, target: str = CRED_TARGET) -> None:
        ctypes = self._ctypes
        blob = secret.encode("utf-16-le")
        buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
        cred = self.CREDENTIALW()
        cred.Type = self.CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.Comment = comment
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = self.CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "GENESIS"
        if not self._api.CredWriteW(ctypes.byref(cred), 0):
            raise CredentialStoreError("CredWriteW failed")

    def delete(self, target: str = CRED_TARGET) -> bool:
        if self._api.CredDeleteW(target, self.CRED_TYPE_GENERIC, 0):
            return True
        if self._last_error() == self.ERROR_NOT_FOUND:
            return False
        raise CredentialStoreError("CredDeleteW failed")


def default_store():
    if sys.platform != "win32":
        return None
    try:
        return WindowsCredentialStore()
    except (OSError, AttributeError):
        return None


# -- prompt ------------------------------------------------------------------------------
@dataclass(frozen=True)
class PromptResult:
    action: str                  # "save" | "offline" | "cancel"
    key: str = ""


def tk_prompt(reason: str = "", parent: Any = None) -> Optional[PromptResult]:
    """Masked tkinter dialog. ``parent``: an existing Tk window (launcher) to host it as a
    modal Toplevel. Returns None if tkinter/display is unavailable."""
    try:
        import tkinter as tk
        root = tk.Toplevel(parent) if parent is not None else tk.Tk()
    except Exception:
        return None
    result = {"r": PromptResult("cancel")}
    root.title("GENESIS - Anthropic API key")
    root.resizable(False, False)
    tk.Label(root, justify="left", wraplength=420, text=(
        (reason + "\n\n" if reason else "")
        + "Paste your Anthropic API key (starts with sk-ant-). Save stores it in Windows "
          "Credential Manager for this user on this PC only.")).pack(padx=12, pady=(12, 6), anchor="w")
    var = tk.StringVar()
    entry = tk.Entry(root, textvariable=var, show="*", width=56)
    entry.pack(padx=12, pady=4)
    entry.focus_set()
    msg = tk.Label(root, text="", fg="#a00")
    msg.pack(padx=12, anchor="w")
    row = tk.Frame(root)
    row.pack(padx=12, pady=(6, 12), fill="x")

    def toggle():
        entry.configure(show="" if entry.cget("show") else "*")

    def save(_event=None):
        key = var.get().strip()
        if not check_key_format(key):
            msg.configure(text="That does not look like an Anthropic key (sk-ant-..., no spaces).")
            return
        result["r"] = PromptResult("save", key)
        root.destroy()

    def offline():
        result["r"] = PromptResult("offline")
        root.destroy()

    tk.Button(row, text="Show", command=toggle).pack(side="left")
    tk.Button(row, text="Run offline (no AI)", command=offline).pack(side="right")
    tk.Button(row, text="Save", command=save).pack(side="right", padx=6)
    root.bind("<Return>", save)
    root.protocol("WM_DELETE_WINDOW", offline)
    if parent is not None:
        root.transient(parent)
        root.grab_set()
        parent.wait_window(root)
    else:
        root.mainloop()
    return result["r"]


def console_prompt(reason: str = "", *, input_fn=input, getpass_fn=None) -> PromptResult:
    import getpass
    getpass_fn = getpass_fn or getpass.getpass
    if reason:
        print(reason, file=sys.stderr)
    print("Paste your Anthropic API key (input hidden), or press Enter to run offline (no AI).",
          file=sys.stderr)
    for _ in range(3):
        try:
            key = getpass_fn("API key: ").strip()
        except (EOFError, KeyboardInterrupt):
            return PromptResult("offline")
        if not key:
            return PromptResult("offline")
        if check_key_format(key):
            return PromptResult("save", key)
        print("That does not look like an Anthropic key (sk-ant-..., no spaces).", file=sys.stderr)
    return PromptResult("offline")


def default_prompt(reason: str = "") -> PromptResult:
    r = tk_prompt(reason)
    if r is not None:
        return r
    if sys.stdin is not None and sys.stdin.isatty():
        return console_prompt(reason)
    return PromptResult("offline")      # no display, no console: never block a headless start


# -- resolution ----------------------------------------------------------------------------
@dataclass(frozen=True)
class KeyResolution:
    provider_mode: str           # "anthropic" | "local"
    source: str                  # env | dotenv | credman | prompt | session | offline | none

    @property
    def label(self) -> str:
        return SOURCE_LABELS.get(self.source, self.source)


_active_source: Optional[str] = None
_active_store = None


def resolve_api_key(*, dotenv_keys=frozenset(), store=None, prompt: Callable[[str], PromptResult] = None,
                    force_prompt: bool = False, environ=None, interactive: bool = True) -> KeyResolution:
    """Find the key (env -> .env -> Credential Manager -> prompt) and put it in ``environ``.

    ``dotenv_keys``: names loaded from .env by load_env_file (to label the source).
    Returns the provider mode to run with ("local" when the user chose offline).
    """
    global _active_source, _active_store
    env = os.environ if environ is None else environ
    prompt = prompt or default_prompt
    reason = ""
    if not force_prompt:
        if env.get(ENV_KEY):
            src = "dotenv" if ENV_KEY in dotenv_keys else "env"
            _active_source, _active_store = src, None
            return KeyResolution("anthropic", src)
        if store is not None:
            try:
                found = store.read()
            except CredentialStoreError:
                found = None
                log_event("credential_store_unavailable", logging.WARNING)
            if found is not None:
                secret, comment = found
                if comment == INVALID_MARK:
                    reason = "The saved Anthropic API key was rejected last time. Enter a new key."
                elif check_key_format(secret):
                    env[ENV_KEY] = secret
                    _active_source, _active_store = "credman", store
                    return KeyResolution("anthropic", "credman")
    if not interactive:
        return KeyResolution("local", "none")
    result = prompt(reason)
    if result.action != "save" or not check_key_format(result.key):
        _active_source, _active_store = None, None
        return KeyResolution("local", "offline")
    env[ENV_KEY] = result.key
    if store is not None:
        try:
            store.write(result.key)
            _active_source, _active_store = "credman", store
            return KeyResolution("anthropic", "prompt")
        except CredentialStoreError:
            log_event("credential_store_write_failed", logging.WARNING)
    _active_source, _active_store = "session", None
    return KeyResolution("anthropic", "session")


def forget_key(store=None) -> bool:
    store = store if store is not None else default_store()
    if store is None:
        return False
    return store.delete()


def mark_active_key_invalid() -> bool:
    """Called on a provider authentication error (401). Never prompts from a worker thread."""
    global _active_source
    if _active_source == "credman" and _active_store is not None:
        try:
            found = _active_store.read()
            if found is not None and found[1] != INVALID_MARK:
                _active_store.write(found[0], comment=INVALID_MARK)
            log_event("api_key_marked_invalid", logging.WARNING, source="credman")
            _active_source = "credman-invalid"
            return True
        except CredentialStoreError:
            return False
    if _active_source in ("env", "dotenv"):
        log_event("api_key_rejected", logging.WARNING, source=SOURCE_LABELS[_active_source])
    return False
