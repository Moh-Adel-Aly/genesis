"""GENESIS.exe launcher: non-GUI logic against fake folders (simulated; no real install).

Status checks, install plan/execute (hash verify, backup, refusal while Bitwig runs),
API key source (never the value), bundle staging, model/metrics glue, service_api fallbacks.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import sys
import types

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "packaging" / "launcher"))
from genesis_launcher import core, firewall, models, service_api  # noqa: E402
import stage_bundle  # noqa: E402

# Four lane ports + Monitor + the GENESIS Bridge controller's own MIDI input (a lane port as
# bridge input would feed GENESIS's output back into it; without an input the controller stays inactive).
PORTS = ["GENESIS Monitor", "GENESIS Melody", "GENESIS Pad", "GENESIS Bass", "GENESIS Counter", "GENESIS Bridge In"]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def fake(tmp_path):
    bw = tmp_path / "Bitwig"
    (bw / "bin").mkdir(parents=True)
    (bw / "bin" / "bitwig.jar").write_bytes(b"jar")
    (bw / "bin" / "libs.jar").write_bytes(b"libs")
    pb = tmp_path / "BML-0.36.0-dev.17-windows"
    (pb / "mods" / "custom-device-registrar").mkdir(parents=True)
    (pb / "launch-bitwig.cmd").write_text("rem")
    (pb / "BUILD-INFO.json").write_text(json.dumps({"loader": "BML-0.36.0-dev.17-core.zip"}))
    (pb / "mods" / "custom-device-registrar" / "mod.json").write_text(json.dumps({"mod": {"version": "1.3.0-dev.3"}}))
    st = tmp_path / "BML"
    (st / "mods" / "custom-device-registrar").mkdir(parents=True)
    exe = str(bw / "Bitwig Studio.exe")
    (st / "bml.properties").write_text("bitwig.executable=" + exe.replace("\\", "\\\\").replace(":", "\\:") + "\n")
    (st / "enabled-mods.properties").write_text("mod.custom-device-registrar=true\n")
    devices = tmp_path / "BML-devices"
    (st / "mods" / "custom-device-registrar" / "config.json").write_text(json.dumps({"folders": [str(devices)]}))

    bundle_root = tmp_path / "bundle"
    (bundle_root / "artifacts").mkdir(parents=True)
    (bundle_root / "artifacts" / "GENESIS.bwdevice").write_bytes(b"device v2")
    (bundle_root / "artifacts" / "GENESIS Bridge.bwextension").write_bytes(b"bridge v2")
    m = json.loads((REPO / "packaging" / "manifest.json").read_text(encoding="utf-8-sig"))
    m["bundle"] = True
    m["host"]["bitwig"]["files"] = [{"path": "bin\\bitwig.jar", "sha256": sha(bw / "bin" / "bitwig.jar")},
                                    {"path": "bin\\libs.jar", "sha256": sha(bw / "bin" / "libs.jar")}]
    for c in m["components"]:
        name = Path(c["destination"].replace("\\", "/")).name
        f = bundle_root / "artifacts" / name
        if f.exists():
            c.update(bundled=True, bundledFile=f"artifacts/{name}", sha256=sha(f))
        else:
            c.update(bundled=False, bundledFile=None, sha256=None)
    (bundle_root / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    bundle = core.Bundle.load(bundle_root)
    paths = core.Paths(repo_root=tmp_path / "repo", documents=tmp_path / "Docs", local_appdata=tmp_path / "LAD",
                       device_root=devices / "genesis", extensions_dir=tmp_path / "Docs" / "Bitwig Studio" / "Extensions",
                       bitwig_dir=bw, patchbay_dir=pb, patchbay_state_dir=st, state_dir=tmp_path / "LAD" / "GENESIS",
                       dotenv=tmp_path / "repo" / ".env")
    return types.SimpleNamespace(root=tmp_path, bundle=bundle, paths=paths, bw=bw, pb=pb, st=st)


def checks(fake, **kw):
    kw.setdefault("processes", [])
    kw.setdefault("midi_names", lambda: ([p + f" {i}" for i, p in enumerate(PORTS)], "MIDI"))
    kw.setdefault("key_source", "saved on this PC")
    kw.setdefault("firewall", lambda name: None)
    kw.setdefault("firewall_skipped", False)
    return {c.id: c for c in core.run_checks(fake.bundle, fake.paths, **kw)}


# ------------------------------------------------------------------------------- checks

def test_status_checks_all_green_on_fake_host(fake):
    c = checks(fake)
    for cid in ("bitwig", "patchbay", "patchbay_bitwig", "framework", "device_folder", "loopmidi", "api_key"):
        assert c[cid].status == "OK", (cid, c[cid])
    assert c["installed_device"].status == "FAIL" and c["installed_bridge"].status == "INFO"
    assert c["bitwig_running"].detail == "no" and "firewall" not in c


def test_status_checks_report_problems(fake):
    (fake.bw / "bin" / "bitwig.jar").write_bytes(b"6.1.8")
    (fake.st / "enabled-mods.properties").write_text("mod.custom-device-registrar=false\n")
    (fake.st / "mods" / "custom-device-registrar" / "config.json").write_text(json.dumps({"folders": ["D:\\other"]}))
    c = checks(fake, midi_names=lambda: (["GENESIS Pad 1", "Some Synth"], "MIDI"), key_source=core.KEY_MISSING,
               processes=["BitwigStudioApp.exe", "explorer.exe"], firewall=lambda name: False)
    assert c["bitwig"].status == "FAIL" and "not exactly 6.1.7 or 6.1.10" in c["bitwig"].detail
    assert "patchbay_map" not in c
    assert c["framework"].status == "FAIL" and c["device_folder"].status == "WARN"
    assert c["loopmidi"].status == "FAIL" and "GENESIS Bridge In" in c["loopmidi"].detail
    assert c["loopmidi_optional"].detail.startswith("1 of 5 present")
    assert c["api_key"].status == "INFO" and c["bitwig_running"].detail == "BitwigStudioApp.exe"
    assert c["firewall"].status == "WARN"


def test_bitwig_6110_needs_the_patchbay_map(fake):
    h = fake.bundle.manifest["host"]["bitwig"]
    later = h["alsoSupported"][0]
    later["files"], h["files"] = h["files"], [{"path": "bin\\bitwig.jar", "sha256": "0" * 64}]
    c = checks(fake)
    assert c["bitwig"].status == "OK" and c["bitwig"].label == "Bitwig Studio 6.1.10"
    assert c["patchbay_map"].status == "FAIL" and "Import Map" in c["patchbay_map"].detail
    pack = fake.pb / "maps" / "windows-6.1.10-map1"
    pack.mkdir(parents=True)
    (pack / "map.json").write_text(json.dumps({"target_build_key": "windows-6.1.10"}))
    assert checks(fake)["patchbay_map"].status == "OK"


def test_manifest_supports_bitwig_6110_with_same_libs(fake):
    m = json.loads((REPO / "packaging" / "manifest.json").read_text(encoding="utf-8-sig"))
    versions = [v["version"] for v in core.bitwig_versions(m["host"])]
    assert versions == ["6.1.7", "6.1.10"]
    assert m["host"]["bitwig"]["alsoSupported"][0]["patchbayMap"] == "windows-6.1.10"


def test_manifest_requires_only_the_bridge_port(fake):
    m = json.loads((REPO / "packaging" / "manifest.json").read_text(encoding="utf-8-sig"))
    assert m["host"]["loopMidi"]["ports"] == ["GENESIS Bridge In"]
    assert m["host"]["loopMidi"]["ports"] + m["host"]["loopMidi"]["optionalPorts"] == PORTS[-1:] + PORTS[:-1]


def test_missing_bridge_input_port_is_reported(fake):
    lanes = [p for p in PORTS if p != "GENESIS Bridge In"]
    c = checks(fake, midi_names=lambda: ([p + f" {i}" for i, p in enumerate(lanes)], "MIDI"))
    assert c["loopmidi"].status == "FAIL" and c["loopmidi"].detail.startswith("missing: GENESIS Bridge In")
    c = checks(fake)
    assert c["loopmidi"].status == "OK" and c["loopmidi_optional"].detail.startswith("5 of 5 present")


def test_test_ports_are_optional(fake):
    c = checks(fake, midi_names=lambda: (["GENESIS Bridge In 0"], "MIDI"))
    assert c["loopmidi"].status == "OK"
    assert c["loopmidi_optional"].status == "INFO" and c["loopmidi_optional"].detail.startswith("0 of 5 present")


def test_patchbay_missing_and_midi_unavailable(fake, monkeypatch):
    fake.paths.patchbay_dir = None
    monkeypatch.setattr(core, "loopmidi_registry_ports", lambda key: None)
    c = checks(fake, midi_names=lambda: (None, "unavailable"))
    assert c["patchbay"].status == "FAIL" and c["framework"].status == "FAIL"
    assert c["loopmidi"].status == "WARN" and "cannot list" in c["loopmidi"].detail


def test_port_present_and_process_matching():
    assert core.port_present("GENESIS Pad", ["GENESIS Pad 2"])
    assert core.port_present("GENESIS Pad", ["GENESIS Pad"])
    assert not core.port_present("GENESIS Pad", ["GENESIS Pad Extra"])
    names = ["Bitwig Studio.exe", "BitwigAudioEngine-X64-AVX2.exe", "notepad.exe", "MyBitwigTool.exe"]
    assert core.bitwig_running("^Bitwig", names) == ["Bitwig Studio.exe", "BitwigAudioEngine-X64-AVX2.exe"]


def test_find_patchbay_in_extra_root(tmp_path):
    m = json.loads((REPO / "packaging" / "manifest.json").read_text(encoding="utf-8-sig"))
    m["host"]["patchbay"]["installDir"] = str(tmp_path / "nope")
    pb = tmp_path / "dl" / "BML-0.37.0-windows"
    pb.mkdir(parents=True)
    (pb / "launch-bitwig.cmd").write_text("rem")
    assert core.find_patchbay(m, roots=[tmp_path / "dl"]) == pb
    assert core.find_patchbay(m, roots=[tmp_path / "empty"]) is None


# ------------------------------------------------------------------------------- api key

def test_api_key_source_order_and_no_value(fake):
    m = fake.bundle.manifest
    secret = "sk-ant-launcher-test-" + "Z" * 30
    assert core.api_key_source(m, fake.paths, environ={"ANTHROPIC_API_KEY": secret}, saved=lambda t: True) == "env"
    fake.paths.dotenv.parent.mkdir(parents=True)
    fake.paths.dotenv.write_text(f'export ANTHROPIC_API_KEY="{secret}"\n', encoding="utf-8")
    assert core.api_key_source(m, fake.paths, environ={}, saved=lambda t: True) == ".env"
    fake.paths.dotenv.write_text("ANTHROPIC_API_KEY=\n# ANTHROPIC_API_KEY=old\n", encoding="utf-8")
    seen = []
    assert core.api_key_source(m, fake.paths, environ={}, saved=lambda t: seen.append(t) or True) == "saved on this PC"
    assert seen == ["GENESIS/ANTHROPIC_API_KEY"]
    assert core.api_key_source(m, fake.paths, environ={}, saved=lambda t: False) == core.KEY_MISSING


# ------------------------------------------------------------------------------- install

def test_install_copies_verifies_and_records(fake):
    plan = core.plan_install(fake.bundle, fake.paths)
    assert [(a.id, a.action) for a in plan.actions] == [("device", "copy"), ("bridge", "copy")]
    assert plan.skipped and "Grid" in plan.skipped[0] and not plan.errors
    lines = core.execute_install(plan, fake.bundle, fake.paths, processes=["explorer.exe"])
    dev = fake.paths.device_root / "GENESIS.bwdevice"
    assert dev.read_bytes() == b"device v2" and len(lines) == 2
    rec = json.loads((fake.paths.state_dir / "install-record.json").read_text(encoding="utf-8"))
    assert [f["id"] for f in rec["files"]] == ["bridge", "device"] and rec["installedBy"] == "GENESIS.exe"
    again = core.plan_install(fake.bundle, fake.paths)
    assert {a.action for a in again.actions} == {"up-to-date"}
    c = checks(fake)
    assert c["installed_device"].status == "OK" and c["installed_bridge"].status == "OK"


def test_install_backs_up_a_different_file(fake):
    dev = fake.paths.device_root / "GENESIS.bwdevice"
    dev.parent.mkdir(parents=True)
    dev.write_bytes(b"device v1")
    plan = core.plan_install(fake.bundle, fake.paths, only=["device"])
    assert plan.actions[0].action == "replace"
    core.execute_install(plan, fake.bundle, fake.paths, processes=[], now=dt.datetime(2026, 12, 10, 12, 0, 0))
    backup = fake.paths.state_dir / "backup" / "20261210-120000" / "device" / "GENESIS.bwdevice"
    assert backup.read_bytes() == b"device v1" and dev.read_bytes() == b"device v2"
    rec = json.loads((fake.paths.state_dir / "install-record.json").read_text(encoding="utf-8"))
    assert rec["files"][0]["backup"] == str(backup)


def test_install_refused_while_bitwig_runs(fake):
    plan = core.plan_install(fake.bundle, fake.paths)
    with pytest.raises(core.InstallRefused, match="Close Bitwig"):
        core.execute_install(plan, fake.bundle, fake.paths, processes=["BitwigStudioApp.exe"])
    with pytest.raises(core.InstallRefused):
        core.execute_install(plan, fake.bundle, fake.paths, processes=["Bitwig Studio.exe"])
    assert not fake.paths.device_root.exists() and not fake.paths.state_dir.exists()


def test_damaged_or_missing_required_artifact_blocks_install(fake):
    (fake.bundle.root / "artifacts" / "GENESIS.bwdevice").write_bytes(b"corrupted")
    plan = core.plan_install(fake.bundle, fake.paths)
    assert plan.errors and "damaged" in plan.errors[0]
    with pytest.raises(core.InstallRefused):
        core.execute_install(plan, fake.bundle, fake.paths, processes=[])
    (fake.bundle.root / "artifacts" / "GENESIS.bwdevice").unlink()
    plan = core.plan_install(fake.bundle, fake.paths)
    assert "not included in this GENESIS.exe" in plan.errors[0]
    assert not fake.paths.device_root.exists()


def test_firewall_text_and_selftest(fake, monkeypatch):
    t = core.firewall_instructions(fake.bundle.manifest, fake.paths)
    assert 'netsh advfirewall firewall add rule name="GENESIS - block inbound TCP 58017"' in t
    assert "localport=58017" in t and "Run as administrator" in t and "loopback" in t
    monkeypatch.setattr(core, "midi_input_names", lambda: (PORTS, "MIDI"))
    monkeypatch.setattr(core, "credential_saved", lambda t: False)
    monkeypatch.setattr(core, "firewall_rule_present", lambda n: None)
    monkeypatch.setattr(core, "list_processes", lambda: [])
    rep = core.selftest(fake.bundle, fake.paths)
    json.dumps(rep)
    assert {c["id"]: c["bundled"] for c in rep["components"]} == {"device": True, "bridge": True, "grid": False}
    assert [p["action"] for p in rep["install_plan"]] == ["copy", "copy"]
    assert not fake.paths.device_root.exists()  # selftest never installs


def test_stage_bundle_marks_missing_artifacts(tmp_path):
    dev_dir = tmp_path / "device-out"
    dev_dir.mkdir()
    (dev_dir / "GENESIS.bwdevice").write_bytes(b"dev")
    bridge = tmp_path / "GENESIS Bridge.bwextension"
    bridge.write_bytes(b"br")
    doc = tmp_path / "setup.md"
    doc.write_text("# setup")
    m = stage_bundle.stage(tmp_path / "out", {"device": dev_dir, "bridge": bridge, "grid": tmp_path / "nope"},
                           docs=(doc,))
    by = {c["id"]: c for c in m["components"]}
    assert by["device"]["bundled"] and by["device"]["sha256"] == hashlib.sha256(b"dev").hexdigest()
    assert by["bridge"]["bundledFile"] == "artifacts/GENESIS Bridge.bwextension"
    assert by["grid"]["bundled"] is False and by["grid"]["sha256"] is None
    b = core.Bundle.load(tmp_path / "out")
    assert b.is_bundle and (tmp_path / "out" / "docs" / "setup.md").exists()


# ------------------------------------------------------------------------------- models glue

def test_dropdown_labels_and_prices():
    labels = [models.dropdown_label(m) for m in models.MODELS]
    assert labels[0].startswith("Opus 5.5") and "$4 / $20" in labels[0]
    assert "$2 / $10" in labels[1] and "$0.10 / $0.50" in labels[2] and "free" in labels[3]
    assert models.DEFAULT_MODEL == "claude-opus-5-5"
    assert models.model_from_label(labels[2]).id == "claude-haiku-5-5"
    assert models.cost_usd("claude-sonnet-5-5", 1_000_000, 100_000) == pytest.approx(3.0)
    assert models.cost_usd("offline", 10, 10) == 0.0


T0 = dt.datetime(2026, 12, 10, 20, 0, tzinfo=dt.timezone.utc)


def fake_rows():
    rows = []
    for i in range(10):  # Opus: 10 calls, 8 approved, 1 timeout, 1 invalid
        outcome = "timeout" if i == 0 else "invalid_output" if i == 1 else "approved"
        rows.append({"ts": (T0 + dt.timedelta(minutes=i)).isoformat(), "action": "new_composition",
                     "model": "claude-opus-5-5", "outcome": outcome, "latency_ms": 1000 * (i + 1),
                     "input_tokens": 2000, "output_tokens": 500, "fitness": 0.5 + i / 100,
                     "committed": outcome == "approved" and i % 2 == 0})
    rows.append({"time": (T0 - dt.timedelta(days=2)).timestamp(), "action": "ai_rhythm",
                 "model": "claude-haiku-5-5", "status": "refused", "latency_ms": 300, "cost_usd": 0.0001})
    return rows


def test_aggregate_per_model():
    calls = [models.normalize_call(r) for r in fake_rows()]
    ratings = [{"model": "claude-opus-5-5", "rating": 1}, {"model": "claude-opus-5-5", "rating": -1},
               {"model": "claude-opus-5-5", "rating": 1}]
    agg = models.aggregate(calls, ratings)
    o = agg["claude-opus-5-5"]
    assert o["calls"] == 10 and o["success_rate"] == pytest.approx(0.8)
    assert o["failures"] == {"invalid_output": 1, "refusal": 0, "timeout": 1, "api_error": 0}
    assert o["p50_ms"] == pytest.approx(5500) and o["p95_ms"] == pytest.approx(9550)
    per_call = (2000 * 4 + 500 * 20) / 1e6
    assert o["total_cost"] == pytest.approx(10 * per_call)
    assert o["cost_per_approved"] == pytest.approx(10 * per_call / 8)
    assert o["approval_rate"] == pytest.approx(0.8) and o["avg_rating"] == pytest.approx(1 / 3) and o["ratings"] == 3
    h = agg["claude-haiku-5-5"]
    assert h["failures"]["refusal"] == 1 and h["success_rate"] == 0.0 and h["cost_per_approved"] is None
    assert list(agg) == ["claude-opus-5-5", "claude-haiku-5-5"]  # catalogue order


def test_time_filter_windows():
    calls = [models.normalize_call(r) for r in fake_rows()]
    now = T0 + dt.timedelta(hours=1)
    session = T0 + dt.timedelta(minutes=5)
    assert len(models.filter_rows(calls, models.window_start("session", now, session))) == 5
    assert len(models.filter_rows(calls, models.window_start("today", now, session))) == 10
    assert len(models.filter_rows(calls, models.window_start("all", now, session))) == 11


def test_table_rows_formatting_and_csv():
    calls = [models.normalize_call(r) for r in fake_rows()]
    rows = models.model_table_rows(models.aggregate(calls))
    assert rows[0][0] == "Opus 5.5" and rows[0][2] == "80%" and rows[0][3] == "1/0/1/0" and rows[0][4] == "5.5 s"
    recent = models.recent_table_rows(calls, limit=3)
    assert len(recent) == 3 and recent[0][2] == "Opus 5.5" and recent[0][7] in ("yes", "no")
    assert models.fmt_ms(250) == "250 ms" and models.fmt_usd(0.004) == "$0.0040" and models.fmt_pct(None) == "-"
    assert models.fmt_rating(None, 0) == "-" and models.fmt_rating(0.5, 2) == "+0.50 (2)"
    buf = io.StringIO()
    assert models.write_csv(calls, buf) == 11
    lines = buf.getvalue().strip().splitlines()
    assert lines[0].startswith("time,action,model,outcome") and len(lines) == 12
    assert "sk-ant" not in buf.getvalue()
    vals = models.bar_values(models.aggregate(calls), "approval_rate")
    assert vals[0] == ("Opus 5.5", pytest.approx(0.8))


# ------------------------------------------------------------------------------- service_api

def test_summary_to_agg_maps_service_summary():
    summ = {"schemaVersion": 1, "models": {
        "claude-haiku-5-5": {"calls": 4, "successRate": 0.5, "failures": {"refusal": 1, "validation_failed": 1},
                             "latencyMsP50": 800, "latencyMsP95": 2000, "avgInputTokens": 1500,
                             "avgOutputTokens": 300, "totalCostUsd": 0.004, "avgFitnessScore": 0.61, "jobs": 2,
                             "approvalRate": 0.5, "committed": 1, "avgRating": -1.0, "ratings": 1},
        "claude-opus-5-5": {"calls": 3, "successRate": 1.0, "failures": {"api_error:RateLimitError": 0,
                                                                         "timeout": 0},
                            "latencyMsP50": 4000, "latencyMsP95": 9000, "avgInputTokens": 2000,
                            "avgOutputTokens": 600, "totalCostUsd": 0.12, "avgFitnessScore": 0.7, "jobs": 3,
                            "approvalRate": 1.0, "committed": 3, "avgRating": 0.5, "ratings": 2}}}
    agg = models.summary_to_agg(summ)
    assert list(agg) == ["claude-opus-5-5", "claude-haiku-5-5"]
    h = agg["claude-haiku-5-5"]
    assert h["failures"] == {"invalid_output": 1, "refusal": 1, "timeout": 0, "api_error": 0}
    assert h["cost_per_approved"] == pytest.approx(0.004)
    assert agg["claude-opus-5-5"]["cost_per_approved"] == pytest.approx(0.04)
    row = models.model_table_rows(agg)[1]
    assert row[0] == "Haiku 5.5" and row[3] == "1/1/0/0" and row[11] == "-1.00 (1)"


def test_normalize_service_recent_row():
    row = {"type": "call", "ts": "2026-12-10T20:00:00.000+00:00", "action": "new_melody", "role": "planner",
           "model": "claude-sonnet-5-5", "latencyMs": 2100, "inputTokens": 1000, "outputTokens": 200,
           "outcome": "ok", "validation": "fail", "costUsd": 0.004, "fitnessScore": 0.55, "approved": False,
           "committed": False}
    r = models.normalize_call(row)
    assert r["failure"] == "invalid_output" and not r["ok"] and r["latency_ms"] == 2100 and r["cost_usd"] == 0.004
    assert r["action"] == "new_melody" and r["time"].tzinfo is not None
    ok = models.normalize_call({**row, "validation": "pass"})
    assert ok["ok"] and ok["failure"] is None


def test_prices_match_service_model_table():
    svc = pytest.importorskip("genesis_service.models")
    for m in models.MODELS:
        if m.id == models.OFFLINE:
            continue
        p = svc.MODELS[m.id]
        assert (p.input_per_m, p.output_per_m) == (m.usd_in_per_mtok, m.usd_out_per_mtok)


def test_service_api_uses_service_modules(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "state_dir", lambda: tmp_path)
    got = {}
    settings = types.ModuleType("genesis_service.settings")
    settings.set_model = lambda mid: got.setdefault("model", mid)
    metrics = types.ModuleType("genesis_service.metrics")
    metrics.summary = lambda since=None: {"models": {}, "since": since}
    metrics.recent = lambda limit=50: fake_rows()
    metrics.metrics_dir = lambda: tmp_path / "metrics"
    metrics.rate = lambda h, v, note="": got.setdefault("rate", (h, v, note))
    monkeypatch.setitem(sys.modules, "genesis_service.settings", settings)
    monkeypatch.setitem(sys.modules, "genesis_service.metrics", metrics)
    assert service_api.set_model("claude-sonnet-5-5") == "saved" and got["model"] == "claude-sonnet-5-5"
    assert service_api.get_model("x") == "claude-sonnet-5-5"
    summ, rows, status = service_api.metrics_view("2026-12-10T00:00:00.000+00:00")
    assert status == "ok" and summ["since"].startswith("2026-12-10") and len(rows) == 11
    assert service_api.rate(1, "nice pad").startswith("nothing to rate")
    (tmp_path / "metrics").mkdir()
    (tmp_path / "metrics" / "committed.jsonl").write_text(
        json.dumps({"snapshotHash": "sha256:aa", "model": "claude-opus-5-5"}) + "\n" +
        json.dumps({"snapshotHash": "sha256:bb", "model": "claude-haiku-5-5"}) + "\n", encoding="utf-8")
    assert service_api.rate(-1, "too busy") == "saved" and got["rate"] == ("sha256:bb", -1, "too busy")


def test_service_api_live_model_switch(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(service_api, "_module", lambda name: None)
    (tmp_path / "service.token").write_text(json.dumps({"token": "t0k", "port": 5}), encoding="utf-8")
    seen = {}

    class Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout):
        seen.update(url=req.full_url, method=req.get_method(), auth=req.get_header("Authorization"),
                    body=json.loads(req.data))
        return Resp()
    monkeypatch.setattr(service_api.urllib.request, "urlopen", fake_urlopen)
    assert service_api.set_model("claude-haiku-5-5") == "live"
    assert seen == {"url": "http://127.0.0.1:5/v1/model", "method": "PUT", "auth": "Bearer t0k",
                    "body": {"model": "claude-haiku-5-5"}}


def test_service_api_fallbacks_without_modules(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(service_api, "_module", lambda name: None)
    assert service_api.set_model("offline") == "local-only"
    assert service_api.set_model("claude-opus-5-5") == "local-only"
    assert json.loads((tmp_path / "launcher.json").read_text())["model"] == "claude-opus-5-5"
    summ, rows, status = service_api.metrics_view(None)
    assert summ is None and rows == [] and "not available" in status
    assert "not available" in service_api.rate(-1)
    assert service_api.prompt_key() is None


# ------------------------------------------------------------------------------- firewall (UAC)

NAME = "GENESIS - block inbound TCP 58017"


def test_manifest_rule_name_matches_firewall_module():
    m = json.loads((REPO / "packaging" / "manifest.json").read_text(encoding="utf-8-sig"))
    assert m["host"]["firewallRuleName"] == firewall.RULE_NAME == NAME and m["host"]["bridgePort"] == firewall.PORT


def test_netsh_command_construction(monkeypatch):
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    assert firewall.netsh_add_args() == ["advfirewall", "firewall", "add", "rule", f"name={NAME}", "dir=in",
                                         "action=block", "protocol=TCP", "localport=58017", "profile=any"]
    file, params = firewall.elevated_command("add")
    assert file == r"C:\Windows\System32\cmd.exe"
    netsh = r'"C:\Windows\System32\netsh.exe"'
    assert params == (f'/d /s /c "{netsh} advfirewall firewall delete rule name="{NAME}" >nul 2>&1 & '
                      f'{netsh} advfirewall firewall add rule name="{NAME}" dir=in action=block protocol=TCP '
                      'localport=58017 profile=any"')
    file, params = firewall.elevated_command("remove")
    assert params == f'/d /s /c "{netsh} advfirewall firewall delete rule name="{NAME}""'
    assert "add rule" not in params
    for bad in ('x" & del', "a|b", "", "x" * 81):
        with pytest.raises(ValueError):
            firewall.elevated_command("add", bad)
    with pytest.raises(ValueError):
        firewall.elevated_command("add", NAME, 70000)
    with pytest.raises(ValueError):
        firewall.elevated_command("disable")


class FakeFirewall:
    """In-memory rule list; the 'elevated' cmd line is interpreted like cmd+netsh would."""

    def __init__(self, rules=(), result="done"):
        self.rules = list(rules)
        self.result = result
        self.calls = []

    def present(self):
        return NAME in self.rules

    def elevate(self, file, params):
        self.calls.append((file, params))
        if self.result == "cancelled":
            return firewall.interpret_shell_error(firewall.ERROR_CANCELLED)
        if self.result == "failed":
            return firewall.interpret_shell_error(2)
        for part in params.split(" & "):
            if "delete rule" in part:
                self.rules = [r for r in self.rules if r != NAME]   # exact name only
            elif "add rule" in part:
                self.rules.append(NAME)
        return firewall.ElevateResult("done", exit_code=0)


def test_ensure_rule_adds_once_and_is_idempotent():
    fw = FakeFirewall(rules=["Other app rule", "GENESIS - block inbound TCP 58017 (old)"])
    out = firewall.ensure_rule(present=fw.present, confirm=lambda: True, elevate=fw.elevate)
    assert out.state == "added" and out.level == "OK" and len(fw.calls) == 1
    assert fw.rules.count(NAME) == 1 and "Other app rule" in fw.rules
    assert "GENESIS - block inbound TCP 58017 (old)" in fw.rules      # similar names untouched
    out = firewall.ensure_rule(present=fw.present, confirm=lambda: pytest.fail("no prompt"), elevate=fw.elevate)
    assert out.state == "present" and len(fw.calls) == 1               # no UAC when already there
    fw.rules.append(NAME)                                              # duplicate from an older run
    fw.elevate(*firewall.elevated_command("add"))
    assert fw.rules.count(NAME) == 1


def test_ensure_rule_skip_cancel_and_failure():
    fw = FakeFirewall()
    out = firewall.ensure_rule(present=fw.present, confirm=lambda: False, elevate=fw.elevate)
    assert out.state == "skipped" and out.level == "WARN" and not fw.calls
    assert out.message.startswith("Skipped: other computers on your network can reach port 58017")
    fw.result = "cancelled"
    out = firewall.ensure_rule(present=fw.present, confirm=lambda: True, elevate=fw.elevate)
    assert out.state == "cancelled" and out.level == "WARN" and out.message == firewall.SKIPPED_TEXT
    fw.result = "failed"
    out = firewall.ensure_rule(present=fw.present, confirm=lambda: True, elevate=fw.elevate)
    assert out.level == "FAIL" and "error 2" in out.message
    out = firewall.ensure_rule(present=lambda: False, confirm=lambda: True,
                               elevate=lambda f, p: firewall.ElevateResult("done", exit_code=1))
    assert out.state == "failed" and "netsh exit 1" in out.message
    assert firewall.interpret_shell_error(1223).status == "cancelled"
    assert firewall.interpret_shell_error(5).status == "failed"


def test_remove_rule_flow():
    fw = FakeFirewall(rules=[NAME, "Other app rule"])
    assert firewall.remove_rule(present=fw.present, confirm=lambda: False, elevate=fw.elevate).state == "skipped"
    fw.result = "cancelled"
    assert firewall.remove_rule(present=fw.present, confirm=lambda: True, elevate=fw.elevate).state == "cancelled"
    fw.result = "done"
    out = firewall.remove_rule(present=fw.present, confirm=lambda: True, elevate=fw.elevate)
    assert out.state == "removed" and fw.rules == ["Other app rule"]
    assert "add rule" not in fw.calls[-1][1]
    assert firewall.remove_rule(present=fw.present, confirm=lambda: pytest.fail("no prompt"),
                                elevate=fw.elevate).state == "absent"


def test_rule_present_parses_netsh_show():
    seen = []

    def run(args, **kw):
        seen.append(args)
        return types.SimpleNamespace(returncode=0, stdout=f"Rule Name:   {NAME}\nEnabled: Yes\n")
    assert firewall.rule_present(NAME, run=run) is True
    assert seen[0][1:] == ["advfirewall", "firewall", "show", "rule", f"name={NAME}"]
    assert firewall.rule_present(NAME, run=lambda a, **k: types.SimpleNamespace(
        returncode=1, stdout="No rules match the specified criteria.")) is False

    def boom(a, **k):
        raise OSError("no netsh")
    assert firewall.rule_present(NAME, run=boom) is None


def test_checklist_firewall_states(fake):
    assert checks(fake, firewall=lambda n: True)["firewall"].status == "OK"
    c = checks(fake, firewall=lambda n: False)["firewall"]
    assert c.status == "WARN" and "Add firewall rule" in c.detail
    c = checks(fake, firewall=lambda n: False, firewall_skipped=True)["firewall"]
    assert c.status == "WARN" and c.detail.startswith("Skipped: other computers on your network can reach port 58017")
    assert "firewall" not in checks(fake, firewall=lambda n: None)


def test_uninstall_moves_installed_files_and_keeps_changed(fake):
    core.execute_install(core.plan_install(fake.bundle, fake.paths), fake.bundle, fake.paths, processes=[])
    with pytest.raises(core.InstallRefused):
        core.execute_uninstall(fake.bundle, fake.paths, processes=["BitwigStudioApp.exe"])
    bridge = fake.paths.extensions_dir / "GENESIS Bridge.bwextension"
    bridge.write_bytes(b"user edited")
    lines = core.execute_uninstall(fake.bundle, fake.paths, processes=[], now=dt.datetime(2026, 12, 10, 13, 0, 0))
    dev = fake.paths.device_root / "GENESIS.bwdevice"
    assert not dev.exists() and bridge.exists() and any("left in place" in x for x in lines)
    kept = fake.paths.state_dir / "backup" / "20261210-130000-uninstall" / "device" / "GENESIS.bwdevice"
    assert kept.read_bytes() == b"device v2"
    rec = core.read_install_record(fake.paths)
    assert [f["id"] for f in rec["files"]] == ["bridge"]
    bridge.unlink()
    core.execute_uninstall(fake.bundle, fake.paths, processes=[], now=dt.datetime(2026, 12, 10, 13, 5, 0))
    assert core.read_install_record(fake.paths) is None
    assert core.execute_uninstall(fake.bundle, fake.paths, processes=[]) == ["Nothing installed by GENESIS was found."]
