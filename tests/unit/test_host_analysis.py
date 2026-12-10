"""Pure analysis parts of the host hardening harness -- simulated captures only.

Covers tests/host/note_audit.py (T15), latency_measure.py (T26/T30) and the offline
analysis of soak.py (T20). Every capture here is synthetic; nothing opens MIDI ports
or sockets. Real-host results come only from running those tools against Bitwig.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import latency_measure as lm  # noqa: E402
import note_audit as na  # noqa: E402
import soak  # noqa: E402

MS = 1_000_000
BPM = 120.0
BEAT_NS = int(60e9 / BPM)  # 500 ms
T0 = 10_000 * MS  # arbitrary QPC-like origin


def midi(t, port, typ, ch, pitch, vel=100):
    return {"t": t, "kind": "midi", "port": port, "type": typ, "channel": ch, "pitch": pitch, "velocity": vel}


def pos_track(start_ns, seconds, playing=True, beat0=0.0, poll_ms=50):
    out = []
    n = int(seconds * 1000 / poll_ms)
    for i in range(n + 1):
        t = start_ns + i * poll_ms * MS
        beat = beat0 + (i * poll_ms * MS) / BEAT_NS if playing else beat0
        out.append({"t": t, "kind": "pos", "playing": playing, "beat": beat})
    return out


def sixteenths(port, ch, pitch, start_ns, count, offset_ms=0.0, length_ms=60):
    out = []
    for i in range(count):
        t = start_ns + i * BEAT_NS // 4 + int(offset_ms * MS)
        out += [midi(t, port, "note_on", ch, pitch), midi(t + length_ms * MS, port, "note_off", ch, pitch, 0)]
    return out


def events(records):
    return na.read_capture(json.dumps(r) for r in records)


# ----------------------------------------------------------------------------- note_audit (T15)

def test_clean_capture_has_no_findings():
    rep = na.audit(events(sixteenths("Melody", 1, 60, T0, 32)))
    assert rep["clean"]
    assert rep["totals"]["note_ons"] == 32 and rep["totals"]["note_offs"] == 32


def test_orphan_off_duplicate_on_and_stuck_note_are_reported_per_port_and_channel():
    recs = sixteenths("Pad", 2, 64, T0, 4)
    recs += [midi(T0 + 900 * MS, "Pad", "note_off", 2, 70, 0)]            # orphan off
    recs += [midi(T0 + 1000 * MS, "Bass", "note_on", 3, 48),
             midi(T0 + 1010 * MS, "Bass", "note_on", 3, 48),               # duplicate on
             midi(T0 + 1100 * MS, "Bass", "note_off", 3, 48, 0)]           # one stays held
    recs += [midi(T0 + 5000 * MS, "Melody", "note_on", 1, 60, 1),
             midi(T0 + 5001 * MS, "Melody", "note_off", 1, 60, 0)]         # extends capture
    rep = na.audit(events(recs), stuck_ms=1000)
    lanes = rep["lanes"]
    assert len(lanes["Pad|ch2"]["orphan_offs"]) == 1
    assert len(lanes["Bass|ch3"]["duplicate_ons"]) == 1
    assert len(lanes["Bass|ch3"]["stuck_at_end"]) == 1
    assert not rep["clean"]


def test_note_on_velocity_zero_counts_as_note_off():
    recs = [midi(T0, "M", "note_on", 1, 60), midi(T0 + 50 * MS, "M", "note_on", 1, 60, 0)]
    rep = na.audit(events(recs))
    assert rep["clean"] and rep["totals"]["note_offs"] == 1


def test_note_held_at_capture_end_is_not_stuck_when_young():
    recs = sixteenths("M", 1, 60, T0, 4) + [midi(T0 + 2000 * MS, "M", "note_on", 1, 62)]
    recs += [midi(T0 + 2070 * MS, "X", "note_on", 1, 1), midi(T0 + 2071 * MS, "X", "note_off", 1, 1, 0)]
    rep = na.audit(events(recs), stuck_ms=1000)
    lane = rep["lanes"]["M|ch1"]
    assert len(lane["held_at_end"]) == 1 and not lane["stuck_at_end"]
    assert rep["clean"]


def test_leading_off_before_first_on_is_informational():
    recs = [midi(T0, "M", "note_off", 1, 65, 0)] + sixteenths("M", 1, 60, T0 + 10 * MS, 4)
    rep = na.audit(events(recs))
    assert rep["totals"]["leading_offs"] == 1 and rep["totals"]["orphan_offs"] == 0
    assert rep["clean"]


def test_stuck_after_transport_stop():
    recs = pos_track(T0, 2.0) + pos_track(T0 + 2050 * MS, 2.0, playing=False, beat0=4.1)
    recs += [midi(T0 + 1900 * MS, "Pad", "note_on", 2, 64)]  # never released after the stop
    recs += [midi(T0 + 1950 * MS, "Mel", "note_on", 1, 60),
             midi(T0 + 2100 * MS, "Mel", "note_off", 1, 60, 0)]  # released 50 ms after stop: fine
    rep = na.audit(events(recs), stop_grace_ms=500, stuck_ms=10_000)
    assert [(s["port"], s["pitch"]) for s in rep["stuck_after_stop"]] == [("Pad", 64)]
    assert not rep["clean"]


def test_midi_monitor_format_and_summary_line_are_read():
    lines = [json.dumps({"t_ns": 0, "port": "GENESIS Pad 2", "type": "note_on", "channel": 2, "pitch": 64,
                         "velocity": 90}),
             json.dumps({"t_ns": 5 * MS, "port": "GENESIS Pad 2", "type": "control_change", "channel": 2}),
             json.dumps({"t_ns": 60 * MS, "port": "GENESIS Pad 2", "type": "note_off", "channel": 2, "pitch": 64,
                         "velocity": 0}),
             json.dumps({"summary": True, "stuck_notes": {}})]
    ev = na.read_capture(lines)
    assert len(ev) == 2 and all(isinstance(e, na.NoteMsg) for e in ev)
    assert na.audit(ev)["clean"]


def test_cli_exit_codes(tmp_path):
    good = tmp_path / "good.jsonl"
    good.write_text("\n".join(json.dumps(r) for r in sixteenths("M", 1, 60, T0, 4)), encoding="utf-8")
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps(midi(T0, "M", "note_on", 1, 60)) + "\n" +
                   json.dumps(midi(T0 + 10 * MS, "M", "note_on", 1, 60)) + "\n" +
                   json.dumps(midi(T0 + 20 * MS, "M", "note_off", 1, 60, 0)) + "\n" +
                   json.dumps(midi(T0 + 30 * MS, "M", "note_off", 1, 60, 0)), encoding="utf-8")
    assert na.main([str(good), "--json", str(tmp_path / "r.json")]) == 0
    assert json.loads((tmp_path / "r.json").read_text())["clean"] is True
    assert na.main([str(bad)]) == 1
    garbage = tmp_path / "garbage.jsonl"
    garbage.write_text("{not json", encoding="utf-8")
    assert na.main([str(garbage)]) == 2


# ----------------------------------------------------------------------- latency_measure (T26/T30)

def lanes_with_offsets(offsets_ms, count=64):
    recs = []
    for i, (port, off) in enumerate(offsets_ms.items()):
        recs += sixteenths(port, 1, 60 + i, T0, count, offset_ms=off)
    return recs


def test_relative_offsets_match_t30_shifts():
    recs = lanes_with_offsets({"Melody": 0.0, "Pad": 50.0, "Bass": -100.0 + 125.0 * 0, "Counter": 0.0})
    # -100 ms is close to a 1/16 at 120 BPM (125 ms): keep the window below 62.5 ms and
    # check -100 with a slower grid instead (below).
    rep = lm.measure(events(recs), ref="Melody", window_ms=60, expect={"Pad": 50.0, "Counter": 0.0})
    assert rep["ok"], rep["expectations"]
    assert rep["ports"]["Pad"]["relative_ms"]["median"] == pytest.approx(50.0, abs=0.01)
    assert rep["ports"]["Melody"]["relative_ms"]["median"] == 0.0


def test_negative_100ms_offset_with_quarter_note_pulses():
    recs = []
    for i in range(32):
        t = T0 + i * BEAT_NS
        recs += [midi(t, "Melody", "note_on", 1, 60), midi(t + 100 * MS, "Melody", "note_off", 1, 60, 0)]
        tb = t - 100 * MS
        recs += [midi(tb, "Bass", "note_on", 1, 48), midi(tb + 100 * MS, "Bass", "note_off", 1, 48, 0)]
    rep = lm.measure(events(recs), ref="Melody", window_ms=200, expect={"Bass": -100.0}, tolerance_ms=1)
    assert rep["ok"]
    assert rep["ports"]["Bass"]["relative_ms"]["p95"] == pytest.approx(-100.0, abs=0.01)


def test_unmatched_onsets_and_failed_expectation():
    recs = lanes_with_offsets({"Melody": 0.0, "Pad": 20.0}, count=16)
    rep = lm.measure(events(recs), ref="Melody", window_ms=10, expect={"Pad": 20.0})
    assert rep["ports"]["Pad"]["unmatched"] == 16
    assert rep["ok"] is False
    rep = lm.measure(events(recs), ref="Melody", expect={"Nope": 0.0})
    assert rep["ok"] is False and rep["expectations"][0]["measured_ms"] is None


def test_port_prefix_matching_for_mme_suffixes():
    recs = lanes_with_offsets({"GENESIS Melody 1": 0.0, "GENESIS Pad 2": 5.0}, count=8)
    rep = lm.measure(events(recs), ref="GENESIS Melody", expect={"GENESIS Pad": 5.0})
    assert rep["reference"] == "GENESIS Melody 1" and rep["ok"]


def test_grid_offsets_and_tempo_from_transport_records():
    recs = pos_track(T0, 8.0) + sixteenths("Melody", 1, 60, T0, 60, offset_ms=4.0)
    rep = lm.measure(events(recs), ref="Melody")
    assert rep["tempo_bpm"] == pytest.approx(120.0, abs=0.01)
    g = rep["ports"]["Melody"]["grid_ms"]
    assert g["n"] > 50 and g["median"] == pytest.approx(4.0, abs=0.05)


def test_channel_filter_and_stats_percentiles():
    assert lm.stats([]) == {"n": 0}
    s = lm.stats([0.0, 10.0])
    assert s["median"] == 5.0 and s["p5"] == pytest.approx(0.5) and s["p95"] == pytest.approx(9.5)
    recs = sixteenths("P", 1, 60, T0, 4) + sixteenths("P", 16, 1, T0 + 7 * MS, 4)
    assert lm.onsets_by_port(events(recs), channels={1})["P"] == [T0 + i * BEAT_NS // 4 for i in range(4)]


def test_parse_expect():
    assert lm.parse_expect(["GENESIS Bass=-100", "Pad=50"]) == {"GENESIS Bass": -100.0, "Pad": 50.0}
    with pytest.raises(ValueError):
        lm.parse_expect(["nonsense"])


# ----------------------------------------------------------------------------- soak (T20)

STATUS = 16


def status(t, key, gen, port="Pad"):
    """Device status note (ch16, velocity = generation tag) with its note-off 10 ms later."""
    return [midi(t, port, "note_on", STATUS, key, soak.status_velocity(gen)),
            midi(t + 10 * MS, port, "note_off", STATUS, key, 0)]


def write(t, gen, pitch=67):
    return {"t": t, "kind": "write", "phase": "start", "gen": gen, "pitch": pitch}


def bar_t(bar):
    return T0 + int(bar * 4 * BEAT_NS)


def soak_capture(bars=12):
    """Playing from beat 0 at 120 BPM; 16 sixteenths per bar on Pad; status notes on Pad ch16."""
    recs = pos_track(T0, bars * 2.0)
    recs += sixteenths("Pad", 1, 60, T0, bars * 16)
    return recs


def test_soak_clean_run_counts_bars_and_matches_writes():
    recs = soak_capture()
    # write at bar 2.3, accept at 2.5, swap exactly at bar 3
    recs += [write(bar_t(2.3), 5), *status(bar_t(2.5), soak.ST_ACCEPT, 5), *status(bar_t(3.0), soak.ST_SWAP, 5)]
    recs += [{"t": bar_t(0.1) + i * 10**9, "kind": "proc", "name": "BitwigAudioEngine-X64", "pid": 7,
              "rss": 500 * 2**20, "cpu": 10.0} for i in range(5)]
    s = soak.analyse_records(recs)
    pad = s["notes_per_bar"]["ports"]["Pad"]
    # positions reach beat 48.0 (bar 12): bars 1..11 complete, first and last bar excluded
    assert s["notes_per_bar"]["complete_bars"] == 11
    assert pad["stats"]["min"] == pad["stats"]["max"] == 16 and pad["empty_bars"] == []
    assert [w["result"] for w in s["writes"]] == ["ok"]
    assert s["writes"][0]["expected_bars"] == [3]
    assert s["processes"]["BitwigAudioEngine-X64#7"]["slope_mb_per_h"] == 0.0
    assert s["checks"]["boundary_check"] == "available"
    assert s["clean"], s["checks"]


def test_soak_flags_late_off_boundary_missing_and_superseded_writes():
    recs = soak_capture()
    recs += [write(bar_t(1.1), 1), *status(bar_t(1.2), soak.ST_ACCEPT, 1), *status(bar_t(3.0), soak.ST_SWAP, 1)]  # late
    recs += [write(bar_t(4.1), 2), *status(bar_t(4.2), soak.ST_ACCEPT, 2), *status(bar_t(5.5), soak.ST_SWAP, 2)]  # off
    recs += [write(bar_t(6.1), 3)]                                                                       # no accept
    recs += [write(bar_t(7.1), 4), *status(bar_t(7.2), soak.ST_ACCEPT, 4)]                                # superseded
    recs += [write(bar_t(7.4), 6), *status(bar_t(7.5), soak.ST_ACCEPT, 6), *status(bar_t(8.0), soak.ST_SWAP, 6)]
    recs += [write(bar_t(11.5), 9), *status(bar_t(11.6), soak.ST_ACCEPT, 9)]                              # pending
    s = soak.analyse_records(recs)
    assert [w["result"] for w in s["writes"]] == ["late", "off-boundary", "no-accept", "superseded", "ok", "pending"]
    assert s["checks"]["bank_write_results"]["late"] == 1
    assert not s["clean"] and s["findings"] == 3


def test_soak_write_accepted_while_stopped_swaps_on_first_bar_after_play():
    recs = pos_track(T0, 1.0, playing=False, beat0=0.0)
    recs += pos_track(T0 + 1050 * MS, 6.0, beat0=0.0)
    recs += [write(T0 + 100 * MS, 3), *status(T0 + 300 * MS, soak.ST_ACCEPT, 3),
             *status(T0 + 1050 * MS + 4 * BEAT_NS, soak.ST_SWAP, 3)]
    s = soak.analyse_records(recs)
    w = s["writes"][0]
    assert w["accepted_while"] == "stopped" and w["result"] == "ok" and w["swap_bar"] == pytest.approx(1.0)


def test_soak_write_outside_capture_is_not_a_finding():
    recs = soak_capture(4) + [write(T0 - 10**12, 1)]
    s = soak.analyse_records(recs)
    assert s["writes"][0]["result"] == "outside-capture" and s["clean"]


def test_soak_segments_restart_and_reports_jumps_and_empty_bars():
    recs = pos_track(T0, 12.0)                                   # bars 0..5
    restart = T0 + 12_050 * MS
    recs += [{"t": restart, "kind": "pos", "playing": True, "beat": 0.0}]
    recs += pos_track(restart + 50 * MS, 12.0, beat0=0.1)      # jump back to bar 0, bars 0..5 again
    recs += sixteenths("Pad", 1, 60, T0, 6 * 16)
    # second pass: bar 2 silent
    for bar in (0, 1, 3, 4, 5):
        recs += sixteenths("Pad", 1, 60, restart + int(bar * 4 * BEAT_NS) + 5 * MS, 16)
    s = soak.analyse_records(recs)
    nb = s["notes_per_bar"]
    assert nb["segments"] == 2
    empty = nb["ports"]["Pad"]["empty_bars"]
    assert empty == [{"segment": 1, "bar": 2}]
    assert s["checks"]["transport_jumps"] == 1 and not s["clean"]


def test_soak_memory_growth_flag_and_missing_status_port():
    recs = soak_capture(4)
    recs += [{"t": T0 + i * 60 * 10**9, "kind": "proc", "name": "BitwigStudioApp", "pid": 1,
              "rss": (1000 + 5 * i) * 2**20, "cpu": 3.0} for i in range(10)]  # +5 MB/min = 300 MB/h
    s = soak.analyse_records(recs, max_growth_mb_per_h=50)
    m = s["processes"]["BitwigStudioApp#1"]
    assert m["slope_mb_per_h"] == pytest.approx(300.0, rel=1e-6)
    assert "BitwigStudioApp#1" in s["checks"]["memory"]["growth_over_limit"]
    assert s["checks"]["boundary_check"].startswith("unavailable")
    assert not s["clean"]


def test_soak_without_psutil_records_reports_memory_unavailable():
    s = soak.analyse_records(soak_capture(4))
    assert s["checks"]["memory"].startswith("unavailable")
    assert "not measured" in s["checks"]["xruns"]


def test_writer_log_merge_uses_qpc_clock():
    lines = [json.dumps({"t_ns": 0, "qpc_ns": 111, "event": "frame", "gen": 7, "first_cells": [62, 62]}),
             json.dumps({"t_ns": 5, "qpc_ns": 116, "event": "send-start"}),
             json.dumps({"t_ns": 9, "qpc_ns": 120, "event": "send-end"})]
    assert soak.writer_log_records(lines) == [
        {"t": 116, "kind": "write", "phase": "start", "gen": 7, "pitch": 62, "source": "bank_writer"}]


def test_soak_bank_messages_are_valid_frames():
    msgs = soak.bank_messages(gen=3, pitch=67, seed=None, cells=1536, chunk=64)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host" / "nitro" / "genesis-bank-spike"))
    import bank_protocol as bp
    d = bp.Decoder()
    for m in msgs:
        assert m[:1] == b"N"
        body = m[1:]
        for k, v in zip(body[::2], body[1::2]):
            d.feed(k, v)
    assert d.result == [(bp.ST_ACCEPT, 3)]


def test_soak_dry_run_opens_nothing(capsys, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("dry run must not open anything")
    monkeypatch.setattr(soak, "run_live", boom)
    monkeypatch.setattr(soak.socket, "create_connection", boom)
    assert soak.main(["--dry-run", "--port", "GENESIS Pad", "--minutes", "5"]) == 0
    assert "dry run" in capsys.readouterr().out


def test_soak_cli_analyse_writes_summary(tmp_path):
    cap = tmp_path / "cap.jsonl"
    recs = soak_capture(6) + [write(bar_t(2.3), 5), *status(bar_t(2.5), soak.ST_ACCEPT, 5),
                              *status(bar_t(3.0), soak.ST_SWAP, 5)]
    cap.write_text("\n".join(json.dumps(r) for r in recs), encoding="utf-8")
    out = tmp_path / "s.json"
    assert soak.main(["--analyse", str(cap), "--summary", str(out)]) == 0
    assert json.loads(out.read_text())["writes"][0]["result"] == "ok"
