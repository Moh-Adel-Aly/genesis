"""T20 realtime soak harness for the live host (Bitwig 6.1.7 + GENESIS + GENESIS Bank Bridge).

LIVE MODE (user runs it; it opens MIDI input ports and a TCP connection to the bridge):

* captures note-on/off from every ``--port`` and the bridge-reported transport position
  (``Q`` poll, same clock and record format as transport_probe.py);
* every ``--write-every-s`` sends one full bank through the bridge (bank_protocol
  frames, generation tag incrementing, constant pitch cycling through ``--pitches``
  or a seeded C-minor bank with ``--seed``);
* every ``--sample-s`` samples RSS / CPU / threads of processes matching
  ``--proc-pattern`` (default BitwigStudioApp, BitwigAudioEngine*) if ``psutil`` is
  installed (optional: ``pip install -e ".[soak]"``); otherwise records that it is absent;
* writes the raw capture (JSONL) and a JSON summary.

It never sends notes to the lanes, never sends transport commands and never writes
outside ``--out``/``--summary``. Xruns are not observable from outside Bitwig: read
the DSP meter / engine log yourself and add them to the evidence.

Summary content: notes per bar per port (complete, undisturbed bars only), empty
bars, note audit (stuck / orphan / duplicate, from note_audit.py), transport
discontinuities, every bank write with its accept and swap position and whether the
swap landed on the first bar line after the accept (needs the port carrying the
device's channel-16 status notes in ``--port``), process memory slope (MB/h).

    # plan only, opens nothing
    .venv\\Scripts\\python tests\\host\\soak.py --dry-run --port "GENESIS Pad" --minutes 60
    # live, 60 min (T20 asks for 60 min at 120 BPM and 60 min at 150 BPM)
    .venv\\Scripts\\python tests\\host\\soak.py --port "GENESIS Melody" --port "GENESIS Pad" \\
        --port "GENESIS Bass" --port "GENESIS Counter" --port "GENESIS Monitor" \\
        --minutes 60 --out tests\\host\\evidence\\soak_120.jsonl
    # re-analyse an existing capture (offline)
    .venv\\Scripts\\python tests\\host\\soak.py --analyse tests\\host\\evidence\\soak_120.jsonl

Exit code 0 = no findings, 1 = findings, 2 = setup error.
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import re
import socket
import statistics
import struct
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
from latency_measure import Timeline, stats  # noqa: E402
from note_audit import NoteMsg, PosMsg, audit, normalize  # noqa: E402

HELLO = b"HGENESIS-BANK-1"
STATUS_RE = re.compile(rb"playing=(true|false) beat=(-?[0-9.E-]+)")
STATUS_CHANNEL = 16  # 1-based MIDI channel of the device's status notes
ST_ACCEPT, ST_SWAP = 1, 10
DEFAULT_PITCHES = (60, 62, 64, 65, 67, 69, 71, 72)
DEFAULT_PROC_PATTERN = r"^(BitwigStudioApp|BitwigAudioEngine)"
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def status_velocity(gen: int) -> int:
    return 1 + gen % 126  # bank_protocol.status_velocity


# --------------------------------------------------------------------------- analysis (pure)

def _bar(beat: float, bpb: float) -> int:
    return math.floor(beat / bpb + 1e-9)


def transport_discontinuities(pos: list[PosMsg], max_step_beats: float = 1.0) -> list[dict]:
    out = []
    for a, b in zip(pos, pos[1:]):
        if a.playing != b.playing:
            out.append({"kind": "play" if b.playing else "stop", "t_ns": b.t_ns, "beat": b.beat})
        elif b.playing and (b.beat < a.beat - 0.01 or b.beat - a.beat > max_step_beats):
            out.append({"kind": "jump", "t_ns": b.t_ns, "from_beat": a.beat, "to_beat": b.beat})
    return out


def notes_per_bar(notes: list[NoteMsg], pos: list[PosMsg], bpb: float, jumps: list[dict]) -> dict:
    """Note-ons per complete bar per port (status channel excluded).

    The timeline is cut into segments at every stop/play/jump, so a bar replayed after
    a restart is counted separately. A bar is complete when the transport was seen
    playing in it and it is neither the first nor the last bar of its segment. Every
    port is reported over the same complete bars, so silent bars show up as 0.
    """
    tl = Timeline(pos)
    cuts = sorted(j["t_ns"] for j in jumps)
    seg_bars: dict[int, set[int]] = {}
    for p in pos:
        if p.playing:
            seg_bars.setdefault(bisect.bisect_right(cuts, p.t_ns), set()).add(_bar(p.beat, bpb))
    complete = sorted((seg, bar) for seg, bars in seg_bars.items() for bar in bars
                      if bar != min(bars) and bar != max(bars))
    counts: dict[str, dict[tuple[int, int], int]] = {}
    for n in notes:
        if not n.on or n.channel == STATUS_CHANNEL:
            continue
        counts.setdefault(n.port, {})
        b = tl.beat_at(n.t_ns)
        if b is None:
            continue
        key = (bisect.bisect_right(cuts, n.t_ns), _bar(b, bpb))
        counts[n.port][key] = counts[n.port].get(key, 0) + 1
    out = {}
    cset = set(complete)
    for port in sorted(counts):
        per = {k: counts[port].get(k, 0) for k in complete}
        out[port] = {"bars": len(complete), "stats": stats(list(per.values())),
                     "empty_bars": [{"segment": k[0], "bar": k[1]} for k, c in per.items() if c == 0],
                     "notes_outside_complete_bars": sum(c for k, c in counts[port].items() if k not in cset)}
    return {"complete_bars": len(complete), "segments": len(seg_bars), "ports": out}


def _beat_any(tl: Timeline, pos: list[PosMsg], t: int):
    """Beat at t: interpolated while playing, else the last reported (stopped) position."""
    b = tl.beat_at(t)
    if b is not None:
        return b, True
    i = bisect.bisect_right(tl.times, t)
    if i == 0:
        return None, False
    return pos[i - 1].beat, pos[i - 1].playing


def check_writes(writes: list[dict], notes: list[NoteMsg], pos: list[PosMsg], bpb: float,
                 jumps: list[dict], tol_bars: float = 0.03, start_t: int | None = None,
                 end_t: int | None = None) -> list[dict]:
    """Match each bank write to the device's accept + swap status notes (ch16, vel = gen tag).

    The swap must sit within ``tol_bars`` of a bar line. Without a transport discontinuity
    between accept and swap it must also be the first bar line after the accept
    (``expected_bars`` allows both neighbours when the accept lies within ``tol_bars`` of a
    line, because poll interpolation is only ~0.01 bar exact). Results:
    ok | late | off-boundary | no-accept | no-swap | superseded (a later bank came first,
    latest wins) | pending (capture ended < 2 bars after the accept) | outside-capture
    (write not inside the capture's time span: different clock or capture already over) |
    no-position (no transport records around the swap).
    """
    tl = Timeline(pos)
    status = sorted((n for n in notes if n.on and n.channel == STATUS_CHANNEL), key=lambda n: n.t_ns)
    starts = sorted((w for w in writes if w.get("phase") == "start"), key=lambda w: int(w["t"]))
    out = []
    for i, w in enumerate(starts):
        vel = status_velocity(int(w["gen"]))
        t0 = int(w["t"])
        t_next = int(starts[i + 1]["t"]) if i + 1 < len(starts) else None
        r = {"gen": w["gen"], "pitch": w.get("pitch"), "write_t_ns": t0}
        if start_t is not None and end_t is not None and not start_t <= t0 <= end_t:
            r["result"] = "outside-capture"
            out.append(r)
            continue
        acc = next((n for n in status if n.t_ns >= t0 and n.pitch == ST_ACCEPT and n.velocity == vel), None)
        if acc is None:
            r["result"] = "no-accept"
            out.append(r)
            continue
        swap = next((n for n in status if n.t_ns >= acc.t_ns and n.pitch == ST_SWAP and n.velocity == vel), None)
        ab, acc_playing = _beat_any(tl, pos, acc.t_ns)
        r["accept_bar"] = None if ab is None else round(ab / bpb, 4)
        r["accepted_while"] = "playing" if acc_playing else "stopped"
        if swap is None and t_next is not None:
            nb, _ = _beat_any(tl, pos, t_next)
            if ab is not None and nb is not None and _bar(nb, bpb) <= _bar(ab, bpb):
                r["result"] = "superseded"
                out.append(r)
                continue
        if swap is None:
            last = end_t if end_t is not None else (pos[-1].t_ns if pos else acc.t_ns)
            last_beat, _ = _beat_any(tl, pos, last)
            near_end = ab is None or last_beat is None or (last_beat - ab) / bpb < 2.0
            r["result"] = "pending" if near_end else "no-swap"
            out.append(r)
            continue
        sb, _ = _beat_any(tl, pos, swap.t_ns)
        if sb is None or ab is None:
            r["result"] = "no-position"
            out.append(r)
            continue
        sbar = sb / bpb
        abar = ab / bpb
        r["swap_bar"] = round(sbar, 4)
        on_boundary = abs(sbar - round(sbar)) <= tol_bars
        disturbed = (not acc_playing) or any(acc.t_ns <= j["t_ns"] <= swap.t_ns for j in jumps)
        expected = sorted({math.ceil(abar - tol_bars), math.ceil(abar + tol_bars)})
        r["expected_bars"] = None if disturbed else expected
        if not on_boundary:
            r["result"] = "off-boundary"
        elif disturbed or round(sbar) in expected:
            r["result"] = "ok"
        else:
            r["result"] = "late"
        out.append(r)
    return out


def memory_trend(procs: list[dict]) -> dict:
    """Per (name, pid): RSS first/last/max (MB), least-squares slope (MB/h), CPU mean/max."""
    groups: dict[str, list[dict]] = {}
    for p in procs:
        if p.get("rss") is None:
            continue
        groups.setdefault(f"{p['name']}#{p['pid']}", []).append(p)
    out = {}
    for key, rows in sorted(groups.items()):
        rows.sort(key=lambda r: r["t"])
        hours = [(r["t"] - rows[0]["t"]) / 3.6e12 for r in rows]
        mb = [r["rss"] / 2**20 for r in rows]
        slope = None
        if len(rows) >= 3 and hours[-1] > 0:
            mh, mm = statistics.fmean(hours), statistics.fmean(mb)
            den = sum((h - mh) ** 2 for h in hours)
            slope = sum((h - mh) * (m - mm) for h, m in zip(hours, mb)) / den if den else None
        cpu = [r["cpu"] for r in rows if r.get("cpu") is not None]
        out[key] = {"samples": len(rows), "rss_first_mb": round(mb[0], 1), "rss_last_mb": round(mb[-1], 1),
                    "rss_max_mb": round(max(mb), 1),
                    "slope_mb_per_h": None if slope is None else round(slope, 2),
                    "cpu_mean_pct": round(statistics.fmean(cpu), 1) if cpu else None,
                    "cpu_max_pct": round(max(cpu), 1) if cpu else None}
    return out


def analyse_records(records: list[dict], *, beats_per_bar: float = 4.0, tol_bars: float = 0.03,
                    stuck_ms: float = 1000.0, stop_grace_ms: float = 500.0,
                    max_growth_mb_per_h: float = 50.0) -> dict:
    events = []
    writes, procs, meta = [], [], {}
    for r in records:
        kind = r.get("kind")
        if kind == "write":
            writes.append(r)
        elif kind == "proc":
            procs.append(r)
        elif kind == "meta":
            meta.update({k: v for k, v in r.items() if k not in ("kind", "t")})
        else:
            m = normalize(r)
            if m is not None:
                events.append(m)
    events.sort(key=lambda e: e.t_ns)
    notes = [e for e in events if isinstance(e, NoteMsg)]
    pos = [e for e in events if isinstance(e, PosMsg)]
    jumps = transport_discontinuities(pos)
    cap_start, cap_end = (events[0].t_ns, events[-1].t_ns) if events else (None, None)
    all_t = [e.t_ns for e in events] + [int(r["t"]) for r in writes + procs]
    start_t, end_t = (min(all_t), max(all_t)) if all_t else (0, 0)
    note_rep = audit(events, stuck_ms=stuck_ms, stop_grace_ms=stop_grace_ms)
    wr = check_writes(writes, notes, pos, beats_per_bar, jumps, tol_bars, cap_start, cap_end)
    mem = memory_trend(procs)
    status_seen = any(n.channel == STATUS_CHANNEL for n in notes)
    by_result: dict[str, int] = {}
    for w in wr:
        by_result[w["result"]] = by_result.get(w["result"], 0) + 1
    growth = {k: v["slope_mb_per_h"] for k, v in mem.items()
              if v["slope_mb_per_h"] is not None and v["slope_mb_per_h"] > max_growth_mb_per_h}
    t = note_rep["totals"]
    unexpected_jumps = [j for j in jumps if j["kind"] == "jump"]
    checks = {
        "stuck_notes": t["stuck_at_end"] + t["stuck_after_stop"],
        "orphan_offs": t["orphan_offs"],
        "duplicate_ons": t["duplicate_ons"],
        "transport_jumps": len(unexpected_jumps),
        "transport_stops": sum(1 for j in jumps if j["kind"] == "stop"),
        "bank_writes": len(wr),
        "bank_write_results": by_result,
        "boundary_check": ("available" if status_seen else
                           "unavailable: no channel-16 status notes captured (add the device's status port)"),
        "memory": "unavailable: psutil not installed or no matching process" if not mem else
                  {"growth_over_limit": growth, "limit_mb_per_h": max_growth_mb_per_h},
        "xruns": "not measured by this tool (read Bitwig's DSP meter / engine log)",
    }
    bad_writes = sum(by_result.get(k, 0) for k in ("no-accept", "no-swap", "off-boundary", "late"))
    findings = (checks["stuck_notes"] + checks["orphan_offs"] + checks["duplicate_ons"]
                + checks["transport_jumps"] + bad_writes + len(growth))
    return {
        "test": "T20 realtime soak (host capture)",
        "meta": meta,
        "duration_s": round((end_t - start_t) / 1e9, 3),
        "beats_per_bar": beats_per_bar,
        "notes_per_bar": notes_per_bar(notes, pos, beats_per_bar, jumps),
        "note_audit": {"totals": t, "stuck_after_stop": note_rep["stuck_after_stop"],
                       "lanes": {k: {kk: (vv if isinstance(vv, int) else len(vv)) for kk, vv in v.items()
                                     if kk not in ("port", "channel")}
                                 for k, v in note_rep["lanes"].items()}},
        "transport": jumps,
        "writes": wr,
        "processes": mem,
        "checks": checks,
        "findings": findings,
        "clean": findings == 0,
    }


def load_records(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def writer_log_records(lines) -> list[dict]:
    """Convert a bank_writer.py --log JSONL into soak 'write' records.

    bank_writer stamps ``qpc_ns`` with time.perf_counter_ns(), the same clock that
    transport_probe.py / soak.py use for ``t`` (QPC on Windows), so the two logs can be
    merged. Each 'frame' record gives gen + first cell, the following 'send-start' the time.
    """
    out, frame_rec = [], None
    for line in lines:
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("event") == "frame":
            frame_rec = r
        elif r.get("event") == "send-start" and frame_rec is not None:
            cells = frame_rec.get("first_cells") or [None]
            out.append({"t": r["qpc_ns"], "kind": "write", "phase": "start", "gen": frame_rec["gen"],
                        "pitch": cells[0], "source": "bank_writer"})
            frame_rec = None
    return out


def format_summary(s: dict) -> str:
    c = s["checks"]
    lines = [f"duration {s['duration_s'] / 60:.1f} min, complete bars {s['notes_per_bar']['complete_bars']}"]
    for port, p in s["notes_per_bar"]["ports"].items():
        st = p["stats"]
        rng = f"min {st['min']} median {st['median']} max {st['max']}" if st.get("n") else "no complete bars"
        lines.append(f"  {port:22s} notes/bar {rng}; empty bars {len(p['empty_bars'])}")
    lines.append(f"stuck {c['stuck_notes']}  orphan offs {c['orphan_offs']}  duplicate ons {c['duplicate_ons']}  "
                 f"transport jumps {c['transport_jumps']}  stops {c['transport_stops']}")
    lines.append(f"bank writes {c['bank_writes']}: {c['bank_write_results']}  ({c['boundary_check']})")
    for key, m in s["processes"].items():
        lines.append(f"  {key:28s} rss {m['rss_first_mb']} -> {m['rss_last_mb']} MB (max {m['rss_max_mb']}), "
                     f"slope {m['slope_mb_per_h']} MB/h, cpu mean {m['cpu_mean_pct']}%")
    if not s["processes"]:
        lines.append(f"memory: {c['memory']}")
    lines.append(f"xruns: {c['xruns']}")
    lines.append("result: " + ("no findings" if s["clean"] else f"{s['findings']} finding(s)"))
    return "\n".join(lines)


# --------------------------------------------------------------------------- live capture

def frame(payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + payload


def bank_messages(gen: int, pitch: int | None, seed: int | None, cells: int, chunk: int) -> list[bytes]:
    sys.path.insert(0, str(REPO / "host" / "nitro" / "genesis-bank-spike"))
    import bank_protocol as bp
    if seed is not None:
        sys.path.insert(0, str(REPO / "core"))
        from genesis_core.bank import generate_bank
        c_minor = (0, 2, 3, 5, 7, 8, 10)
        weights = (0.85, 0.25, 0.60, 0.35, 0.75, 0.30, 0.40)
        bank = list(generate_bank(c_minor, weights, seed + gen, phrase_bars=max(1, cells // 384)))[:cells]
    else:
        bank = [pitch] * cells
    symbols = bp.encode(bank, gen)
    return [bp.frame_bytes(symbols[i:i + chunk]) for i in range(0, len(symbols), chunk)]


class ProcSampler:
    def __init__(self, pattern: str):
        self.rx = re.compile(pattern, re.I)
        try:
            import psutil  # optional
            self.psutil = psutil
        except ImportError:
            self.psutil = None
        self.cache: dict[int, object] = {}

    def sample(self, t: int) -> list[dict]:
        if self.psutil is None:
            return []
        out = []
        for p in self.psutil.process_iter(["name", "pid"]):
            name = (p.info.get("name") or "")
            if not self.rx.search(name):
                continue
            proc = self.cache.setdefault(p.info["pid"], p)
            try:
                with proc.oneshot():
                    out.append({"t": t, "kind": "proc", "name": name, "pid": p.info["pid"],
                                "rss": proc.memory_info().rss, "cpu": proc.cpu_percent(None),
                                "threads": proc.num_threads()})
            except (self.psutil.NoSuchProcess, self.psutil.AccessDenied):
                self.cache.pop(p.info["pid"], None)
        return out


def resolve_ports(wanted: list[str], names: list[str]) -> list[str]:
    out = []
    for want in wanted:
        hits = [n for n in names if n == want] or [n for n in names if n.startswith(want + " ")]
        if len(hits) != 1:
            raise SystemExit(f"port {want!r}: expected one match in {names}")
        out.append(hits[0])
    return out


def run_live(a) -> int:
    import mido
    if a.host not in LOOPBACK:
        raise SystemExit("refusing a non-loopback bridge address")
    ports = resolve_ports(a.port, mido.get_input_names())
    ins = [mido.open_input(n) for n in ports]
    sampler = ProcSampler(a.proc_pattern)
    sock = socket.create_connection((a.host, a.tcp_port), timeout=3)
    time.sleep(a.connect_wait_ms / 1000.0)  # host-matrix 6.5: hello lost if sent too early
    sock.sendall(frame(HELLO))
    sock.setblocking(False)
    out = open(a.out, "w", encoding="utf-8")

    def rec(obj: dict) -> None:
        out.write(json.dumps(obj) + "\n")

    t0 = time.perf_counter_ns()
    rec({"t": t0, "kind": "meta", "ports": ports, "minutes": a.minutes, "write_every_s": a.write_every_s,
         "psutil": sampler.psutil is not None, "proc_pattern": a.proc_pattern, "bpm_note": a.note,
         "started_wall": time.time()})
    end = t0 + int(a.minutes * 60e9)
    next_q = t0
    next_sample = t0
    next_write = t0 + int(a.first_write_s * 1e9)
    queue: list[bytes] = []
    next_chunk = 0
    gen = a.gen_start
    n_writes = 0
    cur = None
    buf = b""
    try:
        while time.perf_counter_ns() < end:
            now = time.perf_counter_ns()
            if now >= next_q:
                sock.sendall(frame(b"Q"))
                next_q = now + a.poll_ms * 1_000_000
            if now >= next_sample:
                for r in sampler.sample(now):
                    rec(r)
                next_sample = now + int(a.sample_s * 1e9)
            if not queue and now >= next_write:
                pitch = a.pitches[n_writes % len(a.pitches)]
                queue = bank_messages(gen, pitch, a.seed, a.cells, a.chunk)
                cur = {"gen": gen, "pitch": None if a.seed is not None else pitch}
                rec({"t": now, "kind": "write", "phase": "start", **cur})
                n_writes += 1
                gen = (gen + 1) % 128
                next_write = now + int(a.write_every_s * 1e9)
            if queue and now >= next_chunk:
                sock.setblocking(True)
                sock.sendall(frame(queue.pop(0)))
                sock.setblocking(False)
                next_chunk = now + int(a.pause_ms * 1e6)
                if not queue:
                    rec({"t": time.perf_counter_ns(), "kind": "write", "phase": "end", **cur})
            try:
                chunk = sock.recv(65536)
                if chunk:
                    buf += chunk
            except BlockingIOError:
                pass
            t = time.perf_counter_ns()
            last = None
            for m in STATUS_RE.finditer(buf):
                rec({"t": t, "kind": "pos", "playing": m.group(1) == b"true", "beat": float(m.group(2))})
                last = m.end()
            if last is not None:
                buf = buf[last:]
            elif len(buf) > 1 << 20:
                buf = buf[-4096:]
            for name, p in zip(ports, ins):
                for msg in p.iter_pending():
                    if msg.type in ("note_on", "note_off"):
                        rec({"t": time.perf_counter_ns(), "kind": "midi", "port": name, "type": msg.type,
                             "channel": msg.channel + 1, "pitch": msg.note, "velocity": msg.velocity})
            time.sleep(0.001)
    except KeyboardInterrupt:
        rec({"t": time.perf_counter_ns(), "kind": "meta", "interrupted": True})
    finally:
        out.close()
        sock.close()
        for p in ins:
            p.close()
    return 0


def plan(a) -> str:
    try:
        import psutil  # noqa: F401
        ps = "available"
    except ImportError:
        ps = "NOT installed (memory/CPU will not be sampled; pip install -e \".[soak]\")"
    writes = int(a.minutes * 60 // a.write_every_s) + (1 if a.first_write_s < a.minutes * 60 else 0)
    return "\n".join([
        "soak plan (dry run: nothing opened)",
        f"  MIDI inputs   : {', '.join(a.port) or '(none)'}",
        f"  bridge        : {a.host}:{a.tcp_port}, Q poll every {a.poll_ms} ms",
        f"  duration      : {a.minutes} min",
        f"  bank writes   : ~{writes}, every {a.write_every_s} s from {a.first_write_s} s, gen from {a.gen_start}, "
        + (f"seeded bank (seed {a.seed}+gen)" if a.seed is not None else f"constant pitch cycling {list(a.pitches)}"),
        f"  process sample: every {a.sample_s} s, pattern {a.proc_pattern!r}, psutil {ps}",
        f"  capture       : {a.out}",
        f"  summary       : {a.summary or a.out + '.summary.json'}",
    ])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", action="append", default=[], help="MIDI input port (prefix match, repeatable)")
    ap.add_argument("--minutes", type=float, default=60.0)
    ap.add_argument("--out", default="soak.jsonl", help="raw capture JSONL")
    ap.add_argument("--summary", help="summary JSON (default <out>.summary.json)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--tcp-port", type=int, default=58017)
    ap.add_argument("--connect-wait-ms", type=int, default=500)
    ap.add_argument("--poll-ms", type=int, default=50)
    ap.add_argument("--write-every-s", type=float, default=120.0, help="bank write interval (default 120)")
    ap.add_argument("--first-write-s", type=float, default=10.0)
    ap.add_argument("--gen-start", type=int, default=1)
    ap.add_argument("--pitches", type=lambda s: tuple(int(x) for x in s.split(",")), default=DEFAULT_PITCHES)
    ap.add_argument("--seed", type=int, help="seeded C-minor banks instead of constant pitches")
    ap.add_argument("--cells", type=int, default=1536)
    ap.add_argument("--chunk", type=int, default=64)
    ap.add_argument("--pause-ms", type=float, default=2.0)
    ap.add_argument("--sample-s", type=float, default=10.0)
    ap.add_argument("--proc-pattern", default=DEFAULT_PROC_PATTERN)
    ap.add_argument("--note", default="", help="free text stored in the capture (e.g. '120 BPM, 48k/128')")
    ap.add_argument("--beats-per-bar", type=float, default=4.0)
    ap.add_argument("--tol-bars", type=float, default=0.03, help="swap must be this close to a bar line")
    ap.add_argument("--stuck-ms", type=float, default=1000.0)
    ap.add_argument("--max-growth-mb-per-h", type=float, default=50.0)
    ap.add_argument("--dry-run", action="store_true", help="print the plan, open nothing")
    ap.add_argument("--analyse", metavar="CAPTURE", help="analyse an existing capture, open nothing")
    ap.add_argument("--writer-log", action="append", default=[],
                    help="with --analyse: merge bank_writer.py --log files as bank writes (repeatable)")
    a = ap.parse_args(argv)

    if a.dry_run:
        print(plan(a))
        return 0
    if a.analyse:
        src = a.analyse
    else:
        if not a.port:
            ap.error("give at least one --port (or --dry-run / --analyse)")
        run_live(a)
        src = a.out
    records = load_records(src)
    for w in a.writer_log:
        with open(w, encoding="utf-8") as f:
            records += writer_log_records(f)
    summary = analyse_records(records, beats_per_bar=a.beats_per_bar, tol_bars=a.tol_bars,
                              stuck_ms=a.stuck_ms, max_growth_mb_per_h=a.max_growth_mb_per_h)
    summary["capture"] = src
    dest = a.summary or src + ".summary.json"
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    print(format_summary(summary))
    print(f"summary: {dest}")
    return 0 if summary["clean"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
