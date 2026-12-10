"""packaging/*.ps1 against a fully synthetic environment (fake Bitwig, Patchbay, folders).

Nothing here reads or writes the real Bitwig, Patchbay, BML-devices, Extensions folder,
firewall or Credential Manager entry: every path and name comes from a temporary manifest.
Simulated install checks only; a real install is the user's step (docs/setup.md).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

REPO = Path(__file__).resolve().parents[2]
PKG = REPO / "packaging"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")

pytestmark = pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None,
                                reason="packaging scripts are Windows PowerShell")


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def env(tmp_path):
    root = tmp_path
    repo = root / "repo"
    (repo / "packaging" / "dist").mkdir(parents=True)
    (repo / "host" / "extension" / "build").mkdir(parents=True)
    dev = repo / "packaging" / "dist" / "GENESIS.bwdevice"
    dev.write_bytes(b"fake device v1")
    ext = repo / "host" / "extension" / "build" / "GENESIS Bridge.bwextension"
    ext.write_bytes(b"fake extension v1")

    bw = root / "Bitwig"
    (bw / "bin").mkdir(parents=True)
    (bw / "bin" / "bitwig.jar").write_bytes(b"jar")
    (bw / "bin" / "libs.jar").write_bytes(b"libs")
    (bw / "Bitwig Studio.exe").write_bytes(b"")

    pb = root / "BML-0.36.0-dev.17-windows"
    (pb / "mods" / "custom-device-registrar").mkdir(parents=True)
    (pb / "launch-bitwig.cmd").write_text("rem fake")
    (pb / "BUILD-INFO.json").write_text(json.dumps({"loader": "BML-0.36.0-dev.17-core.zip"}))
    (pb / "mods" / "custom-device-registrar" / "mod.json").write_text(
        json.dumps({"mod": {"id": "custom-device-registrar", "version": "1.3.0-dev.3"}}))

    devices = root / "BML-devices"
    st = root / "BMLstate"
    (st / "mods" / "custom-device-registrar").mkdir(parents=True)
    (st / "bml.properties").write_text("bitwig.executable=" + str(bw / "Bitwig Studio.exe").replace("\\", "\\\\").replace(":", "\\:") + "\n")
    (st / "enabled-mods.properties").write_text("mod.custom-device-registrar=true\n")
    (st / "mods" / "custom-device-registrar" / "config.json").write_text(json.dumps({"folders": [str(devices)]}))

    m = json.loads((PKG / "manifest.json").read_text(encoding="utf-8"))
    m["host"]["bitwig"]["installDir"] = str(bw)
    m["host"]["bitwig"]["processPattern"] = "^genesis-test-no-such-process$"
    m["host"]["bitwig"]["files"] = [{"path": "bin\\bitwig.jar", "sha256": sha(bw / "bin" / "bitwig.jar")},
                                    {"path": "bin\\libs.jar", "sha256": sha(bw / "bin" / "libs.jar")}]
    m["host"]["patchbay"]["installDir"] = str(pb)
    m["host"]["loopMidi"]["registryKey"] = "HKCU:\\Software\\GENESIS-pytest-does-not-exist"
    m["host"]["loopMidi"]["process"] = "genesis-test-no-such-process"
    m["host"]["apiKey"]["credentialTarget"] = "GENESIS-PYTEST/none"
    m["host"]["firewallRuleName"] = "GENESIS-pytest-no-such-rule"
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(m, indent=2), encoding="utf-8")
    common = ["-Manifest", str(manifest), "-RepoRoot", str(repo)]
    paths = ["-DeviceRoot", str(devices / "genesis"), "-ExtensionsDir", str(root / "Extensions"),
             "-PatchbayStateDir", str(st), "-StateDir", str(root / "state")]
    return {"root": root, "repo": repo, "manifest": manifest, "common": common, "paths": paths,
            "dev": dev, "ext": ext, "devices": devices, "state": root / "state", "extdir": root / "Extensions"}


def ps(script: str, *args: str) -> subprocess.CompletedProcess:
    child_env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    return subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PKG / script), *args],
                          capture_output=True, text=True, timeout=120, env=child_env)


def pin(env):
    r = ps("pin.ps1", *env["common"])
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(env["manifest"].read_text(encoding="utf-8-sig"))


def test_pin_records_hashes_and_install_refuses_unpinned(env):
    r = ps("install.ps1", *env["common"], *env["paths"])
    assert r.returncode == 1 and "not pinned" in r.stdout
    assert not (env["devices"] / "genesis").exists()
    m = pin(env)
    by_id = {c["id"]: c for c in m["components"]}
    assert by_id["device"]["sha256"] == sha(env["dev"]) and by_id["device"]["size"] == len(b"fake device v1")
    assert by_id["bridge"]["sha256"] == sha(env["ext"]) and by_id["grid"]["sha256"] is None


def test_dry_run_changes_nothing(env):
    pin(env)
    before = env["manifest"].read_bytes()
    for flag in ("-DryRun", "-WhatIf"):
        r = ps("install.ps1", *env["common"], *env["paths"], flag)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "copy" in r.stdout
    assert not (env["devices"] / "genesis").exists() and not env["extdir"].exists() and not env["state"].exists()
    assert env["manifest"].read_bytes() == before


def test_install_verify_reinstall_replace_and_uninstall(env):
    pin(env)
    r = ps("install.ps1", *env["common"], *env["paths"])
    assert r.returncode == 0, r.stdout + r.stderr
    dst_dev = env["devices"] / "genesis" / "GENESIS.bwdevice"
    dst_ext = env["extdir"] / "GENESIS Bridge.bwextension"
    assert sha(dst_dev) == sha(env["dev"]) and sha(dst_ext) == sha(env["ext"])
    rec = json.loads((env["state"] / "install-record.json").read_text(encoding="utf-8-sig"))
    assert sorted(f["id"] for f in rec["files"]) == ["bridge", "device"]
    assert "skip   grid" in r.stdout  # optional, not built

    r = ps("verify.ps1", *env["common"], *env["paths"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "hash matches manifest" in r.stdout

    r = ps("install.ps1", *env["common"], *env["paths"])
    assert r.returncode == 0 and r.stdout.count("up-to-date") == 2

    # a foreign file at the destination is backed up before replacement
    dst_dev.write_bytes(b"someone else's file")
    r = ps("install.ps1", *env["common"], *env["paths"])
    assert r.returncode == 0 and "backup" in r.stdout
    backups = list((env["state"] / "backup").rglob("GENESIS.bwdevice"))
    assert len(backups) == 1 and backups[0].read_bytes() == b"someone else's file"
    assert sha(dst_dev) == sha(env["dev"])

    r = ps("uninstall.ps1", *env["common"], *env["paths"][:4], "-StateDir", str(env["state"]), "-RestoreBackup")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not dst_ext.exists()
    assert dst_dev.read_bytes() == b"someone else's file"  # restored
    assert not (env["state"] / "install-record.json").exists()
    moved = list((env["state"] / "backup").rglob("*-uninstall/*/*"))
    assert {p.name for p in moved} >= {"GENESIS.bwdevice", "GENESIS Bridge.bwextension"}


def test_uninstall_leaves_changed_files_without_force(env):
    pin(env)
    assert ps("install.ps1", *env["common"], *env["paths"]).returncode == 0
    dst_ext = env["extdir"] / "GENESIS Bridge.bwextension"
    dst_ext.write_bytes(b"modified after install")
    r = ps("uninstall.ps1", *env["common"], *env["paths"][:4], "-StateDir", str(env["state"]))
    assert r.returncode == 1 and "changed" in r.stdout and dst_ext.exists()
    r = ps("uninstall.ps1", *env["common"], *env["paths"][:4], "-StateDir", str(env["state"]), "-Force")
    assert r.returncode == 0 and not dst_ext.exists()


def test_install_refuses_while_bitwig_runs(env):
    pin(env)
    m = json.loads(env["manifest"].read_text(encoding="utf-8-sig"))
    m["host"]["bitwig"]["processPattern"] = "^(powershell|pwsh)$"  # the script's own process matches
    env["manifest"].write_text(json.dumps(m), encoding="utf-8")
    r = ps("install.ps1", *env["common"], *env["paths"])
    assert r.returncode == 2 and "Quit Bitwig first" in r.stdout
    r = ps("uninstall.ps1", *env["common"], *env["paths"][:4], "-StateDir", str(env["state"]))
    assert r.returncode == 2
    assert not (env["devices"] / "genesis").exists()


def test_wrong_bitwig_build_and_tampered_artifact_block_install(env):
    pin(env)
    env["dev"].write_bytes(b"tampered")
    r = ps("install.ps1", *env["common"], *env["paths"])
    assert r.returncode == 1 and "manifest pins" in r.stdout
    pin(env)
    (env["root"] / "Bitwig" / "bin" / "bitwig.jar").write_bytes(b"other build")
    r = ps("install.ps1", *env["common"], *env["paths"])
    assert r.returncode == 1 and "FAIL" in r.stdout and "exact build" in r.stdout
    assert not (env["devices"] / "genesis").exists()


def test_verify_reports_api_key_source_without_value(env):
    secret = "sk-ant-pytest-" + "Q" * 40
    (env["repo"] / ".env").write_text(f"# comment\nANTHROPIC_API_KEY={secret}\n", encoding="utf-8")
    r = ps("verify.ps1", *env["common"], *env["paths"])
    assert "Anthropic API key" in r.stdout and ".env (value never shown" in r.stdout
    assert secret not in r.stdout and secret not in r.stderr
    (env["repo"] / ".env").write_text("ANTHROPIC_API_KEY=\n", encoding="utf-8")
    r = ps("verify.ps1", *env["common"], *env["paths"])
    assert "missing (will prompt on first start)" in r.stdout
    assert "Installed: GENESIS " in r.stdout and r.returncode == 1  # required device not installed


def test_manifest_and_verify_cover_six_loopmidi_ports(env):
    # 4 lanes + Monitor + the bridge controller's own input (never a lane port: feedback).
    want = ["GENESIS Monitor", "GENESIS Melody", "GENESIS Pad", "GENESIS Bass", "GENESIS Counter", "GENESIS Bridge In"]
    assert json.loads((PKG / "manifest.json").read_text(encoding="utf-8"))["host"]["loopMidi"]["ports"] == want
    r = ps("verify.ps1", *env["common"], *env["paths"])  # fake registry key: every port missing
    line = next(ln for ln in r.stdout.splitlines() if "missing in loopMIDI" in ln)
    assert "GENESIS Counter, GENESIS Bridge In" in line, r.stdout


def test_firewall_prints_only_by_default(env):
    r = ps("firewall.ps1", "-Manifest", str(env["manifest"]))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Nothing changed" in r.stdout and "New-NetFirewallRule" in r.stdout and "-LocalPort 58017" in r.stdout
    assert "-Profile Any" in r.stdout and "-Program" not in r.stdout  # same rule GENESIS.exe creates
    r = ps("firewall.ps1", "-Manifest", str(env["manifest"]), "-BitwigOnly")
    assert r.returncode == 0 and "-Program" in r.stdout and "BitwigStudioApp.exe" in r.stdout
    r = ps("firewall.ps1", "-Manifest", str(env["manifest"]), "-Remove")
    assert r.returncode == 0 and "Remove-NetFirewallRule" in r.stdout
