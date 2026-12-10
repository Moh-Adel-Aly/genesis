"""OFFLINE check of the GENESIS Bank Bridge (simulated host, NOT Bitwig).

1. Encodes a 1,536-cell bank with bank_protocol and frames it the way
   tests/host/bank_writer.py --tcp does: an H hello, then N chunks, then Q.
   A second connection sends a wrong hello and must be dropped.
2. Runs BridgeOfflineCheck: the real extension classes plus Proxy stubs of the
   Controller API.
3. Checks that the injected note-on/off stream equals bank_protocol.raw_midi()
   and that the reference decoder accepts it.

    .venv\\Scripts\\python host\\extension\\offline_check.py   (after host\\extension\\build.ps1)
"""
from __future__ import annotations

import glob
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "host" / "nitro" / "genesis-bank-spike"))
import bank_protocol as bp  # noqa: E402

API = Path(r"C:\Program Files\Bitwig Studio\bin\bitwig.jar")
JAVA = Path(r"C:\Program Files\Bitwig Studio\jre\bin\java.exe")
EXT = HERE / "build" / "GENESIS Bank Bridge.bwextension"


def run(messages: list[bytes], work: Path) -> tuple[list[tuple[int, int, int]], str]:
    data = work / "messages.bin"
    data.write_bytes(b"".join(struct.pack(">I", len(m)) + m for m in messages))
    sep = ";"
    proc = subprocess.run([str(JAVA), "-cp", sep.join([str(work), str(EXT), str(API)]), "BridgeOfflineCheck",
                           str(data)], capture_output=True, text=True, check=True)
    events = [tuple(int(x) for x in line.split()) for line in proc.stdout.splitlines() if line.strip()]
    return events, proc.stderr.strip()


def main() -> int:
    javac = sorted(glob.glob(r"C:\Program Files\Eclipse Adoptium\jdk-*\bin\javac.exe"))[-1]
    bank = [60 + (i * 7) % 15 for i in range(bp.MAX_CELLS)]
    symbols = bp.encode(bank, gen=42)
    with tempfile.TemporaryDirectory(prefix="genesis-bridge-check-") as tmp:
        work = Path(tmp)
        subprocess.run([javac, "--release", "21", "-cp", f"{API};{EXT}", "-d", str(work),
                        str(HERE / "genesis-bank-bridge" / "offline" / "BridgeOfflineCheck.java")], check=True)
        messages = [b"HGENESIS-BANK-1"]
        messages += [bp.frame_bytes(symbols[i:i + 64]) for i in range(0, len(symbols), 64)]
        messages += [b"Q", b"N\x3c\x00"]  # last one: velocity 0 must be refused, not injected
        events, info = run(messages, work)
        expected = bp.raw_midi(symbols)
        ok = events == expected
        model = bp.Decoder()
        for status, key, vel in events:
            if status == 0x90:
                model.feed(key, vel)
        accepted = model.result == [(bp.ST_ACCEPT, 42)]
        print(f"[{'pass' if ok else 'fail'}] injected stream equals encoder output: {len(events)} raw events ({info})")
        print(f"[{'pass' if accepted else 'fail'}] reference decoder on injected stream: {model.result}")

        bad, info_bad = run([b"Hnope", bp.frame_bytes(symbols[:10])], work)
        refused = bad == [] and "disconnected: true" in info_bad
        print(f"[{'pass' if refused else 'fail'}] wrong hello is dropped, nothing injected ({info_bad})")
    print("Label: simulated (Proxy stubs of the Controller API); Bitwig behaviour NOT verified.")
    return 0 if ok and accepted and refused else 1


if __name__ == "__main__":
    raise SystemExit(main())
