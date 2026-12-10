"""Stable key-management API for the GENESIS.exe launcher (never returns the key itself).

    from genesis_service import keys
    keys.get_key_source()        # "env" | ".env" | "Windows Credential Manager" | "missing"
    keys.prompt_and_save(parent) # tkinter dialog (optional parent Tk window); True if a key was saved
    keys.forget_key()            # delete the Credential Manager entry; True if one existed

Lookup order and storage rules: see genesis_service.credentials.
"""
from __future__ import annotations

import os
from typing import Any, Optional

from . import config as _config
from . import credentials


def get_key_source(store: Any = None) -> str:
    if os.environ.get(credentials.ENV_KEY):
        return ".env" if credentials.ENV_KEY in _config._DOTENV_KEYS else "env"
    store = store if store is not None else credentials.default_store()
    if store is not None:
        try:
            found = store.read()
        except credentials.CredentialStoreError:
            found = None
        if found is not None and found[1] != credentials.INVALID_MARK and credentials.check_key_format(found[0]):
            return "Windows Credential Manager"
    return "missing"


def prompt_and_save(parent: Any = None, *, store: Any = None, prompt: Optional[Any] = None) -> bool:
    """Show the key dialog; on Save store the key in Credential Manager and make it available
    to this process (os.environ). Returns False on "Run offline" / cancel / store failure."""
    store = store if store is not None else credentials.default_store()
    if prompt is not None:
        result = prompt("")
    else:
        result = credentials.tk_prompt("", parent=parent) or credentials.PromptResult("cancel")
    if result.action != "save" or not credentials.check_key_format(result.key):
        return False
    if store is None:
        return False
    try:
        store.write(result.key)
    except credentials.CredentialStoreError:
        return False
    os.environ[credentials.ENV_KEY] = result.key
    return True


def forget_key(store: Any = None) -> bool:
    return credentials.forget_key(store)
