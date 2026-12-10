"""Send a scripted sequence of MIDI CC values to a port (host test helper).

Each step is VALUE[@SECONDS]: send CC value, then wait SECONDS (default 0.5).
Example: python cc_send.py --port "GENESIS Monitor" --cc 21 0 127@3 127@3 0
Logs every message sent as JSONL to stdout with a monotonic timestamp.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import mido


def resolve(want: str) -> str:
    names = mido.get_output_names()
    hits = [n for n in names if n == want] or [n for n in names if n.startswith(want + " ")]
    if len(hits) != 1:
        raise SystemExit(f"port {want!r}: expected one match in {names}")
    return hits[0]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", required=True)
    ap.add_argument("--cc", type=int, required=True)
    ap.add_argument("--channel", type=int, default=1, help="1-16")
    ap.add_argument("steps", nargs="+")
    a = ap.parse_args()
    with mido.open_output(resolve(a.port)) as out:
        for step in a.steps:
            val, _, wait = step.partition("@")
            msg = mido.Message("control_change", channel=a.channel - 1, control=a.cc, value=int(val))
            out.send(msg)
            print(json.dumps({"t_ns": time.monotonic_ns(), "cc": a.cc, "value": int(val)}), flush=True)
            time.sleep(float(wait) if wait else 0.5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
