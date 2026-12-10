"""Service deployment safety (spec §6.3, §8): loopback-only bind, token file, provider opt-in."""
import json
import os
import sys

import pytest

from genesis_service.__main__ import main, parse_args
from genesis_service.config import (
    ServiceConfig, check_bind_host, generate_token, is_loopback_host, write_token_file,
)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "[::1]", "127.0.0.2"])
def test_loopback_hosts_allowed(host):
    assert is_loopback_host(host)
    check_bind_host(host, False)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.10", "example.com", ""])
def test_non_loopback_refused_without_unsafe_flag(host):
    with pytest.raises(ValueError):
        check_bind_host(host, False)
    with pytest.raises(ValueError):
        ServiceConfig(host=host)
    check_bind_host(host, True)       # explicit unsafe flag


def test_main_refuses_public_bind(capsys):
    assert main(["--host", "0.0.0.0", "--port", "1"]) == 2
    assert "refusing" in capsys.readouterr().err


def test_provider_mode_is_explicit_opt_in():
    assert parse_args([]).provider == "local"
    assert ServiceConfig().provider_mode == "local"
    with pytest.raises(ValueError):
        ServiceConfig(provider_mode="openai")
    with pytest.raises(SystemExit):
        parse_args(["--provider", "remote"])


def test_token_random_and_file_contents(tmp_path):
    t1, t2 = generate_token(), generate_token()
    assert t1 != t2 and len(t1) >= 40
    p = write_token_file(tmp_path / "sub" / "service.token", t1, 8765)
    data = json.loads(p.read_text())
    assert data == {"schemaVersion": 1, "token": t1, "port": 8765}
    # rewriting replaces the old token
    write_token_file(p, t2, 9000)
    assert json.loads(p.read_text())["token"] == t2


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_token_file_owner_only_posix(tmp_path):
    p = write_token_file(tmp_path / "service.token", generate_token(), 1)
    assert (os.stat(p).st_mode & 0o777) == 0o600


def test_token_file_never_contains_provider_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-SECRET")
    p = write_token_file(tmp_path / "service.token", generate_token(), 1)
    assert "SECRET" not in p.read_text()
