"""OFFLINE check of the production GENESIS Bridge (simulated host, NOT Bitwig).

Runs the real extension classes from build/GENESIS Bridge.bwextension under
genesis-bridge/offline/BridgeOfflineCheck.java (Proxy stubs of the Controller
API). The scenario's wire bytes are produced by the *service's* encoder
(service/genesis_service/bridge_protocol.py + bank_protocol), so this is also a
cross-language protocol check. A temporary token file stands in for
%LOCALAPPDATA%\\GENESIS\\service.token (system property genesis.bridge.tokenFile).

    .venv\\Scripts\\python host\\extension\\offline_check_bridge.py   (after host\\extension\\build.ps1)

Exit code 0 = all checks pass. Label: simulated; Bitwig behaviour NOT verified.
"""
from __future__ import annotations

import glob
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "service"))
sys.path.insert(0, str(REPO / "core"))
from genesis_service import bridge_protocol as bpr  # noqa: E402
from genesis_service.delivery import bank_protocol as bp  # noqa: E402

API = Path(r"C:\Program Files\Bitwig Studio\bin\bitwig.jar")
JAVA = Path(r"C:\Program Files\Bitwig Studio\jre\bin\java.exe")
EXT = HERE / "build" / "GENESIS Bridge.bwextension"
SRC = HERE / "genesis-bridge" / "offline" / "BridgeOfflineCheck.java"
TOKEN = "A" * 20 + "b_c-" + "9" * 19
IDS = ",".join("CONTENTS/" + i for i in bpr.RHYTHM_PARAM_IDS + ("generation.variation", "action.revert"))
MAILBOX = 64
MB_IDS = ",".join("CONTENTS/bank.mailbox." + i for i in ("seq", "check_a", "check_b", *(f"d{n}" for n in range(MAILBOX))))


def mailbox_check(seq, data):
    """genesis.nitro mailbox() checksum (independent Python copy)."""
    a, b = 1 + seq, seq % 16369
    for d in data:
        a = (a + d + 1) % 16381
        b = (b + a) % 16369
    return a, b


def mailbox_batches(out, track=0):
    """Reassemble (seq, check, data) batches from the bridge's mailbox parameter writes."""
    cur, batches = {}, []
    for line in out:
        if not line.startswith(f"param {track} CONTENTS/bank.mailbox."):
            continue
        _, _, pid, value = line.split(" ")
        name = pid.rsplit(".", 1)[1]
        cur[name] = float(value)
        if name == "seq":
            data = [round(cur[f"d{n}"] * 16383) for n in range(MAILBOX)]
            batches.append((round(cur["seq"] * 255), (round(cur["check_a"] * 16383), round(cur["check_b"] * 16383)), data))
    return batches


def hx(payload: bytes) -> str:
    return payload.hex()


class Run:
    def __init__(self, work: Path):
        self.work = work

    def __call__(self, lines, *extra) -> list[str]:
        scen = self.work / "scenario.txt"
        scen.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tok = self.work / "service.token"
        tok.write_text(json.dumps({"schemaVersion": 1, "token": TOKEN, "port": 8765}), encoding="utf-8")
        proc = subprocess.run([str(JAVA), f"-Dgenesis.bridge.tokenFile={tok}", "-cp",
                               ";".join([str(self.work), str(EXT), str(API)]), "BridgeOfflineCheck", str(scen), *extra],
                              capture_output=True, text=True, timeout=120)
        if proc.returncode != 0:
            raise SystemExit(f"harness failed: {proc.stderr[-2000:]}")
        return proc.stdout.splitlines()


def replies(out, conn="c1"):
    return [json.loads(line.split(" ", 2)[2]) for line in out if line.startswith(f"reply {conn} ")]


def main() -> int:
    javac = sorted(glob.glob(r"C:\Program Files\Eclipse Adoptium\jdk-*\bin\javac.exe"))[-1]
    results: list[tuple[str, bool]] = []

    def check(name, ok):
        results.append((name, bool(ok)))
        print(f"[{'pass' if ok else 'fail'}] {name}")

    with tempfile.TemporaryDirectory(prefix="genesis-bridge-check-") as tmp:
        work = Path(tmp)
        subprocess.run([javac, "--release", "21", "-cp", f"{API};{EXT}", "-d", str(work), str(SRC)], check=True)
        run = Run(work)
        bank = [60 + (i * 7) % 15 for i in range(bp.MAX_CELLS)]
        symbols = bp.encode(bank, gen=42)
        hello = ["connect c1", "send c1 " + hx(bpr.frame(bpr.hello(1, TOKEN))[4:])]

        # 1. full bank into slot 1's device mailbox, paced (one batch per scheduled task)
        lines = list(hello) + [f"ids 0 {IDS},{MB_IDS}"]
        seq = 2
        for part in bpr.chunk_pairs(symbols, 64):
            lines.append("send c1 " + hx(bpr.notes(seq, 1, part)))
            seq += 1
        lines.append("send c1 " + hx(bpr.status(seq)))
        lines += ["tick"] * 40
        out = run(lines)
        r = replies(out)
        check("hello accepted with proto 2", r and r[0].get("ok") and r[0].get("proto") == 2 and r[0].get("testOps") is False)
        check("no MIDI is sent: the bridge has no MIDI ports", not [l for l in out if l.startswith("midi ")])
        batches = mailbox_batches(out)
        stream = [d for _, _, data in batches for d in data if d]
        check(f"mailbox stream equals the encoder's symbols ({len(symbols):,} in {len(batches)} batches)",
              stream == [k + 128 * v for k, v in symbols] and len(batches) == -(-len(symbols) // MAILBOX))
        check("every batch: new sequence 1..255 and a matching checksum (genesis.nitro mailbox())",
              all(ck == mailbox_check(sq, data) for sq, ck, data in batches)
              and [sq for sq, _, _ in batches] == [n % 255 + 1 for n in range(len(batches))])
        check("one batch per scheduled task (paced, 30 ms)",
              len(batches) == len(mailbox_batches(run(lines[:-40] + ["tick"] * 5))) + len(batches) - 5)
        model = bp.Decoder()
        for d in stream:
            model.feed(d % 128, d // 128)
        check("reference decoder accepts the mailbox frame", model.result == [(bp.ST_ACCEPT, 42)])
        out = run(hello + [f"ids 0 {IDS}", "send c1 " + hx(bpr.notes(2, 1, symbols[:10])), "tick"])
        check("device without mailbox parameters (older build) refused",
              replies(out)[-1].get("error") == "device_without_mailbox" and not mailbox_batches(out))
        st = r[-1]
        slots = {s["slot"]: s for s in st["slots"]}
        check("status: slot 1/2 ready, slot 3 ambiguous track, slot 4 ambiguous device",
              slots[1]["ready"] and slots[2]["ready"] and slots[3]["problem"] == "track_name_ambiguous"
              and slots[4]["problem"] == "device_ambiguous")

        # 2. wrong token / garbage / no hello -> nothing executed, disconnect
        bad_tok = "Z" * 43
        out = run(["connect c1", "send c1 " + hx(bpr.hello(1, bad_tok)),
                   "send c1 " + hx(bpr.notes(2, 1, symbols[:10]))])
        check("wrong token refused, disconnected, nothing injected",
              replies(out)[0].get("error") == "auth_failed" and "disconnect c1" in out
              and not any(l.startswith("midi") for l in out))
        out = run(["connect c1", "send c1 " + hx(bpr.notes(1, 1, symbols[:10]))])
        check("message before hello refused", replies(out)[0].get("error") == "hello_required"
              and not any(l.startswith("midi") for l in out))
        out = run(["connect c1", "tick"])
        check("silent connection dropped after hello timeout", "disconnect c1" in out)
        out = run(["connect c1", "send c1 " + hx(bpr.hello(1, bad_tok)),
                   "connect c2", "send c2 " + hx(bpr.hello(1, TOKEN))])
        check("auth cooldown after a failure (brute-force guard)", replies(out, "c2")[0].get("error") == "auth_locked")

        # 3. limits
        big = b"N" + b"\x00\x05" + bytes([1]) + bytes([60, 1]) * 600
        out = run(hello + ["send c1 " + hx(big)])
        check("oversize message rejected + disconnect", replies(out)[-1].get("error") == "too_large" and "disconnect c1" in out)
        out = run(hello + ["send c1 " + hx(bpr.status(i)) for i in range(2, 400)])
        check("rate limit enforced", any(x.get("error") == "rate_limited" for x in replies(out)))
        vel0 = b"N\x00\x09\x01" + bytes([60, 0])
        out = run(hello + ["send c1 " + hx(vel0)])
        check("velocity 0 refused, nothing injected", replies(out)[-1].get("error") == "bad_notes"
              and not any(l.startswith("midi") for l in out))

        # 4. parameter writes: immediate, unknown id, unresolved slot, deferred to next bar
        writes = [("rhythm.density", 0.25), ("rhythm.steps", 0.5)]
        lines = hello + [f"ids 0 {IDS}",
                         "send c1 " + hx(bpr.params(2, 1, writes, at_next_bar=False)),
                         "send c1 " + hx(bpr.params(3, 1, [("lane.bogus.thing", 0.1)], at_next_bar=False)),
                         "send c1 " + hx(bpr.params(4, 3, writes, at_next_bar=False)),
                         "send c1 " + hx(bpr.params(5, 1, [("rhythm.density", 0.75)], at_next_bar=True)),
                         "position 1.0", "playing true", "position 3.9"]
        out_before = run(lines)
        out = run(lines + ["position 4.01"])
        r = replies(out)
        params_now = [l for l in out_before if l.startswith("param ")]
        check("immediate writes use CONTENTS/ ids on the slot's own device",
              params_now == ["param 0 CONTENTS/rhythm.density 0.25", "param 0 CONTENTS/rhythm.steps 0.5"])
        check("unknown parameter id refused", r[2].get("error") == "unknown_param")
        check("write to an ambiguous slot refused", r[3].get("error") == "track_name_ambiguous")
        check("deferred write applied at the next bar line only",
              [l for l in out if l.startswith("param ")][-1] == "param 0 CONTENTS/rhythm.density 0.75"
              and len([l for l in out if l.startswith("param ")]) == 3)

        # 5. revert edge counter (T29 service path)
        out = run(hello + [f"ids 0 {IDS}", "value 0 CONTENTS/action.revert 0.0", "value 0 CONTENTS/action.revert 1.0",
                           "value 0 CONTENTS/action.revert 1.0", "value 0 CONTENTS/action.revert 0.0",
                           "send c1 " + hx(bpr.status(2))])
        check("revert rising edges counted once per press", replies(out)[-1]["slots"][0]["revertEdges"] == 1)
        base = hello + [f"ids 0 {IDS}", "position 7.0",
                        "send c1 " + hx(bpr.params(2, 1, [("rhythm.density", 0.5)], at_next_bar=True)),
                        "position 8.0"]
        held = [l for l in run(base) if l.startswith("param ")]
        started = [l for l in run(base + ["playing true"]) if l.startswith("param ")]
        check("deferred write held while stopped, applied when playback starts on a bar line",
              held == [] and started == ["param 0 CONTENTS/rhythm.density 0.5"])

        # 6. test ops gated by preference
        top = b"T\x00\x02p"
        out = run(hello + ["send c1 " + hx(top)])
        check("test ops refused while preference off", replies(out)[-1].get("error") == "test_ops_disabled")
        out = run(hello + ["send c1 " + hx(top)], "testops")
        check("test ops available only when enabled", replies(out)[-1].get("ok") is True)

    print("Label: simulated (Proxy stubs of the Controller API); Bitwig behaviour NOT verified.")
    failed = [n for n, ok in results if not ok]
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
