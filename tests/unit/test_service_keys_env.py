""".env loading, API-key lookup/prompt/Credential Manager, launcher API (spec §5, §8).

The ctypes Credential Manager layer and the dialog are mocked: the real Windows
Credential Manager is never touched, no real key is used.
"""
import json
import os
import sys
import threading
import time
import urllib.request

import pytest

from genesis_service import config as cfgmod
from genesis_service import credentials, keys, runner, settings
from genesis_service.config import ServiceConfig, load_env_file, parse_env_text

KEY = "sk-ant-api03-" + "A" * 40
KEY2 = "sk-ant-api03-" + "B" * 40


class FakeStore:
    def __init__(self, entry=None):
        self.entry = entry          # (secret, comment) or None
        self.writes = []
        self.deleted = False

    def read(self):
        return self.entry

    def write(self, secret, comment=credentials.VALID_COMMENT):
        self.writes.append(comment)
        self.entry = (secret, comment)

    def delete(self):
        existed = self.entry is not None
        self.entry, self.deleted = None, True
        return existed


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")   # records the original for undo
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setattr(cfgmod, "_DOTENV_KEYS", set())
    monkeypatch.setattr(credentials, "_active_source", None)
    monkeypatch.setattr(credentials, "_active_store", None)


# -- .env ------------------------------------------------------------------------------------
def test_parse_env_comments_quotes_blank_lines():
    text = ('# comment\n\nA=1\nexport B = two words # trailing\nC="quoted # not a comment"\n'
            "D='single'\nE=\"esc\\\"aped\\n\"\nbad line\n1X=nope\nF=\n")
    values, bad = parse_env_text(text)
    assert values == {"A": "1", "B": "two words", "C": "quoted # not a comment", "D": "single",
                      "E": 'esc"aped\n', "F": ""}
    assert bad == [8, 9]


def test_real_env_wins_and_empty_values_skipped(tmp_path):
    p = tmp_path / ".env"
    p.write_text("ANTHROPIC_API_KEY=from-file\nOTHER=x\nEMPTY=\n", encoding="utf-8")
    env = {"ANTHROPIC_API_KEY": "from-env"}
    src = load_env_file(p, env)
    assert env["ANTHROPIC_API_KEY"] == "from-env" and env["OTHER"] == "x" and "EMPTY" not in env
    assert src == {"ANTHROPIC_API_KEY": "env", "OTHER": "dotenv"}


def test_missing_env_file_is_not_an_error(tmp_path):
    assert load_env_file(tmp_path / "nope.env", {}) == {}
    with pytest.raises(FileNotFoundError):
        load_env_file(tmp_path / "nope.env", {}, required=True)


def test_env_values_never_logged(tmp_path, caplog):
    import logging
    from genesis_service.logs import configure_logging
    configure_logging(logging.INFO)
    from genesis_service.logs import log
    log.propagate = True
    p = tmp_path / ".env"
    p.write_text(f"ANTHROPIC_API_KEY={KEY}\n", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="genesis_service"):
        load_env_file(p, {})
    text = " ".join(str(getattr(r, "genesis", "")) for r in caplog.records)
    assert "dotenv:ANTHROPIC_API_KEY" in text and KEY not in text
    log.propagate = False


def test_frozen_env_lookup_next_to_exe_then_localappdata(tmp_path, monkeypatch):
    exe_dir = tmp_path / "dist"
    exe_dir.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "GENESIS.exe"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    c = cfgmod.env_file_candidates()
    assert c == [exe_dir / ".env", tmp_path / "lad" / "GENESIS" / ".env"]
    (tmp_path / "lad" / "GENESIS").mkdir(parents=True)
    (tmp_path / "lad" / "GENESIS" / ".env").write_text("ONLY_HERE=1\n", encoding="utf-8")
    env = {}
    load_env_file(None, env)
    assert env == {"ONLY_HERE": "1"}


def test_main_env_file_flag(tmp_path, capsys):
    from genesis_service.__main__ import main
    assert main(["--env-file", str(tmp_path / "missing.env"), "--port", "1"]) == 2


# -- key resolution ---------------------------------------------------------------------------
def never_prompt(reason):
    raise AssertionError("must not prompt")


def test_lookup_order_env_first():
    env = {"ANTHROPIC_API_KEY": KEY}
    r = credentials.resolve_api_key(store=FakeStore((KEY2, "")), prompt=never_prompt, environ=env)
    assert (r.provider_mode, r.source) == ("anthropic", "env") and env["ANTHROPIC_API_KEY"] == KEY
    r = credentials.resolve_api_key(dotenv_keys={"ANTHROPIC_API_KEY"}, store=None, prompt=never_prompt,
                                    environ={"ANTHROPIC_API_KEY": KEY})
    assert r.source == "dotenv" and r.label == ".env"


def test_lookup_credential_manager_then_prompt_saves():
    env = {}
    r = credentials.resolve_api_key(store=FakeStore((KEY, "")), prompt=never_prompt, environ=env)
    assert r.source == "credman" and env["ANTHROPIC_API_KEY"] == KEY
    store, env = FakeStore(None), {}
    r = credentials.resolve_api_key(store=store, prompt=lambda reason: credentials.PromptResult("save", KEY2),
                                    environ=env)
    assert r.source == "prompt" and store.entry == (KEY2, credentials.VALID_COMMENT)
    assert env["ANTHROPIC_API_KEY"] == KEY2 and "Credential Manager" in r.label


def test_offline_choice_runs_local():
    env, store = {}, FakeStore(None)
    r = credentials.resolve_api_key(store=store, prompt=lambda reason: credentials.PromptResult("offline"),
                                    environ=env)
    assert r.provider_mode == "local" and "ANTHROPIC_API_KEY" not in env and store.writes == []


def test_bad_format_never_saved():
    store = FakeStore(None)
    r = credentials.resolve_api_key(store=store, prompt=lambda reason: credentials.PromptResult("save", "sk-ant- x"),
                                    environ={})
    assert r.provider_mode == "local" and store.writes == []
    assert not credentials.check_key_format("sk-proj-abc" + "x" * 30)
    assert credentials.check_key_format(KEY)


def test_invalid_key_marked_and_reprompted_once():
    store, env = FakeStore((KEY, "")), {}
    credentials.resolve_api_key(store=store, prompt=never_prompt, environ=env)
    assert credentials.mark_active_key_invalid() is True
    assert store.entry == (KEY, credentials.INVALID_MARK)
    assert credentials.mark_active_key_invalid() is False          # no loop / no repeat writes
    prompts = []

    def prompt(reason):
        prompts.append(reason)
        return credentials.PromptResult("save", KEY2)

    r = credentials.resolve_api_key(store=store, prompt=prompt, environ={})
    assert len(prompts) == 1 and "rejected" in prompts[0]
    assert r.source == "prompt" and store.entry == (KEY2, credentials.VALID_COMMENT)


def test_auth_error_hook_marks_saved_key(monkeypatch):
    import anthropic
    import httpx2
    from genesis_service.providers import anthropic_provider as ap
    from test_llm_provider import FakeClient, request
    from genesis_service.providers.fields import allowed_field_ids
    store = FakeStore((KEY, ""))
    credentials.resolve_api_key(store=store, prompt=never_prompt, environ={})
    monkeypatch.setattr(ap, "AUTH_FAILURE_HOOKS", [credentials.mark_active_key_invalid])
    exc = anthropic.AuthenticationError("bad key", response=httpx2.Response(
        401, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")), body=None)
    with pytest.raises(Exception):
        ap.AnthropicPlanner(FakeClient(exc)).plan(request(), allowed_field_ids("rhythm"), {})
    assert store.entry[1] == credentials.INVALID_MARK


def test_set_key_forces_prompt():
    store = FakeStore((KEY, ""))
    r = credentials.resolve_api_key(store=store, force_prompt=True, environ={"ANTHROPIC_API_KEY": KEY},
                                    prompt=lambda reason: credentials.PromptResult("save", KEY2))
    assert r.source == "prompt" and store.entry[0] == KEY2


def test_forget_key_cli(monkeypatch, capsys, tmp_path):
    store = FakeStore((KEY, ""))
    monkeypatch.setattr(credentials, "default_store", lambda: store)
    env = tmp_path / ".env"
    env.write_text("# nothing\n", encoding="utf-8")
    from genesis_service.__main__ import main
    assert main(["--forget-key", "--env-file", str(env)]) == 0
    assert store.deleted and store.entry is None
    err = capsys.readouterr().err
    assert "deleted" in err and KEY not in err


def test_console_prompt_fallback():
    answers = iter(["not-a-key", KEY])
    r = credentials.console_prompt(getpass_fn=lambda _p: next(answers))
    assert r == credentials.PromptResult("save", KEY)
    assert credentials.console_prompt(getpass_fn=lambda _p: "").action == "offline"


class FakeAdvapi:
    """ctypes-level fake of advapi32 Cred* (never the real store)."""

    def __init__(self, ws):
        self.ws, self.store, self.last_error = ws, {}, 0

    def CredWriteW(self, cred_ptr, flags):
        cred = cred_ptr._obj
        import ctypes
        blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        self.store[cred.TargetName] = (blob, cred.Comment, cred.Persist, cred.Type)
        return True

    def CredReadW(self, target, typ, flags, out_ptr):
        import ctypes
        if target not in self.store:
            ctypes.set_last_error(1168)
            return False
        blob, comment, persist, t = self.store[target]
        cred = self.ws.CREDENTIALW()
        buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
        self._keep = (cred, buf)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
        cred.CredentialBlobSize = len(blob)
        cred.Comment = comment
        out_ptr._obj.contents = cred
        return True

    def CredDeleteW(self, target, typ, flags):
        import ctypes
        if self.store.pop(target, None) is None:
            ctypes.set_last_error(1168)
            return False
        return True

    def CredFree(self, ptr):
        pass


@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.WinDLL layout")
def test_windows_store_ctypes_layer_round_trip():
    ws = credentials.WindowsCredentialStore(advapi32=object())
    fake = FakeAdvapi(ws)
    ws._api = fake
    assert ws.read() is None
    ws.write(KEY)
    blob, comment, persist, typ = fake.store[credentials.CRED_TARGET]
    assert persist == ws.CRED_PERSIST_LOCAL_MACHINE == 2 and typ == 1      # never ENTERPRISE (3)
    assert ws.read() == (KEY, credentials.VALID_COMMENT)
    assert ws.delete() is True and ws.delete() is False


# -- launcher API -------------------------------------------------------------------------------
def test_keys_facade():
    assert keys.get_key_source(store=FakeStore(None)) == "missing"
    assert keys.get_key_source(store=FakeStore((KEY, credentials.INVALID_MARK))) == "missing"
    assert keys.get_key_source(store=FakeStore((KEY, ""))) == "Windows Credential Manager"
    store = FakeStore(None)
    assert keys.prompt_and_save(store=store, prompt=lambda r: credentials.PromptResult("save", KEY)) is True
    assert os.environ["ANTHROPIC_API_KEY"] == KEY and keys.get_key_source(store=store) == "env"
    assert keys.prompt_and_save(store=FakeStore(None), prompt=lambda r: credentials.PromptResult("offline")) is False
    assert keys.forget_key(store) is True


def test_service_runs_in_thread_and_stops_cleanly(tmp_path):
    settings.set_data_dir(tmp_path)
    try:
        token_path = tmp_path / "service.token"
        cfg = runner.build_config(provider="local", port=0, token_path=token_path)
        h = runner.start_service_in_thread(cfg)
        assert h.wait_ready(15), h.error
        tok = json.loads(token_path.read_text())
        req = urllib.request.Request(f"http://127.0.0.1:{tok['port']}/v1/health",
                                     headers={"Authorization": f"Bearer {tok['token']}"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert json.loads(resp.read())["schemaVersion"] == 1
        assert h.stop(15) and not token_path.exists()
    finally:
        from genesis_service import metrics
        metrics.enable(False)
        settings.set_data_dir(None)
