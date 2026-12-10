"""Spike B writer: send one bank frame to the running GENESIS Bank Spike device.

Two transports, one device protocol (host/nitro/genesis-bank-spike/bank_protocol.py):

* ``--midi PORT``: MIDI note-on/off pairs to a loopMIDI port. Bitwig must use
  that port as a track note input (Generic MIDI Keyboard, or the GENESIS Bank
  Bridge extension's input).
* ``--tcp HOST:PORT``: length-prefixed frames to the GENESIS Bank Bridge
  controller extension (host/extension). The extension injects the notes with
  ``NoteInput.sendRawMidiEvent``.

Host behaviour is NOT verified by this script. It only sends data and logs
when it did so. Capture the device output with tests/host/midi_monitor.py.

    .venv\\Scripts\\python tests\\host\\bank_writer.py --dry-run
    .venv\\Scripts\\python tests\\host\\bank_writer.py --midi "GENESIS Counter" --pitch 67 --gen 1
    .venv\\Scripts\\python tests\\host\\bank_writer.py --tcp 127.0.0.1:58017 --seed 42 --gen 2
    .venv\\Scripts\\python tests\\host\\bank_writer.py --midi "GENESIS Counter" --pitch 69 --gen 3 --corrupt 700
    .venv\\Scripts\\python tests\\host\\bank_writer.py --tcp 127.0.0.1:58017 --set-density 0.25
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import socket
import struct
import sys
import time

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "host" / "nitro" / "genesis-bank-spike"))
import bank_protocol as bp  # noqa: E402

C_MINOR = (0, 2, 3, 5, 7, 8, 10)
C_MINOR_WEIGHTS = (0.85, 0.25, 0.60, 0.35, 0.75, 0.30, 0.40)


def make_bank(args) -> list[int]:
    if args.seed is not None:
        sys.path.insert(0, str(REPO / "core"))
        from genesis_core.bank import generate_bank
        bars = max(1, args.cells // 384)
        bank = list(generate_bank(C_MINOR, C_MINOR_WEIGHTS, args.seed, phrase_bars=bars))
        return bank[:args.cells]
    return [args.pitch] * args.cells


def chunks(seq, size):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def send_midi(port_name: str, symbols, args, log) -> None:
    import mido
    names = mido.get_output_names()
    hits = [n for n in names if n == port_name] or [n for n in names if n.startswith(port_name + " ")]
    if len(hits) != 1:
        raise SystemExit(f"output port {port_name!r}: expected one match in {names}")
    with mido.open_output(hits[0]) as out:
        for part in chunks(symbols, args.chunk):
            for status, d0, d1 in bp.raw_midi(part, note_off=not args.no_note_off):
                out.send(mido.Message.from_bytes([status, d0, d1]))
            log("chunk", symbols=len(part))
            if args.pause_ms:
                time.sleep(args.pause_ms / 1000.0)


def send_tcp(address: str, symbols, args, log) -> None:
    host, port = address.rsplit(":", 1)
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("refusing a non-loopback bridge address")
    with socket.create_connection((host, int(port)), timeout=5.0) as s:
        def message(payload: bytes) -> None:
            s.sendall(struct.pack(">I", len(payload)) + payload)

        # Host 2026-12-10: Bitwig installs the extension's receive callback only after
        # its accept callback ran on the control-surface thread; bytes that arrive
        # earlier are dropped (bridge debug log showed a lost hello). Wait first.
        time.sleep(args.connect_wait_ms / 1000.0)
        message(b"HGENESIS-BANK-1")
        if args.set_density is not None:  # P1: parameter-by-id path only, no bank
            message(b"D" + struct.pack(">d", args.set_density))
            symbols = []
        for part in chunks(symbols, args.chunk):
            message(bp.frame_bytes(part) if not args.no_note_off else b"n" + bytes(v for pr in part for v in pr))
            log("chunk", symbols=len(part))
            if args.pause_ms:
                time.sleep(args.pause_ms / 1000.0)
        if args.set_density is None:
            message(b"Q")  # ask for counters + transport position
        # Whether RemoteConnection.send adds the 4-byte length header on the way
        # out is not documented: read everything for 1 s and report both views.
        s.settimeout(1.0)
        body = b""
        try:
            while True:
                more = s.recv(4096)
                if not more:
                    break
                body += more
        except socket.timeout:
            pass
        framed = len(body) >= 4 and struct.unpack(">I", body[:4])[0] == len(body) - 4
        text = (body[4:] if framed else body).decode("utf-8", "replace")
        log("bridge-reply", text=text or None, length_prefixed=framed)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    target = ap.add_mutually_exclusive_group()
    target.add_argument("--midi", help="loopMIDI output port name (prefix match)")
    target.add_argument("--tcp", help="GENESIS Bank Bridge address, e.g. 127.0.0.1:58017")
    target.add_argument("--dry-run", action="store_true", help="encode + decode locally, send nothing")
    ap.add_argument("--gen", type=int, default=1, help="generation tag 0..127 (status velocity = 1 + gen %% 126)")
    ap.add_argument("--cells", type=int, default=bp.MAX_CELLS)
    ap.add_argument("--pitch", type=int, default=67, help="constant bank pitch (ignored with --seed)")
    ap.add_argument("--seed", type=int, help="generate a C-minor bank with genesis_core.bank (spec 4.1)")
    ap.add_argument("--corrupt", type=int, help="flip this cell after the checksum (device must refuse)")
    ap.add_argument("--truncate", type=int, help="drop the symbol at this index (device must refuse)")
    ap.add_argument("--chunk", type=int, default=64, help="symbols per burst")
    ap.add_argument("--pause-ms", type=float, default=2.0, help="pause between bursts")
    ap.add_argument("--no-note-off", action="store_true", help="send note-ons only (diagnostic)")
    ap.add_argument("--set-density", type=float, help="with --tcp: only set rhythm.density (0..1) via the "
                    "SpecificBitwigDevice parameter-by-id path (P1), send no bank")
    ap.add_argument("--connect-wait-ms", type=int, default=500, help="TCP: wait after connect before the hello (default 500)")
    ap.add_argument("--log", default="-", help="JSONL log ('-' = stdout)")
    a = ap.parse_args()

    bank = make_bank(a)
    symbols = bp.encode(bank, a.gen, corrupt_cell=a.corrupt)
    if a.truncate is not None:
        del symbols[a.truncate]
    out = sys.stdout if a.log == "-" else open(a.log, "a", encoding="utf-8")
    t0 = time.perf_counter_ns()

    def log(event, **fields):
        now = time.perf_counter_ns()  # QPC on Windows: comparable across processes on one machine
        out.write(json.dumps({"t_ns": now - t0, "qpc_ns": now, "wall": time.time(), "event": event, **fields}) + "\n")
        out.flush()

    model = bp.Decoder()
    for key, vel in symbols:
        model.feed(key, vel)
    expected = [(bp.STATUS_NAMES[c], g) for c, g in model.result]
    log("frame", gen=a.gen, cells=len(bank), symbols=len(symbols),
        midi_messages=len(symbols) * (1 if a.no_note_off else 2), checksum=bp.checksum(bank, a.gen),
        first_cells=bank[:8], expected_device_status=expected,
        expected_status_note={"channel": bp.STATUS_CHANNEL + 1, "velocity": bp.status_velocity(a.gen)},
        transport="dry-run" if a.dry_run else ("midi" if a.midi else "tcp"))
    if a.dry_run:
        return 0
    if not (a.midi or a.tcp):
        ap.error("choose --midi, --tcp or --dry-run")
    log("send-start")
    if a.midi:
        send_midi(a.midi, symbols, a, log)
    else:
        send_tcp(a.tcp, symbols, a, log)
    log("send-end")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
